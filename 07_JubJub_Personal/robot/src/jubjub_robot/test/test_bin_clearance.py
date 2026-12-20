import asyncio,math,unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,Mock
from jubjub_robot.bin_sorter import BinSorter,BIN_ARM_PULSES,MARKER_FOR_SIDE
from jubjub_robot.bin_clearance import tip,validate,segment,Clearance


def inverse(xyz):
    x,y,z=xyz;r=math.hypot(x,y);total=math.radians(150)
    rw=r-.172*math.sin(total);zw=z-.22736-.172*math.cos(total)
    cosq=(rw*rw+zw*zw-2*.13**2)/(2*.13**2)
    if abs(cosq)>1:return None
    q2=math.acos(cosq)
    q1=math.atan2(rw,zw)-math.atan2(.13*math.sin(q2),.13+.13*math.cos(q2))
    q3=total-q1-q2
    return tuple(round(v)for v in (500+math.degrees(math.atan2(y,x))/.24,
        500-math.degrees(q1)/.24,500-math.degrees(q2)/.24,500-math.degrees(q3)/.24,508))


def install_drop_test_path(sorter,side):
    """Supply the new preflight contract to older tests focused on grip/inventory."""
    sorter.fk_offset=(0.,0.,.0271)  # recorded calibration for this route
    hover=BIN_ARM_PULSES[side][0];offset=tuple(sorter.fk_offset)
    start=tip(hover,offset);sign=1 if side=='left' else -1
    xyz=((start[0],start[1],.306),(.19,start[1],.306),(.22,sign*.165,.15))
    stages=tuple(inverse(tuple(v-o for v,o in zip(point,offset)))for point in xyz)
    validate(hover,stages,offset)
    sorter._drop_paths[side]=(stages,offset)
    sorter._read_positions=AsyncMock(side_effect=[hover,*stages])
    return stages[-1]


