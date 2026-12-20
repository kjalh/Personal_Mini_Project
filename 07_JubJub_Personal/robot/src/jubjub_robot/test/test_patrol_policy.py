"""Exercise the patrol manager with sensor reports, Nav2 terminal results, and no ROS graph."""

import asyncio
import math
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jubjub_robot.jubjub_manager import JubjubManager, RobotState
from jubjub_robot.patrol_policy import PatrolPolicy
from jubjub_robot.robot_types import NavigationResult


class TestPatrolPolicy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = AsyncMock()
        self.goals = asyncio.Queue()
        self.terminal = None
        self.fault = None
        self.inputs = SimpleNamespace(
            position={"x": 0., "y": 0., "yaw": 0.}, battery_voltage=12.,
            wait_stopped=AsyncMock(return_value=True),
            ready=lambda: self.inputs.position is not None,
            motion_ready=lambda: self.fault is None, motion_block_reason=lambda: self.fault,
        )

        async def go_to(x, y):
            self.assertTrue(self.terminal is None or self.terminal.done())
            self.terminal = asyncio.get_running_loop().create_future()
            self.goals.put_nowait((x, y))
            return await self.terminal

        async def cancel():
            self.terminal.set_result(NavigationResult.CANCELED)

        self.manager = JubjubManager(SimpleNamespace(send_event=self.events),
            SimpleNamespace(go_patrol=go_to, plan=list, home_distance=math.dist, cancel=cancel, ready=lambda: True),
            inputs=self.inputs, policy=PatrolPolicy(recovery_timeout_s=.16))
        self.manager.waypoint_collection = False  # exercise the moving-collection profile
        self.point = {"seq": 1, "x": 2., "y": 0.}
        accepted, reason = await self.manager.accept_start({
            "patrol_id": 84, "home": {"x": 0., "y": 0.}, "points": [self.point]})
        self.assertTrue(accepted, reason)

    async def goal(self, x):
        self.assertEqual(await asyncio.wait_for(self.goals.get(), 1), (x, 0.))

    def fail_lidar(self):
        self.fault = "lidar_unhealthy"
        self.manager.check_motion(self.fault, driving=True)

    async def test_collection_interrupts_patrol_then_resumes_same_server_point(self):
        manager = self.manager
        manager.image_size = (640, 360)
        self.inputs.jpeg = b"frame"
        self.inputs.jpeg_received_at = self.inputs.tracks_received_at = time.monotonic()
        self.inputs.is_track_fresh = lambda stamp: True
        self.inputs.grasp_point = AsyncMock(return_value=None)
        picker = SimpleNamespace(ready=lambda: True, prepare_view=AsyncMock(return_value=True),
                                 pick=AsyncMock(return_value=(True, None)),
                                 deposit=AsyncMock(return_value=(True, None)))
        manager.pick_executor = picker
        track = {"track_id": 7, "material": "plastic", "bbox": [80, 80, 140, 160],
                 "x": .95, "y": 0., "z": .04, "depth_sample_ratio": .9,
                 "observed": True, "confidence": .9, "last_seen": {"sec": 2, "nanosec": 0}}
        manager._pick_visual_status = AsyncMock(return_value="absent")

        async def approach(x, y, yaw=None):
            self.assertEqual(self.terminal.result(), NavigationResult.CANCELED)
            self.inputs.position = {"x": x, "y": y, "yaw": 0.}
            for i in (3, 4):
                asyncio.get_running_loop().call_later(.04 * (i-2), manager.update_tracks,
                    [{**track, "last_seen": {"sec": i, "nanosec": 0}}])
            return NavigationResult.SUCCEEDED

        manager.navigator.go_to = AsyncMock(side_effect=approach)
        task = asyncio.create_task(manager.run_patrol())
        await self.goal(2.)
        manager.update_tracks([{**track, "last_seen": {"sec": 1, "nanosec": 0}}])
        manager.update_tracks([track])
        await self.goal(2.)
        manager.navigator.go_to.assert_awaited_once()
        picker.pick.assert_awaited_once()
        picker.deposit.assert_awaited_once_with("plastic")
        self.terminal.set_result(NavigationResult.SUCCEEDED)
        await self.goal(0.)
        self.terminal.set_result(NavigationResult.SUCCEEDED)
        await asyncio.wait_for(task, 1)
        events = [c.args for c in self.events.await_args_list]
        self.assertEqual([kind for kind, _ in events],
                         ["detection", "pick_result", "point_arrived", "patrol_end"])
        self.assertEqual(events[0][1]["detection_id"], events[1][1]["detection_id"])
        self.assertEqual(events[1][1]["result"], "collected")
        self.assertEqual(events[2][1]["seq"], self.point["seq"])

    async def test_two_outages_resume_point_then_home(self):
        task = asyncio.create_task(self.manager.run_patrol())
        for x in (2., 0.):
            await self.goal(x)
            self.fail_lidar()
            await asyncio.sleep(.02)
            self.assertTrue(self.terminal.done())
            self.assertTrue(self.goals.empty())
            self.fault = None
            await self.goal(x)
            self.terminal.set_result(NavigationResult.SUCCEEDED)
        await asyncio.wait_for(task, 1)
        self.assertEqual([c.args[0] for c in self.events.await_args_list], ["point_arrived", "patrol_end"])
        self.assertEqual(self.manager.state, RobotState.IDLE)

    async def test_lost_pose_and_repeated_warnings_expire_without_home_goal(self):
        task = asyncio.create_task(self.manager.run_patrol())
        await self.goal(2.)
        self.fail_lidar()
        first_deadline = self.manager.pause_deadline
        self.inputs.position = None
        self.fault = "pose_or_battery_unavailable"
        self.manager.request_pause(self.fault)
        self.assertEqual(first_deadline, self.manager.pause_deadline)
        await asyncio.wait_for(task, 1)
        self.assertTrue(self.goals.empty())
        self.events.assert_awaited_once()
        kind, event = self.events.await_args.args
        self.assertEqual((kind, event["code"], event["action"]), ("error", "device_failure", "stopped"))
        self.assertEqual(event["position"], {"x": 0., "y": 0.})
        self.assertIn("0.16s", event["detail"])
        self.assertEqual(self.manager.state, RobotState.ERROR)

    async def test_two_unreachable_points_still_try_third(self):
        self.manager.points = [{**self.point, "seq": i, "x": float(i)} for i in (1, 2, 3)]
        task = asyncio.create_task(self.manager.run_patrol())
        for x in (1., 1., 2., 2., 3., 0.):
            await self.goal(x)
            self.terminal.set_result(NavigationResult.FAILED if x in (1., 2.) else NavigationResult.SUCCEEDED)
        await asyncio.wait_for(task, 1)
        self.assertEqual([c.args[1]["result"] for c in self.events.await_args_list],
                         ["skipped", "skipped", "arrived", "completed"])

    async def test_budget_cancels_waypoint_and_returns_once(self):
        task = asyncio.create_task(self.manager.run_patrol())
        await self.goal(2.)
        self.inputs.position = {"x": 4., "y": 0., "yaw": 0.}
        self.inputs.battery_voltage = 9.95
        self.manager.check_motion(None, driving=True)
        self.manager.check_motion(None, driving=True)
        await self.goal(0.)
        self.terminal.set_result(NavigationResult.SUCCEEDED)
        await asyncio.wait_for(task, 1)
        error, end = [c.args[1] for c in self.events.await_args_list]
        self.assertEqual((error["code"], error["action"], end["result"]), ("low_battery", "returning", "aborted"))
        self.assertIn("9.988 V", error["detail"])

    async def test_hard_cutoff_blocks_even_the_return(self):
        self.fault, self.inputs.battery_voltage = "low_battery", 9.75
        await asyncio.wait_for(self.manager.run_patrol(), 1)
        self.assertTrue(self.goals.empty())
        errors = [c.args[1] for c in self.events.await_args_list]
        self.assertEqual([(e["code"], e["action"]) for e in errors],
                         [("low_battery", "returning"), ("return_failed", "stopped")])

    async def test_unexpected_action_cancellation_reports_without_return(self):
        task = asyncio.create_task(self.manager.run_patrol())
        await self.goal(2.)
        self.terminal.set_result(NavigationResult.CANCELED)
        await asyncio.wait_for(task, 1)
        self.assertTrue(self.goals.empty())
        self.assertEqual(self.events.await_args.args[1]["action"], "stopped")

    def test_policy_settings_and_threshold(self):
        self.assertEqual(PatrolPolicy().recovery_timeout_s, 30)
        with patch.dict(os.environ, {"JUBJUB_MOTION_RECOVERY_SECONDS": "45", "JUBJUB_RETURN_VOLTS_PER_M": ".05"}):
            policy = PatrolPolicy.from_env()
        self.assertEqual((policy.recovery_timeout_s, policy.required_home_voltage(4.)), (45., 10.0))
        for value in (0., -1., float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                PatrolPolicy(recovery_timeout_s=value)
            with self.assertRaises(ValueError):
                PatrolPolicy(return_volts_per_m=value)
