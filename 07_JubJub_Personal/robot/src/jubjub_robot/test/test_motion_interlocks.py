"""Operator transitions, interrupted grasp and bin transfer. No physical I/O."""
import asyncio
import unittest
from unittest.mock import AsyncMock,Mock,patch
from types import SimpleNamespace as NS
import numpy as np
from geometry_msgs.msg import TransformStamped
from kinematics_msgs.srv import SetJointValue, SetRobotPose
from jubjub_robot.jubjub_manager import JubjubManager, RobotState
from jubjub_robot.pick_executor import PickExecutor
from jubjub_robot.bin_sorter import BinSorter
from jubjub_robot.robot_types import NavigationResult
from test_server_protocol import ControllableNavigator, FakeAdapter
from test_v2_collection_pipeline import FakeInputs, FakeNavigator, FakePickExecutor, make_track
from test_pick_executor import FakeClient, FakeNode

DATA = {"patrol_id": 310}
POINT = {"seq": 0, "x": 2., "y": 0.}


class Interlocks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.io, self.nav, self.net = FakeInputs(), ControllableNavigator(), FakeAdapter()
        self.m = JubjubManager(self.net, self.nav, None, self.io)
        self.m.state = RobotState.PATROLLING
        self.m.patrol_id = DATA["patrol_id"]
        self.m.home = {"x": -2., "y": 0.}
        self.m.waypoint_collection = True

    async def test_same_tick_resume_cannot_erase_stop(self):
        task = asyncio.create_task(self.m._move_once(POINT, True, None, False))
        try:
            await asyncio.wait_for(self.nav.started.wait(), .5)
            self.assertTrue((await self.m.accept_stop(DATA))[0])
            accepted, _ = await self.m.accept_resume(DATA)
            self.assertFalse(accepted, "pause was erased before the navigation owner saw it")
            self.assertEqual((await asyncio.wait_for(task, .5))[0], NavigationResult.PAUSED)
            self.assertTrue(self.nav.canceled)
            self.assertTrue((await self.m.accept_resume(DATA))[0])
        finally:
            self.nav.finish.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_return_requires_physical_stop_after_terminal_result(self):
        pending, release = asyncio.Event(), asyncio.Event()
        async def odometry():
            pending.set()
            await release.wait()
            return True
        self.io.wait_stopped = odometry
        task = asyncio.create_task(self.m._move_once(POINT, True, None, False))
        try:
            await asyncio.wait_for(self.nav.started.wait(), .5)
            await self.m.accept_stop(DATA)
            await asyncio.wait_for(pending.wait(), .5)
            self.assertFalse(self.nav.moving)
            self.assertFalse((await self.m.accept_return(DATA))[0], "terminal result alone released pause")
            release.set()
            await asyncio.wait_for(task, .5)
            self.assertTrue((await self.m.accept_return(DATA))[0])
        finally:
            release.set()
            self.nav.finish.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_stop_after_observation_must_not_drive_with_arm_down(self):
        self.m.pick_executor = FakePickExecutor()
        await self.m._prepare_view(True)
        self.m.request_stop("low_battery")
        self.nav.finish.set()
        try:
            await self.m.return_home("aborted")
        except RuntimeError as exc:
            self.assertIn("arm", str(exc))
        self.assertEqual(self.nav.goals, [], "unverified travel pose on return")

    async def test_position_reset_cannot_clear_a_live_old_patrol(self):
        release = asyncio.Event()
        self.m.patrol_task = asyncio.create_task(release.wait())
        self.io.set_initial_pose = Mock()
        self.m.pose_reset_wait_s = .4
        await self.m.accept_stop(DATA)
        try:
            await self.m.handle_command({"type":"pose_reset","message_id":"reset",
                                         "data":{"position":dict(self.io.position)}})
            self.assertFalse(self.net.acks[-1][1], "unfinished task was reported as reset")
            self.assertNotEqual(self.m.state, RobotState.IDLE)
            self.assertFalse((await self.m.accept_start({**DATA, "home":self.m.home,"points":[POINT]}))[0])
        finally:
            release.set()
            await self.m.patrol_task

    async def test_low_battery_during_descent_blocks_return_even_when_power_recovers(self):
        bus = FakeNode(FakeClient())
        picker = PickExecutor(bus)
        self.m.pick_executor = picker
        bus.position = self.io.position
        bus.manager = self.m
        bus.motion_ready = lambda: True
        bus.destroy_client = bus.destroy_publisher = Mock()
        fk = FakeClient()
        fk.response = SetJointValue.Response(success=True, solution=True)
        fk.response.pose.position.z = .25
        bus.create_client = Mock(return_value=fk)
        arm = Mock()
        arm.get_subscription_count.return_value = 1
        bus.create_publisher = Mock(return_value=arm)
        tip = TransformStamped()
        tip.transform.translation.z = .25
        def lookup(a,b,t):
            if b == "end_effector_link":
                return tip
            tr = TransformStamped()
            tr.transform.rotation.w = 1.
            return tr
        bus.lookup_transform = lookup
        bus.ik_client.response = SetRobotPose.Response(success=True, pulse=[501]*5)
        actual = dict.fromkeys(picker.SERVO_IDS, 500)
        def publish(msg):
            for joint in msg.position:
                actual[joint.id] = int(joint.position)
            if arm.publish.call_count == 2:
                self.m.request_stop("low_battery")
        arm.publish.side_effect = publish
        picker.read_servo_positions = AsyncMock(side_effect=lambda ids: {i:actual[i] for i in ids})
        picker.move_gripper = AsyncMock(return_value=130)
        self.assertTrue(await picker.verify_servos())
        picker.prepare_view = AsyncMock(return_value=True)
        self.m.points = [POINT]
        self.nav.finish.set()
        async def visit(_):
            await self.m.handle_detection(make_track(44,x=.2))
            return NavigationResult.SUCCEEDED
        self.m._visit_point = visit
        with patch("jubjub_robot.pick_executor.asyncio.sleep", new_callable=AsyncMock):
            await self.m.run_patrol()
        self.assertEqual(arm.publish.call_count, 2, self.net.events)
        self.assertFalse(self.nav.goals, "returned to home with arm still at floor")
        self.assertEqual(self.m.state, RobotState.ERROR)
        self.assertEqual(self.net.events[-1][0], "error")

    async def test_lost_item_in_flight_cannot_confirm_success_from_empty_bin(self):
        s = BinSorter(None)
        s.record('plastic')
        s.scan_for_sides = AsyncMock(return_value={0:(.2,.08,.15)})
        from test_bin_clearance import install_drop_test_path
        goal = install_drop_test_path(s, "left")
        s._plan_drop = AsyncMock(return_value=goal)
        s._move_steps = AsyncMock(return_value=True)
        s._read_gripper_pulse = AsyncMock(side_effect=[510,665,664])
        blank = np.full((180,320,3), 114, np.uint8)
        loaded = blank.copy()
        loaded[55:130,110:205] = (20,15,244)
        s._fresh_hover_frame = AsyncMock(side_effect=[loaded,loaded,blank])
        success, reason = await s.empty_at_home()
        self.assertFalse(success, "basket changed but object lost before release")
        self.assertTrue(s.has_items())
        self.assertIn("grip", reason)
