"""A transient bad grip sample must not override a normal fresh recheck."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch
import test_grip_priority_629 as prior
import test_field_patrol as field


class GripRecheck(unittest.IsolatedAsyncioTestCase):
    def setup_executor(self, readings):
        fixture=prior.ActualDeposit629()
        executor,publisher=fixture.executor()
        fixture.proof(executor)
        values=iter(readings)
        async def read(ids):
            if ids==(10,):
                value=next(values)
                return None if value is None else {10:value}
            return {i:500 for i in ids}
        executor.read_servo_positions=AsyncMock(side_effect=read)
        return executor,publisher

    async def test_bad_carry_sample_then_normal_recheck_continues_deposit(self):
        for bad,good in ((665,660),(665,649),(None,650)):
            executor,_=self.setup_executor([bad,good,good])
            with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock), \
                 patch('jubjub_robot.pick_executor._release_change',return_value=True):
                self.assertEqual(await executor.deposit('plastic'),(True,None))
            executor.move_gripper.assert_awaited_once_with(130)
            self.assertTrue(executor.release_verified)

    async def test_bad_pre_release_sample_then_normal_recheck_continues_deposit(self):
        executor,_=self.setup_executor([649,665,660])
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock), \
             patch('jubjub_robot.pick_executor._release_change',return_value=True):
            self.assertEqual(await executor.deposit('general'),(True,None))
        executor.move_gripper.assert_awaited_once_with(130)

    async def test_persistently_bad_or_missing_feedback_still_does_not_open(self):
        for first,second in ((665,665),(None,None),(665,None),(155,155)):
            executor,_=self.setup_executor([first,second])
            with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock):
                success,_=await executor.deposit('plastic')
            self.assertFalse(success)
            executor.move_gripper.assert_not_awaited()

    async def test_no_collected_result_without_release_verification(self):
        executor,_=self.setup_executor([665,660,660])
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock), \
             patch('jubjub_robot.pick_executor._release_change',return_value=False):
            self.assertEqual(await executor.deposit('plastic'),(False,'deposit_grip_unconfirmed'))

    async def test_real_manager_does_not_stop_patrol_after_recovered_sample(self):
        fixture=field.FieldPatrol();fixture.setUp()
        manager=fixture.m
        executor,_=self.setup_executor([649,649,665,660,660])
        executor.node.manager=manager
        executor.pick=AsyncMock(return_value=(True,None))
        executor.ready=Mock(return_value=True)
        original_deposit=executor.deposit
        async def checked_deposit(material):
            proof=executor.post_lift_grip_evidence
            self.assertIsNotNone(proof)
            self.assertEqual(proof['owner'],executor.post_lift_grip_owner)
            self.assertIsInstance(proof['owner'],str)
            self.assertLess(proof['replied_at'][0],proof['replied_at'][1],repr(proof))
            self.assertLessEqual(proof['request_started'][0],proof['replied_at'][0],repr(proof))
            self.assertLessEqual(proof['replied_at'][0],proof['request_started'][1],repr(proof))
            return await original_deposit(material)
        executor.deposit=checked_deposit
        manager.pick_executor=executor
        manager._pick_visual_status=AsyncMock(side_effect=AssertionError('Depth must remain auxiliary'))
        real_sleep=asyncio.sleep
        async def short_sleep(duration):
            # Keep two measured replies distinct on Windows' coarse monotonic
            # clock; skip only the unrelated simulated arm travel delays.
            await real_sleep(.04 if duration==.12 else 0)
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new=short_sleep), \
             patch('jubjub_robot.pick_executor._release_change',return_value=True):
            await manager.handle_detection(fixture.target)
        self.assertFalse(manager.stop_requested)
        self.assertFalse(manager._arm_fault)
        self.assertTrue(manager.bin_sorter.has_items())
        self.assertEqual(fixture.adapter.events[-1][1]['result'],'collected')


if __name__=='__main__':unittest.main()
