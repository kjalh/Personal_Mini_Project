"""Protocol events and malformed readings at the edges of movement. No ROS node."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace as NS
import numpy as np

from jubjub_robot.jubjub_manager import JubjubManager, RobotState
from jubjub_robot.robot_inputs import RobotInputs
from jubjub_robot.robot_types import NavigationResult
from jubjub_robot.bin_sorter import BinSorter
from jubjub_robot.motion_stop import StopMonitor
from test_server_protocol import ControllableNavigator, FakeAdapter
from test_v2_collection_pipeline import FakeInputs

class InvalidFeedback(unittest.TestCase):
    @staticmethod
    def stationary():
        obj = StopMonitor()
        for i in range(7):
            obj.update(i+1, 10+i*.1, 0., 0., 0., 0., 0., 0.)
        return obj

    def test_invalid_and_rewound_samples_cancel_old_stop_proof(self):
        for stamp in (float("nan"), float("inf"), 2):
            with self.subTest(stamp=stamp):
                mon = self.stationary()
                self.assertTrue(mon.stopped(10., 10.61))
                mon.update(stamp, 10.615, 0., 0., 0., 0., 0., 0.)
                self.assertFalse(mon.stopped(10., 10.62))

    def test_delayed_callback_cannot_shorten_drive_veto(self):
        mon = self.stationary()
        mon.command(10.59, .2, 0., 0.)
        mon.command(10.05, .2, 0., 0.)
        self.assertFalse(mon.stopped(10., 10.61))

    def test_invalid_quaternion_is_not_stopped(self):
        mon = self.stationary()
        obj = NS(stop_monitor=mon, get_clock=lambda:NS(now=lambda:NS(nanoseconds=9*10**9)))
        msg = NS(header=NS(stamp=NS(sec=9,nanosec=0)),
                 pose=NS(pose=NS(orientation=NS(x=0.,y=0.,z=0.,w=0.),position=NS(x=0.,y=0.))),
                 twist=NS(twist=NS(linear=NS(x=0.,y=0.),angular=NS(z=0.))))
        with patch("jubjub_robot.robot_inputs.time.monotonic",return_value=10.61):
            RobotInputs.on_odom(obj,msg)
        self.assertFalse(mon.stopped(10., 10.61))
        self.assertIsNone(getattr(obj,"odom_position",None))

    def test_both_motor_command_paths_subscribed(self):
        calls = Mock()
        obj = NS(create_subscription=calls,on_velocity=Mock())
        RobotInputs._subscribe_drive_commands(obj)
        self.assertEqual({c.args[1] for c in calls.call_args_list},
                         {"/cmd_vel","/controller/cmd_vel"})
        for c in calls.call_args_list:
            self.assertIs(c.args[2],obj.on_velocity)

class Recovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.io, self.nav = FakeInputs(), ControllableNavigator()
        self.m = JubjubManager(FakeAdapter(), self.nav, None, self.io)
        self.m.bin_sorter = BinSorter(None)

    async def test_pause_queued_before_home_rotation_dispatch(self):
        self.m.patrol_id = 308
        self.m.state = RobotState.RETURNING
        self.nav.go_to = AsyncMock(return_value=NavigationResult.SUCCEEDED)
        # Controller and operator both scheduled. The child navigation task runs last.
        align = asyncio.create_task(self.m._align_for_sort(dict(seq=-1,x=0.,y=0.)))
        pause = asyncio.create_task(self.m.accept_stop(dict(patrol_id=308)))
        self.assertTrue((await pause)[0])
        with self.assertRaisesRegex(RuntimeError,"home_sort_interrupted"):
            await align
        self.nav.go_to.assert_not_awaited()

    async def test_666_third_grasp_completed_without_after_image(self):
        s = self.m.bin_sorter
        s.record("general")
        s._move_steps = AsyncMock(return_value=True)
        s.scan_for_sides = AsyncMock(return_value={3:(.2,-.08,.15)})
        from test_bin_clearance import install_drop_test_path
        goal = install_drop_test_path(s, "right")
        s._plan_drop = AsyncMock(return_value=goal)
        s._read_gripper_pulse = AsyncMock(side_effect=[662,662,657]+[657]*15)
        s._fresh_hover_frame = AsyncMock(return_value=np.full((180,320,3),114,np.uint8))
        self.assertEqual(await s.empty_at_home(), (True, None))
        self.assertEqual(s._fresh_hover_frame.await_count, 2)
        self.assertNotIn("right", s.unverified_sides)
        self.assertTrue(s.can_store("general"))
        self.assertFalse(s.has_items())

    async def test_interrupted_release_stays_unverified(self):
        s = self.m.bin_sorter
        s.record("general")
        s._move_steps = AsyncMock(return_value=True)
        s.scan_for_sides = AsyncMock(return_value={3:(.2,-.08,.15)})
        s._plan_drop = AsyncMock(return_value=(500,)*5)
        s._read_gripper_pulse = AsyncMock(return_value=571)
        s._fresh_hover_frame = AsyncMock(return_value=np.full((180,320,3),114,np.uint8))
        s._drop_to_side = AsyncMock(side_effect=RuntimeError("bus timeout"))
        with self.assertRaisesRegex(RuntimeError,"bus timeout"):
            await s.empty_at_home()
        self.assertIn("right",s.unverified_sides)
        self.assertTrue(s.has_items())


class FinalArmCoordinates(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from geometry_msgs.msg import TransformStamped
        from kinematics_msgs.srv import SetJointValue
        from jubjub_robot.pick_executor import PickExecutor
        from test_pick_executor import FakeNode, FakeClient
        self.bus = bus = FakeNode(FakeClient())
        self.exec = picker = PickExecutor(bus)
        bus.manager = NS(stop_requested=False)
        bus.position = dict(x=0.,y=0.,yaw=0.)
        bus.motion_ready = lambda: True
        bus.destroy_client = Mock()
        bus.destroy_publisher = Mock()
        bus.create_publisher = Mock()
        bus.ik_client.call_async = Mock(side_effect=RuntimeError("unexpected IK request"))
        picker.verify_servos = AsyncMock(return_value=True)
        picker.last_servo_positions = dict.fromkeys(picker.SERVO_IDS,500)
        self.fk = fk = FakeClient()
        fk.response = SetJointValue.Response(success=True,solution=True)
        fk.response.pose.position.z = .25
        bus.create_client = Mock(return_value=fk)
        tip = TransformStamped()
        tip.transform.translation.z = .25
        tip.transform.rotation.w = 1.
        bus.lookup_transform = lambda *_:tip
        self.target = {"track_id":81,"x":.24,"y":0.,"z":.035,"last_seen":{"sec":1,"nanosec":0},"observed":True}

    async def test_out_of_reach_after_final_frame_change(self):
        with patch("jubjub_robot.pick_executor.do_transform_point",return_value=NS(point=NS(x=.258,y=.16,z=.035))):
            self.assertEqual(await self.exec.pick(self.target),(False,"outside_floor_pick_range"))
        self.bus.ik_client.call_async.assert_not_called()
        self.bus.create_publisher.assert_not_called()

    async def test_probe_rejects_same_post_transform_point(self):
        with patch("jubjub_robot.pick_executor.do_transform_point",return_value=NS(point=NS(x=.258,y=.16,z=.035))):
            self.assertEqual(await self.exec.check_pick_pose(self.target),(False,"outside_floor_pick_range"))
        self.bus.ik_client.call_async.assert_not_called()

    async def test_large_finite_fk_offset_does_not_move_gripper(self):
        self.fk.response.pose.position.x = .07
        with patch("jubjub_robot.pick_executor.do_transform_point",return_value=NS(point=NS(x=.24,y=0.,z=.035))):
            self.assertEqual(await self.exec.pick(self.target),(False,"fk_unavailable"))
        self.bus.ik_client.call_async.assert_not_called()
        self.bus.create_publisher.assert_not_called()

    async def test_large_finite_fk_offset_does_not_move_loaded_arm(self):
        self.fk.response.pose.position.x = .07
        self.assertEqual(await self.exec.deposit("plastic"),(False,"fk_unavailable"))
        self.bus.ik_client.call_async.assert_not_called()
        self.bus.create_publisher.assert_not_called()


class MarkerPlacement(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s = BinSorter(None)
        self.s._move_steps = AsyncMock(return_value=True)
        self.s._calibrate_fk_offset = AsyncMock(return_value=True)

    def test_passive_check_needs_two_separate_correctly_ordered_zones(self):
        from jubjub_robot.bin_sorter import marker_layout_issue
        left, right = (.23,.12,.13), (.23,-.12,.13)
        self.assertEqual(marker_layout_issue({0:left}),"marker_unconfirmed")
        self.assertEqual(marker_layout_issue({3:right,0:right}),"drop_zones_overlap")
        self.assertEqual(marker_layout_issue({3:left,0:right}),"drop_zones_reversed")
        self.assertIsNone(marker_layout_issue({0:left,3:right}))

    async def test_reversed_pair_across_rescan_is_not_a_valid_drop(self):
        self.s.scan_markers = AsyncMock(side_effect=[{3:(.23,.12,.13)}, {0:(.23,-.12,.13)}])
        with self.assertRaisesRegex(RuntimeError,"drop_zones_reversed"):
            await self.s.scan_for_sides(["left","right"])
        self.assertFalse(self.s.drop_points_base)

    def test_other_zone_can_veto_but_cannot_hold_up_one_side(self):
        goal=(.23,.02,.13)
        other=(.23,-.04,.13)
        self.s._validate_visible_zones({0:goal},{3:[other]})
        with self.assertRaisesRegex(RuntimeError,"drop_zones_overlap"):
            self.s._validate_visible_zones({0:goal},{3:[other]*3})
        self.s._validate_visible_zones({0:goal},{3:[(.23,-.12,.13)]*3})


class FinalDispatch(unittest.IsolatedAsyncioTestCase):
    """Pause after a completed leg, before its owner has run cancel()."""
    def setUp(self):
        from jubjub_robot.navigator import Navigator
        self.nav = Navigator.__new__(Navigator)
        self.nav.node = io = FakeInputs()
        self.nav.cancel_requested = False
        self.nav.on_feedback = Mock()
        self.nav.client = self.nav.spin = None
        self.nav.through = Mock()
        self.nav.through.send_goal_async.side_effect = AssertionError("sent later leg during stop")
        io.manager = self.m = JubjubManager(FakeAdapter(), self.nav, None, io)
        self.m.state = RobotState.PATROLLING
        self.m.patrol_id = 308

    async def blocked(self):
        self.assertEqual(await self.nav._send(self.nav.through, NS()), NavigationResult.CANCELED)
        self.nav.through.send_goal_async.assert_not_called()

    async def test_operator_between_two_legs(self):
        self.assertTrue((await self.m.accept_stop({"patrol_id": 308}))[0])
        await self.blocked()

    async def test_scan_pause_after_spin(self):
        self.m.request_pause("lidar_unavailable")
        await self.blocked()

    async def test_low_battery_ends_outbound_only(self):
        self.m.request_stop("low_battery")
        await self.blocked()
        self.m.state = RobotState.RETURNING
        response = asyncio.get_running_loop().create_future()
        response.set_result(NS(accepted=False))
        self.nav.through.send_goal_async.side_effect = None
        self.nav.through.send_goal_async.return_value = response
        self.assertEqual(await self.nav._send(self.nav.through, NS()), NavigationResult.FAILED)
        self.nav.through.send_goal_async.assert_called_once()

    async def test_shutdown_during_return(self):
        self.m.state = RobotState.RETURNING
        self.m.request_shutdown()
        await self.blocked()

    async def test_wrong_patrol_does_not_fence_active_leg(self):
        self.assertFalse((await self.m.accept_stop({"patrol_id": 307}))[0])
        response = asyncio.get_running_loop().create_future()
        response.set_result(NS(accepted=False))
        self.nav.through.send_goal_async.side_effect = None
        self.nav.through.send_goal_async.return_value = response
        self.assertEqual(await self.nav._send(self.nav.through, NS()), NavigationResult.FAILED)
        self.nav.through.send_goal_async.assert_called_once()


class AfterOcclusion(unittest.IsolatedAsyncioTestCase):
    """A possible rim grab can change the scene, even after releasing over the bin."""
    def make(self):
        s = BinSorter(node=None)
        s.record("general")
        s._move_steps = AsyncMock(return_value=True)
        s._calibrate_fk_offset = AsyncMock()
        s.scan_markers = AsyncMock(return_value={3: (.24, -.08, .15)})
        s._read_gripper_pulse = AsyncMock(side_effect=[571, 603, 606])
        s._plan_drop = AsyncMock(return_value=(500,)*5)
        s._drop_to_side = AsyncMock(return_value=(True, None))
        blank = np.full((240,320,3),105,np.uint8)
        item = blank.copy()
        item[63:175,62:147] = (21,131,230)
        return s, item, blank

    async def test_rim_still_occludes_after_open(self):
        s,item,blank = self.make()
        s._fresh_hover_frame = AsyncMock(side_effect=[item,blank,blank,item,blank])
        self.assertEqual(await s.empty_at_home(), (False,'right:bin_view_unconfirmed'))
        s._drop_to_side.assert_not_awaited()
        self.assertEqual(s._read_gripper_pulse.await_count,1)
        self.assertEqual(s.bins['right'],['general'])
        self.assertIn('right',s.unverified_sides)

    async def test_item_moved_to_other_end(self):
        s,item,blank = self.make()
        s._fresh_hover_frame = AsyncMock(side_effect=[item,blank,np.roll(item,112,axis=1),blank])
        self.assertEqual(await s.empty_at_home(), (False,'right:bin_view_unconfirmed'))
        s._drop_to_side.assert_not_awaited()

    async def test_small_shift_still_allows_one_retry(self):
        s,item,blank = self.make()
        s._fresh_hover_frame = AsyncMock(side_effect=[item,blank,np.roll(item,5,axis=0),item,blank])
        self.assertEqual(await s.empty_at_home(), (True,None))
        self.assertFalse(s.has_items())
        self.assertEqual(s._read_gripper_pulse.await_count,2)
        s._drop_to_side.assert_awaited_once()

    async def test_no_new_frame_after_reopening(self):
        s,item,blank = self.make()
        s._fresh_hover_frame = AsyncMock(side_effect=[item,blank,None])
        self.assertEqual(await s.empty_at_home(), (False,'right:bin_view_unconfirmed'))
        self.assertIn('right',s.unverified_sides)
        self.assertEqual(s._read_gripper_pulse.await_count,1)
