"""#629: fresh post-lift grip evidence must precede optional visual/depth checks."""
import unittest
import asyncio
import time
from unittest.mock import AsyncMock, Mock, patch
import test_field_patrol as fixtures


class GripPriority629(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f=fixtures.FieldPatrol();f.setUp()
        self.m,self.inputs,self.picker,self.target=f.m,f.inputs,f.picker,f.target
        self.picker.pick_contact=558
        self.picker.read_servo_positions=AsyncMock(return_value={10:558})
        self.picker.release_verified=True
        self.m._pick_visual_status=AsyncMock(return_value="unknown")
        self.m._open_gripper_safe=AsyncMock(return_value=True)

    async def test_first_629_contact_558_is_deposited_without_visual_timeout_or_open_on_floor(self):
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,["plastic"])
        self.assertEqual(self.picker.read_servo_positions.await_count,2)
        self.m._pick_visual_status.assert_not_awaited()
        self.m._open_gripper_safe.assert_not_awaited()
        self.assertTrue(self.m.bin_sorter.has_items())

    async def test_third_629_general_649_cannot_be_vetoed_by_29cm_model_depth(self):
        self.target=dict(self.target,material="general",class_name="general")
        self.picker.pick_contact=649
        self.picker.read_servo_positions=AsyncMock(return_value={10:649})
        async def old_conflict(_):
            self.m._pick_depth_conflict=True
            return "unknown"
        self.m._pick_visual_status=AsyncMock(side_effect=old_conflict)
        self.m._recheck_conflicted_carry=AsyncMock(return_value="unknown")
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,["general"])
        self.m._pick_visual_status.assert_not_awaited()
        self.m._recheck_conflicted_carry.assert_not_awaited()
        self.assertFalse(self.m.stop_requested)

    async def test_660_is_inclusive_and_contact_change_does_not_veto(self):
        self.picker.pick_contact=622
        self.picker.read_servo_positions=AsyncMock(side_effect=[{10:658},{10:660}])
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,["plastic"])
        self.m._pick_visual_status.assert_not_awaited()

    async def test_no_collected_record_without_release_confirmation(self):
        self.picker.release_verified=False
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,["plastic"])
        self.assertFalse(self.m.bin_sorter.has_items())
        self.assertTrue(self.m.unconfirmed_deposits)
        self.assertFalse(self.m.stop_requested)

    async def test_second_read_missing_or_outside_hold_range_preserves_command_and_prevents_deposit(self):
        for second,reason in [(None,"carry_feedback_unconfirmed"),(665,"carry_grip_lost"),(155,"carry_grip_lost")]:
            self.setUp()
            self.picker.read_servo_positions=AsyncMock(side_effect=[{10:649},None if second is None else {10:second}])
            self.m._pick_visual_status=AsyncMock(return_value="held")
            with self.assertRaisesRegex(RuntimeError,reason):
                await self.m.handle_detection(self.target)
            self.assertEqual(self.picker.deposited,[])
            self.m._open_gripper_safe.assert_not_awaited()

    async def test_pause_between_feedback_samples_never_starts_transfer_or_opens_grip(self):
        async def read(_):
            if self.picker.read_servo_positions.await_count==2:
                self.m.user_pause_event.set()
            return {10:649}
        self.picker.read_servo_positions.side_effect=read
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,[])
        self.m._open_gripper_safe.assert_not_awaited()

    async def test_proof_is_attached_once_and_cleared_even_after_transfer_exception(self):
        async def deposit(_):
            proof=self.picker.post_lift_grip_evidence
            self.assertTrue(proof['verified'])
            self.assertEqual(proof['samples'],(558,558))
            self.assertEqual(proof['owner'],self.picker.post_lift_grip_owner)
            raise RuntimeError('transport broke')
        self.picker.deposit=deposit
        with self.assertRaisesRegex(RuntimeError,'transport broke'):
            await self.m.handle_detection(self.target)
        self.assertIsNone(self.picker.post_lift_grip_evidence)
        self.assertIsNone(self.picker.post_lift_grip_owner)
        self.m._open_gripper_safe.assert_not_awaited()

    async def test_cancel_during_feedback_clears_proof_without_gripper_command(self):
        entered=asyncio.Event()
        async def read(_):
            entered.set();await asyncio.Event().wait()
        self.picker.read_servo_positions.side_effect=read
        task=asyncio.create_task(self.m.handle_detection(self.target))
        await entered.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertIsNone(self.picker.post_lift_grip_evidence)
        self.assertEqual(self.picker.deposited,[])
        self.m._open_gripper_safe.assert_not_awaited()


