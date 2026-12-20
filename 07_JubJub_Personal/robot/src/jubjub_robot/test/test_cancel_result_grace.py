"""Recorded #580 timing, with real manager code and simulated ROS/odometry seams."""
import asyncio
import time
import unittest
import sys

# Windows transport-seam replay only. Skip before importing ROS or driver modules
# on the Jetson; never substitute dependency stubs into a real ROS test process.
_ros = sys.modules.get('rclpy')
_node = sys.modules.get('rclpy.node')
_time = sys.modules.get('builtin_interfaces.msg')
if (_ros is None or getattr(_ros, '__file__', None)
        or _node is None or _time is None
        or getattr(_node, 'Node', None) is not getattr(_time, 'Time', None)
        or getattr(getattr(_node, 'Node', None), '__name__', None) != 'Msg'):
    raise unittest.SkipTest('Windows run_tests.py --stubs only; no real ROS dependency mutation')

from types import SimpleNamespace as N
from unittest.mock import AsyncMock, patch
from unittest.mock import Mock
from pathlib import Path
from jubjub_robot.navigator import Navigator
import jubjub_robot.jubjub_manager as module
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult

SCALE = .01
REAL_WAIT_FOR = asyncio.wait_for

class ScaledAsyncio:
    def __getattr__(self, key):
        return getattr(asyncio, key)
    async def wait_for(self, value, timeout):
        return await REAL_WAIT_FOR(value, timeout * SCALE)

class CancelResultGraceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.inputs = N(wait_stopped=AsyncMock(return_value=True))
        self.nav = N(cancel=AsyncMock())
        self.manager = JubjubManager(object(), navigator=self.nav, inputs=self.inputs)
        self.tasks = []
        self.clock = N(monotonic=lambda: time.monotonic() / SCALE)
        self.a = patch.object(module, 'asyncio', ScaledAsyncio()); self.a.start()
        self.c = patch.object(module, 'time', self.clock); self.c.start()

    async def asyncTearDown(self):
        self.c.stop(); self.a.stop()
        for task in self.tasks:
            if not task.done(): task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def owner(self, delay, result=NavigationResult.CANCELED):
        async def finish():
            await asyncio.sleep(delay * SCALE)
            return result
        task = asyncio.create_task(finish()); self.tasks.append(task)
        return task

    async def test_recorded580_late_result_recovers_after_real_owner_completion(self):
        # Same goal's status was canceled promptly; get_result completed 12.79 s later.
        self.nav.terminal_status = 5
        owner = self.owner(12.79)
        result = await self.manager._cancel_move(owner, 'collection')
        self.assertEqual(result, NavigationResult.CANCELED)
        self.assertTrue(owner.done())
        self.assertTrue(self.manager._collection_reobserve_required)
        self.nav.cancel.assert_awaited_once()
        self.assertEqual(self.inputs.wait_stopped.await_count, 2)

    async def test_fast_cancel_has_no_grace_wait(self):
        owner = self.owner(.2)
        result = await self.manager._cancel_move(owner, 'collection')
        self.assertEqual(result, NavigationResult.CANCELED)
        self.inputs.wait_stopped.assert_awaited_once()
        self.assertFalse(self.manager._collection_reobserve_required)

    async def test_still_moving_after_soft_limit_is_not_recovered(self):
        self.inputs.wait_stopped.return_value = False
        owner = self.owner(25.)
        with self.assertRaisesRegex(RuntimeError, 'navigation_stop_unconfirmed'):
            await self.manager._cancel_move(owner, 'collection')
        self.assertFalse(owner.done())

    async def test_terminal_status_alone_cannot_complete_a_missing_result(self):
        self.nav.terminal_status = 5
        owner = self.owner(100.)
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, 'navigation_terminal_result_timeout'):
            await self.manager._cancel_move(owner, 'collection')
        self.assertFalse(owner.done())
        self.assertLess(time.monotonic()-started, .6)

    async def test_final_stop_must_be_fresh_even_after_grace_stop_passed(self):
        self.inputs.wait_stopped.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, 'navigation_stop_unconfirmed'):
            await self.manager._cancel_move(self.owner(12.79), 'collection')

    async def test_user_pause_during_grace_is_not_cleared(self):
        async def pause():
            await asyncio.sleep(.11)
            self.manager.user_pause_event.set()
        interrupt = asyncio.create_task(pause());self.tasks.append(interrupt)
        await self.manager._cancel_move(self.owner(12.79), 'collection')
        self.assertTrue(self.manager.user_pause_event.is_set())

    async def test_stop_during_grace_keeps_the_owner_until_result(self):
        async def stop():
            await asyncio.sleep(.11)
            self.manager.request_stop('patrol_stop')
        interrupt = asyncio.create_task(stop());self.tasks.append(interrupt)
        owner = self.owner(12.79)
        await self.manager._cancel_move(owner, 'collection')
        self.assertTrue(owner.done())
        self.assertTrue(self.manager.stop_requested)

    async def test_cleanup_cannot_renew_the_same_owner_deadline(self):
        owner = self.owner(100.)
        with self.assertRaisesRegex(RuntimeError, 'navigation_terminal_result_timeout'):
            await self.manager._cancel_move(owner, 'collection')
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, 'navigation_terminal_result_timeout'):
            await self.manager._cancel_move(owner, 'owner_cleanup')
        self.assertLess(time.monotonic()-started, .04)
        self.nav.cancel.assert_awaited_once()
        self.assertFalse(owner.done())

    async def test_failed_real_result_is_not_promoted_to_success(self):
        result = await self.manager._cancel_move(self.owner(12.79, NavigationResult.FAILED), 'collection')
        self.assertEqual(result, NavigationResult.FAILED)

    async def test_lidar_pause_during_grace_is_not_cleared(self):
        async def pause():
            await asyncio.sleep(.11)
            self.manager.pause_event.set()
        interrupt=asyncio.create_task(pause());self.tasks.append(interrupt)
        await self.manager._cancel_move(self.owner(12.79), 'collection')
        self.assertTrue(self.manager.pause_event.is_set())

    async def test_real_navigator_blocks_overlap_and_old_owner_cannot_clear_new_handle(self):
        loop=asyncio.get_running_loop()
        ack=loop.create_future();ack.set_result(N(goals_canceling=[1]))
        first_result=loop.create_future();second_result=loop.create_future()
        first=N(accepted=True, cancel_goal_async=Mock(return_value=ack), get_result_async=Mock(return_value=first_result))
        second=N(accepted=True, cancel_goal_async=Mock(return_value=ack), get_result_async=Mock(return_value=second_result))
        accepted=[]
        for handle in (first,second):
            future=loop.create_future();future.set_result(handle);accepted.append(future)
        client=N(server_is_ready=lambda:True,send_goal_async=Mock(side_effect=accepted))
        nav=Navigator.__new__(Navigator)
        nav.node=N(position={'x':0.,'y':0.},motion_ready=lambda:True)
        nav.client=client;nav.through=object();nav.spin=object();nav.tree_dir=Path('.')
        nav._busy=nav._faulted=nav.cancel_requested=nav._cancel_sent=False
        nav.goal_handle=None;nav._idle=asyncio.Event();nav._idle.set();nav._cancel_lock=asyncio.Lock()
        nav._pose=Mock(return_value=object())
        self.manager.navigator=nav
        first_owner=asyncio.create_task(nav.go_to(1.,0.,0.));self.tasks.append(first_owner)
        for _ in range(30):
            if nav.goal_handle is first:break
            await asyncio.sleep(0)
        self.assertIs(nav.goal_handle,first)
        async def delayed():
            await asyncio.sleep(12.79*SCALE)
            first_result.set_result(N(status=5))
        sender=asyncio.create_task(delayed());self.tasks.append(sender)
        cancel=asyncio.create_task(self.manager._cancel_move(first_owner,'collection'));self.tasks.append(cancel)
        await asyncio.sleep(.11)
        self.assertEqual(await nav.go_to(2.,0.,0.),NavigationResult.FAILED)
        self.assertEqual(client.send_goal_async.call_count,1)
        self.assertIs(nav.goal_handle,first)
        self.assertEqual(await cancel,NavigationResult.CANCELED)
        self.assertTrue(first_owner.done());self.assertIsNone(nav.goal_handle)
        next_owner=asyncio.create_task(nav.go_to(2.,0.,0.));self.tasks.append(next_owner)
        for _ in range(30):
            if nav.goal_handle is second:break
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertIs(nav.goal_handle,second)
        self.assertEqual(client.send_goal_async.call_count,2)
        first.cancel_goal_async.assert_called_once();second.cancel_goal_async.assert_not_called()
        second_result.set_result(N(status=4))
        self.assertEqual(await next_owner,NavigationResult.SUCCEEDED)
