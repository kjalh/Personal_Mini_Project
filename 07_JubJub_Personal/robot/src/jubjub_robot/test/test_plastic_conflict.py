import unittest,asyncio
from unittest.mock import Mock,AsyncMock,patch
import test_field_patrol as fixtures

class PlasticConflict(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f=fixtures.FieldPatrol();f.setUp()
        self.m,self.inputs,self.picker,self.target=f.m,f.inputs,f.picker,f.target
        self.target=dict(self.target,bbox=[283,179,384,304],material='plastic')
        self.picker.pick_contact=630
        self.picker.last_servo_positions={1:500,2:500,3:500,4:500,5:500,10:630}
        self.picker.verify_servos=AsyncMock(return_value=True)

    async def strong_images(self, **opts):
        first=dict(stamp=dict(sec=100,nanosec=0),class_id=0,class_name='general',confidence=.8,
                   bbox=[153,84,472,356],depth_m=0.,depth_sample_ratio=.003,has_depth=False)
        current=dict(first,stamp=dict(sec=101,nanosec=0),bbox=[156,92,470,357])
        if opts.get('measured_far'):current.update(has_depth=True,depth_m=.32)
        if opts.get('hand'):current['class_name']='hand'
        if opts.get('floor'):current['bbox']=self.target['bbox']
        if opts.get('side'):current['bbox']=[0,40,180,359]
        if opts.get('duplicate'):current['stamp']=first['stamp']
        self.m._pick_conflict_candidate=first
        self.m.latest_candidates=[current,dict(current)] if opts.get('two') else [current]
        async def sleep(dt):
            if opts.get('stop'):self.m.request_stop()
        with patch('jubjub_robot.jubjub_manager.asyncio.sleep',new=sleep):
            return await self.m._contact_and_image_carry(self.target)

    async def test_two_stable_contact_reads_and_actual_closeup_shape_allow_conditional_carry(self):
        self.assertTrue(await self.strong_images())
        self.assertTrue(self.m._conditional_carry)
        self.assertEqual(self.picker.verify_servos.await_count,2)

    async def test_compressible_object_original_contact_delta_no_longer_vetoes(self):
        for original, now in ((622,658),(630,650),(600,660)):
            self.setUp()
            self.picker.pick_contact=original
            self.picker.last_servo_positions[10]=now
            self.assertTrue(await self.strong_images())
            self.assertEqual(self.picker.verify_servos.await_count,2)

    async def test_second_fresh_sample_lost_still_rejects(self):
        self.picker.pick_contact=622
        async def feedback():
            self.picker.last_servo_positions[10]=658 if self.picker.verify_servos.await_count==1 else 665
            return True
        self.picker.verify_servos.side_effect=feedback
        self.assertFalse(await self.strong_images())
        self.assertEqual(self.picker.verify_servos.await_count,2)

    async def test_contact_only_cannot_override_floor_hand_multiple_box_or_stop(self):
        for opts in [dict(measured_far=True),dict(hand=True),dict(floor=True),dict(side=True),
                     dict(duplicate=True),dict(two=True),dict(stop=True)]:
            self.setUp()
            self.assertFalse(await self.strong_images(**opts))
        for pulse in (None,155,665,666):
            self.setUp();self.picker.last_servo_positions[10]=pulse
            self.assertFalse(await self.strong_images())

    async def test_conditional_carry_without_release_verification_is_not_collected(self):
        async def status(target):
            self.m._pick_depth_conflict=True
            self.m._conditional_carry=True
            return 'unknown'
        self.m._pick_visual_status=status
        self.m._contact_and_image_carry=AsyncMock(return_value=True)
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,['plastic'])
        self.assertFalse(self.m.bin_sorter.has_items())
        self.assertTrue(self.m.unconfirmed_deposits)

    async def test_conditional_carry_with_release_verification_is_collected(self):
        async def status(target):
            self.m._pick_depth_conflict=True
            self.m._conditional_carry=True
            return 'unknown'
        self.m._pick_visual_status=status
        self.m._contact_and_image_carry=AsyncMock(return_value=True)
        self.picker.release_verified=True
        await self.m.handle_detection(self.target)
        self.assertTrue(self.m.bin_sorter.has_items())
        self.assertFalse(self.m.unconfirmed_deposits)

    async def test_actual_deposit_requires_release_change_for_conditional_carry(self):
        from test_pick_executor import FakeNode,FakeClient
        from jubjub_robot.pick_executor import PickExecutor
        from geometry_msgs.msg import TransformStamped
        from kinematics_msgs.srv import SetJointValue,SetRobotPose
        for changed in (False,True):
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
            executor.read_servo_positions=AsyncMock(return_value={**executor.last_servo_positions,10:630})
            executor.pick_contact=630;executor.require_release_check=True
            async def opened(pulse):
                self.assertIsNotNone(node.release_frames)
                executor._release_open_ns=123
                return 130
            executor.move_gripper=AsyncMock(side_effect=opened)
            def solve(req):
                fut=asyncio.get_running_loop().create_future()
                fut.set_result(SetRobotPose.Response(success=True,pulse=[500]*5))
                return fut
            executor.ik_client.call_async=solve
            with patch('jubjub_robot.pick_executor.asyncio.sleep',new=AsyncMock()), \
                 patch('jubjub_robot.pick_executor._release_change',return_value=changed) as verify:
                result=await executor.deposit('plastic')
            self.assertEqual(result,(True,None) if changed else (False,'deposit_grip_unconfirmed'))
            self.assertEqual(executor.release_verified,changed)
            verify.assert_called_once()

    async def replay(self,depths,**kwargs):
        self.clock=Mock();self.clock.monotonic.return_value=100.
        frames=iter(enumerate(depths,1))
        self.inputs.refine_candidate=AsyncMock(side_effect=[None if x is None else {'depth_m':x} for x in depths])
        async def step(dt):
            item=next(frames,None)
            self.clock.monotonic.return_value+=dt
            if item is None:
                self.clock.monotonic.return_value=108.
                return
            i,_=item
            c=dict(stamp=dict(sec=20+i,nanosec=0),class_id=0,class_name='general',confidence=.8,
                   bbox=[153,84,472,356],depth_m=0.,depth_sample_ratio=.003,has_depth=False)
            if kwargs.get('floor'):c.update(bbox=self.target['bbox'],depth_m=.32,has_depth=True)
            if kwargs.get('side'):c['bbox']=[0,40,180,359]
            if kwargs.get('duplicate'):c['stamp']['sec']=20
            self.m.update_candidates([c,dict(c)] if kwargs.get('two') else [c])
            if kwargs.get('stop'):self.m.request_stop()
        with patch('jubjub_robot.jubjub_manager.time',self.clock),patch('jubjub_robot.jubjub_manager.asyncio.sleep',new=step):
            return await self.m._recheck_conflicted_carry(self.target)

    async def test_two_new_near_depths_resolve_with_fresh_grip(self):
        self.assertEqual(await self.replay([.19,.18]),'held')
        self.assertEqual(self.picker.verify_servos.await_count,2)
        self.assertFalse(self.picker.gripper_moves)

    async def test_far_missing_or_inconsistent_never_becomes_held(self):
        for depths in ([.372,.371],[None,None,None],[.19,.32,.19],[.19]):
            self.setUp()
            self.assertEqual(await self.replay(depths),'unknown')

    async def test_ambiguity_floor_side_stop_and_duplicate_stay_unknown(self):
        for options in [dict(floor=True),dict(side=True),dict(two=True),dict(stop=True),dict(duplicate=True)]:
            self.setUp()
            self.assertEqual(await self.replay([.19,.18],**options),'unknown')

    async def test_empty_jaw_and_missing_servo_feedback_never_resolve(self):
        for pulse in (None,155,665,666):
            self.setUp()
            self.picker.last_servo_positions[10]=pulse
            self.assertEqual(await self.replay([.19,.18]),'unknown')
        self.setUp();self.picker.verify_servos.return_value=False
        self.assertEqual(await self.replay([.19,.18]),'unknown')

    async def test_unknown_conflict_does_not_open_or_deposit(self):
        async def status(target):
            self.m._pick_depth_conflict=True
            return 'unknown'
        self.m._pick_visual_status=status
        self.m._recheck_conflicted_carry=AsyncMock(return_value='unknown')
        with self.assertRaisesRegex(RuntimeError,'carry_depth_unconfirmed'):
            await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.gripper_moves)
        self.assertFalse(self.picker.deposited)
        self.assertTrue(self.m.stop_requested)
        self.assertTrue(self.m._arm_fault)

    async def test_resolved_conflict_deposits_original_material(self):
        async def status(target):
            self.m._pick_depth_conflict=True
            return 'unknown'
        self.m._pick_visual_status=status
        self.m._recheck_conflicted_carry=AsyncMock(return_value='held')
        await self.m.handle_detection(self.target)
        self.assertEqual(self.picker.deposited,['plastic'])
        self.assertFalse(self.m.stop_requested)