class ActualDeposit629(unittest.IsolatedAsyncioTestCase):
    def executor(self,pulse=660):
        from test_pick_executor import FakeClient,FakeNode
        from jubjub_robot.pick_executor import PickExecutor
        from geometry_msgs.msg import TransformStamped
        from kinematics_msgs.srv import SetJointValue,SetRobotPose
        node=FakeNode(FakeClient());executor=PickExecutor(node)
        node.manager=Mock(stop_requested=False)
        node.position=dict(x=0.,y=0.,yaw=0.)
        node.motion_ready=lambda:True
        node.motion_block_reason=lambda:None
        node.destroy_client=Mock();node.destroy_publisher=Mock()
        pub=Mock();pub.get_subscription_count.return_value=1
        node.create_publisher=Mock(return_value=pub)
        fk=FakeClient();fk.response=SetJointValue.Response(success=True,solution=True)
        fk.response.pose.position.x=.104;fk.response.pose.position.z=.265
        node.create_client=Mock(return_value=fk)
        tip=TransformStamped();tip.transform.translation.x=.104;tip.transform.translation.z=.265
        node.lookup_transform=lambda *_:tip
        executor.verify_servos=AsyncMock(return_value=True)
        executor.last_servo_positions={i:500 for i in executor.SERVO_IDS}
        executor.read_servo_positions=AsyncMock(return_value={**executor.last_servo_positions,10:pulse})
        executor.move_gripper=AsyncMock(return_value=130)
        calls=[]
        def solve(req):
            calls.append(req);f=asyncio.get_running_loop().create_future()
            f.set_result(SetRobotPose.Response(success=True,pulse=[500+len(calls)]*5));return f
        executor.ik_client.call_async=solve
        return executor,pub

    def proof(self,executor,values=(658,660),age=0.):
        now=time.monotonic()-age
        executor.post_lift_grip_owner='629-owned-pick'
        executor.post_lift_grip_evidence=dict(verified=True,owner='629-owned-pick',samples=values,
            request_started=(now-.22,now-.12),replied_at=(now-.20,now-.10))

    async def test_verified_route_accepts_660_without_original_contact_and_consumes_proof(self):
        executor,pub=self.executor()
        executor.pick_contact=None;self.proof(executor)
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock),patch('jubjub_robot.pick_executor._release_change',return_value=True)as release:
            self.assertEqual(await executor.deposit('plastic'),(True,None))
            release.assert_called_once()
            self.assertTrue(executor.release_verified)
            self.assertIsNone(executor.post_lift_grip_evidence)
            self.assertIsNone(executor.post_lift_grip_owner)
            # The consumed proof cannot expand a later unrelated legacy transfer.
            self.assertEqual(await executor.deposit('plastic'),(False,'deposit_grip_lost'))
        executor.move_gripper.assert_awaited()

    async def test_bad_owner_stale_or_invalid_proof_has_no_arm_or_release_command(self):
        for kind in ('owner','stale','range','unverified'):
            executor,pub=self.executor();self.proof(executor)
            if kind=='owner':executor.post_lift_grip_owner='another-pick'
            elif kind=='stale':self.proof(executor,age=3.)
            elif kind=='range':self.proof(executor,values=(658,665))
            else:executor.post_lift_grip_evidence['verified']=False
            self.assertEqual(await executor.deposit('plastic'),(False,'carry_feedback_unconfirmed'))
            pub.publish.assert_not_called();executor.move_gripper.assert_not_awaited()
            self.assertIsNone(executor.post_lift_grip_evidence)

    async def test_successful_release_command_without_bin_image_change_is_unconfirmed(self):
        executor,pub=self.executor();self.proof(executor)
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock),patch('jubjub_robot.pick_executor._release_change',return_value=False):
            self.assertEqual(await executor.deposit('general'),(False,'deposit_grip_unconfirmed'))
        executor.move_gripper.assert_awaited_once_with(130)
        self.assertFalse(executor.release_verified)

    async def test_verified_route_lost_live_feedback_during_carry_or_before_release_never_opens(self):
        for stage in ('carry','before_release'):
            for pulse in (None,155,665):
                executor,pub=self.executor(pulse);self.proof(executor)
                if stage=='before_release':
                    readings=iter([660,pulse,pulse,pulse])
                    async def read(ids):
                        if ids==(10,):
                            value=next(readings)
                            return None if value is None else {10:value}
                        return {i:500 for i in ids}
                    executor.read_servo_positions.side_effect=read
                with patch('jubjub_robot.pick_executor.asyncio.sleep',new_callable=AsyncMock):
                    self.assertEqual(await executor.deposit('plastic'),(False,'carry_feedback_unconfirmed'if pulse is None else'carry_grip_lost'))
                executor.move_gripper.assert_not_awaited()
                self.assertFalse(executor.release_verified)


if __name__=="__main__":unittest.main()