class BinClearance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sorter=BinSorter(None)
        self.sorter.fk_offset=(0.,0.,.0271)
        self.sorter.drop_points_base={3:(.22,-.165,.15),0:(.22,.165,.15)}
        self.sorter._ensure_ros_io=Mock()
        self.sorter._move_steps=AsyncMock(return_value=True)
        self.ik_calls=0;self.fail_ik=0;self.bad_fk=False
        def future(value):
            f=asyncio.get_running_loop().create_future();f.set_result(value);return f
        def fk(req):
            x,y,z=tip(req.joint_value)
            return future(N(success=True,solution=True,pose=N(position=N(x=x+(.03 if self.bad_fk else 0),y=y,z=z))))
        def ik(req):
            self.ik_calls+=1
            pulses=inverse(req.position)
            return future(N(success=bool(pulses) and self.ik_calls!=self.fail_ik,pulse=pulses or ()))
        self.sorter._fk_client=N(service_is_ready=lambda:True,call_async=fk)
        self.sorter._ik_client=N(service_is_ready=lambda:True,call_async=ik)

    async def test_real_geometry_three_stages_both_sides(self):
        for side in ('left','right'):
            result=await self.sorter._plan_drop(side)
            self.assertIsNotNone(result)
            stages,offset=self.sorter._drop_paths[side]
            self.assertEqual(len(stages),3)
            xyz=[tip(p,offset)for p in stages]
            self.assertGreater(xyz[0][2],.298)
            self.assertGreater(xyz[1][0],.18)
            self.assertLess(xyz[2][2],.16)
            self.assertGreaterEqual(validate(BIN_ARM_PULSES[side][0],stages,offset)[1]['min_z'],.29)
        self.assertEqual(self.ik_calls,6)
        self.sorter._move_steps.assert_not_awaited()

    async def test_any_stage_ik_or_fk_failure_does_not_enter_basket(self):
        for failing in (1,2,3):
            self.setUp();self.fail_ik=failing
            self.sorter.record('general')
            self.sorter.scan_for_sides=AsyncMock(return_value={3:(.22,-.165,.15)})
            self.sorter._fresh_hover_frame=AsyncMock()
            ok,reason=await self.sorter.empty_at_home()
            self.assertFalse(ok)
            self.assertIn('drop_pose_unconfirmed',reason)
            self.sorter._fresh_hover_frame.assert_not_awaited()
            self.assertTrue(self.sorter.bins['right'])
            # Only final travel-pose cleanup is allowed; no gripper or basket target.
            self.assertTrue(all(not isinstance(c.args[0][0],int) for c in self.sorter._move_steps.await_args_list))
        self.setUp();self.bad_fk=True
        self.assertIsNone(await self.sorter._plan_drop('right'))
        self.assertEqual(self.ik_calls,0)

    async def test_release_after_lift_exit_lower_and_retract_reverse(self):
        goal=await self.sorter._plan_drop('right')
        stages,offset=self.sorter._drop_paths['right']
        self.sorter._read_positions=AsyncMock(side_effect=[BIN_ARM_PULSES['right'][0],*self.sorter._drop_paths['right'][0]])
        self.sorter._read_gripper_pulse=AsyncMock(return_value=648)
        self.assertEqual(await self.sorter._drop_to_side('right',goal),(True,None))
        moves=[c.args[0][0]for c in self.sorter._move_steps.await_args_list]
        self.assertEqual(moves,[*stages,130,stages[1],stages[0],BIN_ARM_PULSES['right'][0]])
        self.assertEqual(self.sorter._read_gripper_pulse.await_count,3)
        prior=BIN_ARM_PULSES['right'][0]
        for call in self.sorter._move_steps.await_args_list:
            pose,duration=call.args[0]
            if isinstance(pose,int):continue
            self.assertLessEqual(max(abs(a-b) for a,b in zip(prior,pose))/duration,150.001)
            prior=pose

    async def test_stage_stop_servo_failure_or_lost_grip_never_opens(self):
        for failing in (0,1,2):
            self.setUp();goal=await self.sorter._plan_drop('right')
            self.sorter._read_positions=AsyncMock(side_effect=[BIN_ARM_PULSES['right'][0],*self.sorter._drop_paths['right'][0]])
            self.sorter._read_gripper_pulse=AsyncMock(return_value=648)
            self.sorter._move_steps.side_effect=[True]*failing+[False]
            ok,_=await self.sorter._drop_to_side('right',goal)
            self.assertFalse(ok)
            self.assertTrue(all(not isinstance(c.args[0][0],int)for c in self.sorter._move_steps.await_args_list))
        for pulse in (None,155,665):
            self.setUp();goal=await self.sorter._plan_drop('right')
            self.sorter._read_positions=AsyncMock(side_effect=[BIN_ARM_PULSES['right'][0],*self.sorter._drop_paths['right'][0]])
            self.sorter._read_gripper_pulse=AsyncMock(return_value=pulse)
            self.assertFalse((await self.sorter._drop_to_side('right',goal))[0])
            self.assertEqual(self.sorter._move_steps.await_count,1)

    async def test_unplanned_or_changed_pose_offset_has_no_commands(self):
        self.assertFalse((await self.sorter._drop_to_side('right',(500,)*5))[0])
        goal=await self.sorter._plan_drop('right')
        self.sorter.fk_offset=(0.,0.,0.)
        self.assertFalse((await self.sorter._drop_to_side('right',goal))[0])
        self.sorter._move_steps.assert_not_awaited()

    async def test_load_envelope_or_inside_drop_rejects_before_pick(self):
        self.sorter.clearance=Clearance(load_hang=.10)
        self.assertIsNone(await self.sorter._plan_drop('right'))
        self.sorter._move_steps.assert_not_awaited()
        self.setUp()
        self.sorter.drop_points_base[3]=(.15,-.165,.15)
        self.assertIsNone(await self.sorter._plan_drop('right'))
        self.assertEqual(self.ik_calls,0)

    async def test_actual_start_error_and_lost_grip_latch_no_cleanup_motion(self):
        goal=await self.sorter._plan_drop('right')
        self.sorter._read_positions=AsyncMock(return_value=(300,400,100,300,500))
        self.assertFalse((await self.sorter._drop_to_side('right',goal))[0])
        self.assertTrue(self.sorter._motion_fault)
        self.sorter._move_steps.assert_not_awaited()
        self.setUp();goal=await self.sorter._plan_drop('right')
        self.sorter._read_positions=AsyncMock(side_effect=[BIN_ARM_PULSES['right'][0],*self.sorter._drop_paths['right'][0]])
        self.sorter._read_gripper_pulse=AsyncMock(return_value=None)
        self.assertFalse((await self.sorter._drop_to_side('right',goal))[0])
        self.assertTrue(self.sorter._motion_fault)
        self.assertEqual(self.sorter._move_steps.await_count,1)

    async def test_measured_fk_can_reject_even_within_joint_pulse_tolerance(self):
        goal=await self.sorter._plan_drop('right')
        lift=self.sorter._drop_paths['right'][0][0]
        actual=(lift[0],lift[1]+20,lift[2]+20,lift[3]+20,lift[4])
        self.sorter._read_positions=AsyncMock(side_effect=[BIN_ARM_PULSES['right'][0],actual])
        self.sorter._read_gripper_pulse=AsyncMock(return_value=648)
        ok,reason=await self.sorter._drop_to_side('right',goal)
        self.assertFalse(ok)
        self.assertEqual(reason,'drop_measured_clearance_unconfirmed')
        self.assertTrue(self.sorter._motion_fault)
        self.sorter._read_gripper_pulse.assert_not_awaited()
        self.assertEqual(self.sorter._move_steps.await_count,1)

    def test_clearance_sampler_checks_whole_joint_segment(self):
        offset=(0.,0.,.0271)
        hover=BIN_ARM_PULSES['right'][0]
        start=tip(hover,offset)
        lift=inverse((start[0],start[1],.306-.0271))
        low_exit=inverse((.19,start[1],.285-.0271))
        with self.assertRaisesRegex(ValueError,'load_below_rim'):
            segment(lift,low_exit,'exit',offset)
        sideways=inverse((start[0]+.05,start[1],.306-.0271))
        with self.assertRaisesRegex(ValueError,'lift_drift'):
            segment(hover,sideways,'lift',offset)

    def test_old_single_segment_descends_inside_basket(self):
        start=BIN_ARM_PULSES['right'][0];old=(346,353,151,369,508)
        with self.assertRaisesRegex(ValueError,'lower_inside'):
            segment(start,old,'lower',(0.,0.,.0271))
        with self.assertRaises(ValueError):tip((500,500,500,500,1001))
        with self.assertRaises(ValueError):validate(start,(old,old),(0.,0.,.0271))
