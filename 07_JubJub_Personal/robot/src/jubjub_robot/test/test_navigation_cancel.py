import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from jubjub_robot.navigator import Navigator
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult


class CancelTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_ack_waits_for_terminal_then_odometry_without_duplicate_cancel(self):
        ack = asyncio.get_running_loop().create_future()
        nav = Navigator.__new__(Navigator)
        nav._busy, nav._cancel_sent = True, False
        nav._cancel_lock = asyncio.Lock()
        nav.CANCEL_ACK_SECONDS = .02
        nav.goal_handle = SimpleNamespace(cancel_goal_async=Mock(return_value=ack))
        inputs = SimpleNamespace(wait_stopped=AsyncMock(return_value=True))
        manager = JubjubManager(object(), navigator=nav, inputs=inputs)
        async def terminal():
            await asyncio.sleep(.08)
            return NavigationResult.CANCELED
        move = asyncio.create_task(terminal())
        self.assertEqual(await manager._cancel_move(move, 'collection'), NavigationResult.CANCELED)
        inputs.wait_stopped.assert_awaited_once()
        await nav.cancel()
        nav.goal_handle.cancel_goal_async.assert_called_once()
        ack.set_result(SimpleNamespace(goals_canceling=[1]))
        await asyncio.sleep(0)

    async def test_terminal_cancel_without_physical_stop_is_rejected(self):
        manager = JubjubManager(object(), navigator=SimpleNamespace(cancel=AsyncMock()),
                                inputs=SimpleNamespace(wait_stopped=AsyncMock(return_value=False)))
        async def terminal():
            return NavigationResult.CANCELED
        move = asyncio.create_task(terminal())
        with self.assertRaisesRegex(RuntimeError, 'navigation_stop_unconfirmed'):
            await manager._cancel_move(move, 'collection')


class PendingGoalTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop = asyncio.get_running_loop()
        self.ack = self.loop.create_future()
        self.ack.set_result(SimpleNamespace(goals_canceling=[1]))
        self.accept = self.loop.create_future()
        self.result = self.loop.create_future()
        self.cancel_called = asyncio.Event()
        self.result_requested = asyncio.Event()

        def cancel():
            self.cancel_called.set()
            return self.ack

        def result():
            self.result_requested.set()
            return self.result

        self.handle = SimpleNamespace(accepted=True, cancel_goal_async=Mock(side_effect=cancel),
                                      get_result_async=Mock(side_effect=result))
        self.nav = Navigator.__new__(Navigator)
        self.nav.cancel_requested = self.nav._cancel_sent = False
        self.nav._busy, self.nav._faulted = True, False
        self.nav.goal_handle = None
        self.nav._cancel_lock = asyncio.Lock()
        self.nav.spin = SimpleNamespace(send_goal_async=Mock(return_value=self.accept))
        self.nav.through = object()
        self.nav.ACCEPT_TIMEOUT_SECONDS = 1.0

    async def start_goal(self):
        goal = asyncio.create_task(self.nav._send(self.nav.spin, object()))
        await asyncio.sleep(0)
        self.nav.spin.send_goal_async.assert_called_once()
        return goal

    async def test_326_delayed_reply_keeps_one_owner(self):
        self.nav.ACCEPT_TIMEOUT_SECONDS = Navigator.ACCEPT_TIMEOUT_SECONDS
        self.assertGreater(self.nav.ACCEPT_TIMEOUT_SECONDS, 12.1)
        self.assertLessEqual(self.nav.ACCEPT_TIMEOUT_SECONDS, 30.)
        task = await self.start_goal()
        self.assertTrue(self.nav.awaiting_acceptance)
        self.accept.set_result(self.handle)
        await asyncio.wait_for(self.result_requested.wait(), .5)
        self.assertFalse(self.nav.awaiting_acceptance)
        self.result.set_result(SimpleNamespace(status=4))
        self.assertEqual(await asyncio.wait_for(task, .5), NavigationResult.SUCCEEDED)
        self.nav.spin.send_goal_async.assert_called_once()
        self.handle.cancel_goal_async.assert_not_called()
        self.assertFalse(self.nav._faulted)

    async def test_late_acceptance_after_owner_cleanup_still_cancels(self):
        task = await self.start_goal()
        await self.nav.cancel()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.accept.set_result(self.handle)
        await asyncio.wait_for(self.cancel_called.wait(), .5)
        self.handle.cancel_goal_async.assert_called_once()
        self.assertTrue(self.nav._faulted)

    async def test_late_goal_after_acceptance_timeout_cannot_be_orphaned(self):
        self.nav.ACCEPT_TIMEOUT_SECONDS = .04
        task = await self.start_goal()
        with self.assertRaisesRegex(RuntimeError, "navigation_accept_timeout"):
            await asyncio.wait_for(task, .5)
        self.assertTrue(self.nav._faulted)
        self.accept.set_result(self.handle)
        await asyncio.wait_for(self.cancel_called.wait(), .5)
        self.handle.cancel_goal_async.assert_called_once()

    async def test_interrupt_after_acceptance_sends_one_cancel(self):
        self.accept.set_result(self.handle)
        task = await self.start_goal()
        await asyncio.wait_for(self.result_requested.wait(), .5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.handle.cancel_goal_async.assert_called_once()
        self.assertTrue(self.nav._faulted)

    async def test_regular_cancel_before_acceptance_only_sent_once(self):
        task = await self.start_goal()
        await self.nav.cancel()
        self.accept.set_result(self.handle)
        self.result.set_result(SimpleNamespace(status=5))
        self.assertEqual(await asyncio.wait_for(task, .5), NavigationResult.CANCELED)
        self.handle.cancel_goal_async.assert_called_once()
        self.assertFalse(self.nav._faulted)
