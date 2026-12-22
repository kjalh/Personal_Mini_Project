import asyncio
import json
import os
import unittest

import yaml
from pathlib import Path
from xml.etree import ElementTree
from unittest.mock import AsyncMock, Mock, patch

from jubjub_robot.jubjub_manager import JubjubManager, RobotState
from jubjub_robot.robot_types import NavigationResult
from jubjub_robot.server_adapter import ServerAdapter


class TestEventRetry(unittest.IsolatedAsyncioTestCase):
    async def test_recovery_heartbeat_ends_after_fault_report(self):
        from jubjub_robot.main import recovery_heartbeat_loop

        adapter = Mock(ready=True, send_recovery_heartbeat=AsyncMock())
        manager = JubjubManager(adapter)
        manager.request_pause("lidar_unhealthy")
        counts = []

        async def tick(_):
            counts.append(adapter.send_recovery_heartbeat.await_count)
            if len(counts) == 1:
                manager.pause_deadline = 0.
            elif len(counts) == 2:
                manager.state = RobotState.ERROR
            elif len(counts) == 3:
                manager._clear_patrol(RobotState.ERROR)
            else:
                raise asyncio.CancelledError

        with patch("jubjub_robot.main.asyncio.sleep", tick), self.assertRaises(asyncio.CancelledError):
            await recovery_heartbeat_loop(adapter, manager)
        self.assertEqual(counts, [1, 1, 2, 2])

    def test_navigation_recovery_waits_before_short_backup(self):
        config = Path(__file__).resolve().parents[1] / "config"
        for filename in ("patrol_to_pose.xml", "patrol_through_poses.xml", "pick_to_pose.xml"):
            tree = ElementTree.parse(config / filename)
            root = tree.find("BehaviorTree/RecoveryNode")
            self.assertEqual(root.get("number_of_retries"), "2")
            recovery = root.find("ReactiveFallback/RoundRobin")
            self.assertEqual([n.tag for n in recovery], ["Wait", "BackUp"])
            self.assertEqual(float(recovery[1].get("backup_dist")), .10)
            self.assertIsNotNone(root.find(".//FollowPath"))
            self.assertEqual(len(root.findall(".//ClearEntireCostmap")), 2)

    def test_patrol_and_pick_trees_select_installed_profiles(self):
        config = Path(__file__).resolve().parents[1] / "config"
        with (config / "nav2_params_lidar_only.yaml").open(encoding="utf-8") as f:
            nav = yaml.safe_load(f)
        with (config / "nav2_controller_teb_trial.yaml").open(encoding="utf-8") as f:
            controller = yaml.safe_load(f)["controller_server"]["ros__parameters"]
        plans = nav["planner_server"]["ros__parameters"]
        defaults = nav["bt_navigator"]["ros__parameters"]
        for file, goal, xy, yaw, tolerance in [
            (defaults["default_nav_through_poses_bt_xml"], "ComputePathThroughPoses", .15, 3.15, .5),
            (defaults["default_nav_to_pose_bt_xml"], "ComputePathToPose", .15, 3.15, .5),
            ("pick_to_pose.xml", "ComputePathToPose", .08, .15, .05),
        ]:
            tree = ElementTree.parse(config / file)
            planner = tree.find(".//" + goal).get("planner_id")
            checker = tree.find(".//FollowPath").get("goal_checker_id")
            self.assertIn(planner, plans["planner_plugins"])
            self.assertIn(checker, controller["goal_checker_plugins"])
            self.assertEqual(plans[planner]["tolerance"], tolerance)
            self.assertEqual((controller[checker]["xy_goal_tolerance"], controller[checker]["yaw_goal_tolerance"]),
                             (xy, yaw))
        follow = controller["FollowPath"]
        self.assertEqual(follow["min_obstacle_dist"], .26)
        self.assertEqual(follow["max_vel_y"], nav["velocity_smoother"]["ros__parameters"]["max_velocity"][1])
        for name, layer in [("global_costmap", "obstacle_layer"), ("local_costmap", "voxel_layer")]:
            params = nav[name][name]["ros__parameters"]
            self.assertEqual(params[layer]["observation_sources"], "scan")
            self.assertEqual(params.get("filters", []), ["keepout_filter"] if name == "global_costmap" else [])

    async def test_battery_is_sent_without_map_pose_but_not_when_stale(self):
        from jubjub_robot.main import status_loop

        adapter = Mock(ready=True, send_status=AsyncMock())
        inputs = Mock(position=None, battery_voltage=11.4, latest_plan=None)
        inputs.ready.return_value = False
        inputs.battery_ready.side_effect = [True, False]
        sleeps = AsyncMock(side_effect=[None, asyncio.CancelledError])
        with patch("jubjub_robot.main.asyncio.sleep", sleeps), self.assertRaises(asyncio.CancelledError):
            await status_loop(adapter, JubjubManager(adapter), inputs)
        adapter.send_status.assert_awaited_once()
        data = adapter.send_status.await_args.args[0]
        self.assertEqual((data["position"], data["battery_voltage"]), (None, 11.4))

    async def test_matching_live_plan_is_resent_on_change_or_reconnect(self):
        from jubjub_robot.main import status_loop

        manager = JubjubManager(object())
        manager.patrol_id = 85
        adapter = ServerAdapter("ws://unused", 26, "test-token")
        adapter.ready = True
        first = adapter.websocket = Mock(send=AsyncMock())
        second = Mock(send=AsyncMock())
        route = [(0., 0.), (1., 1.), (2., 0.)]
        inputs = Mock(position={"x": 0., "y": 0., "yaw": 0.}, battery_voltage=12., latest_plan=(84, route))
        turns = 0

        async def tick(_):
            nonlocal turns
            turns += 1
            if turns == 1:
                inputs.latest_plan = (85, route)
            elif turns == 3:
                inputs.latest_plan = (85, [(0., 0.), (1., -1.), (2., 0.)])
            elif turns == 4:
                adapter.websocket = second
            elif turns == 5:
                raise asyncio.CancelledError

        with patch("jubjub_robot.main.asyncio.sleep", tick), self.assertRaises(asyncio.CancelledError):
            await status_loop(adapter, manager, inputs)
        def plans(socket):
            packets = [json.loads(call.args[0]) for call in socket.send.await_args_list]
            return [m["data"] for m in packets if m["type"] == "patrol_route"]
        self.assertEqual([data["points"][1]["y"] for data in plans(first)], [1., -1.])
        self.assertEqual(plans(second), plans(first)[-1:])
        self.assertEqual(plans(second)[0]["patrol_id"], 85)

    async def test_event_waits_for_connection_and_reuses_message_id(self):
        adapter = ServerAdapter("ws://unused", 1, "test-token")
        sent = []

        class Socket:
            async def send(self, raw):
                sent.append(json.loads(raw))
                if len(sent) == 1:
                    raise ConnectionError("lost ACK")
                adapter.pending_events[sent[-1]["message_id"]].set_result({"result": "ok"})

        task = asyncio.create_task(adapter.send_event("point_arrived", {
            "patrol_id": 1, "seq": 1, "result": "arrived",
        }))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertEqual(len(adapter.unacknowledged_events), 1)
        adapter.websocket = Socket()
        adapter.connected.set()
        await asyncio.wait_for(task, 3)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["message_id"], sent[1]["message_id"])
        self.assertEqual(len(adapter.unacknowledged_events), 0)

    async def test_servo_readiness_is_sent_only_after_server_schema_opt_in(self):
        picker = Mock()
        picker.ready.return_value = True
        manager = JubjubManager(object(), pick_executor=picker)
        pose = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("servo_ready", manager.status_data(pose, 11.4))
        with patch.dict(os.environ, {"ROBOT_STATUS_SERVO_READY": "1"}):
            self.assertIs(manager.status_data(pose, 11.4)["servo_ready"], True)
            picker.ready.return_value = False
            self.assertIs(manager.status_data(pose, 11.4)["servo_ready"], False)


class TestReturnHome(unittest.IsolatedAsyncioTestCase):
    async def test_normal_return_resumes_home_after_collection(self):
        manager = JubjubManager(Mock(send_event=AsyncMock()), navigator=Mock())
        manager.home = {"x": 1., "y": 2.}
        target = {"track_id": 38}
        manager._move_until_target = AsyncMock(side_effect=[
            (NavigationResult.FAILED, None), (NavigationResult.CANCELED, target),
            (NavigationResult.SUCCEEDED, None)])
        manager._approach_and_pick = AsyncMock()
        await manager.return_home("completed")
        home = {"seq": -1, "x": 1., "y": 2.}
        manager._approach_and_pick.assert_awaited_once_with(target, home)
        for call in manager._move_until_target.await_args_list:
            self.assertEqual(call.args, (home,))
            self.assertTrue(call.kwargs["returning"] and call.kwargs["allow_collection"])
        self.assertEqual(manager.state, RobotState.IDLE)

    async def test_urgent_returns_skip_collection(self):
        for reason, end in (("low_battery", "aborted"), ("patrol_stop", "stopped"), (None, "aborted")):
            manager = JubjubManager(Mock(send_event=AsyncMock()), navigator=Mock())
            manager.home = {"x": 1., "y": 2.}
            if reason:
                manager.request_stop(reason)
            manager._move_until_target = AsyncMock(return_value=(NavigationResult.SUCCEEDED, None))
            await manager.return_home(end)
            self.assertFalse(manager._move_until_target.await_args.kwargs["allow_collection"])

    async def test_canceled_return_clears_task_only_after_server_ack(self):
        acknowledged = asyncio.Event()
        reporting = asyncio.Event()
        sent = []

        class Adapter:
            async def send_event(self, kind, data):
                sent.append((kind, data))
                reporting.set()
                await acknowledged.wait()

        class Navigator:
            moving = False

            def ready(self):
                return True

            async def go_patrol(self, _x, _y):
                return NavigationResult.CANCELED

        class Inputs:
            position = {"x": 1.9, "y": 0.0, "yaw": 0.0}

            def motion_ready(self):
                return True

        manager = JubjubManager(Adapter(), navigator=Navigator(), inputs=Inputs())
        manager.patrol_id = 55
        manager.home = {"x": 0.0, "y": 0.0}
        task = asyncio.create_task(manager.return_home("stopped"))
        await asyncio.wait_for(reporting.wait(), 1)
        self.assertEqual(manager.patrol_id, 55)
        self.assertEqual(sent[0][0], "error")
        self.assertEqual(sent[0][1]["action"], "stopped")
        acknowledged.set()
        await task
        self.assertEqual(manager.state, RobotState.ERROR)
        self.assertIsNone(manager.patrol_id)
        self.assertIsNone(manager.home)

    def test_finished_task_reconciles_only_when_stopped_in_error(self):
        class Navigator:
            moving = True

        nav = Navigator()
        manager = JubjubManager(object(), navigator=nav)
        manager.state = RobotState.ERROR
        manager.patrol_id = 55
        self.assertFalse(manager.reconcile_finished_patrol())
        self.assertEqual(manager.patrol_id, 55)
        nav.moving = False
        self.assertTrue(manager.reconcile_finished_patrol())
        self.assertEqual(manager.state, RobotState.ERROR)
        self.assertIsNone(manager.patrol_id)

    async def test_two_skipped_points_return_home(self):
        class Adapter:
            def __init__(self):
                self.events = []

            async def send_event(self, kind, data):
                self.events.append((kind, data))

        class Navigator:
            def __init__(self):
                self.goals = []

            def ready(self):
                return True

            plan = staticmethod(list)

            async def go_patrol(self, x, y):
                self.goals.append((x, y))
                return NavigationResult.SUCCEEDED if (x, y) == (0, 0) else NavigationResult.FAILED

        class Inputs:
            position = {"x": 0.0, "y": 0.0, "yaw": 0.0}

            def ready(self):
                return True

            def motion_ready(self):
                return True

        adapter = Adapter()
        navigator = Navigator()
        manager = JubjubManager(adapter, navigator=navigator, inputs=Inputs())
        accepted, _ = await manager.accept_start({
            "patrol_id": 7, "home": {"x": 0, "y": 0},
            "points": [{"seq": 1, "x": 1, "y": 1}, {"seq": 2, "x": 2, "y": 2}],
        })
        self.assertTrue(accepted)
        await manager.run_patrol()
        self.assertEqual(navigator.goals[-1], (0, 0))
        self.assertEqual([kind for kind, _ in adapter.events],
                         ["point_arrived", "point_arrived", "patrol_end"])
        self.assertEqual(adapter.events[-1], ("patrol_end", {"patrol_id": 7, "result": "stopped"}))
        self.assertEqual(manager.state, RobotState.IDLE)

    async def test_offline_point_report_does_not_delay_home_goal(self):
        point_ack = asyncio.Event()

        class Adapter:
            async def send_event(self, kind, _data):
                if kind == "point_arrived":
                    await point_ack.wait()

        class Navigator:
            def __init__(self):
                self.goals = []

            def ready(self):
                return True

            plan = staticmethod(list)

            async def go_patrol(self, x, y):
                self.goals.append((x, y))
                return NavigationResult.SUCCEEDED

        class Inputs:
            def ready(self):
                return True

            def motion_ready(self):
                return True

        navigator = Navigator()
        manager = JubjubManager(Adapter(), navigator=navigator, inputs=Inputs())
        await manager.accept_start({
            "patrol_id": 8, "home": {"x": 0, "y": 0},
            "points": [{"seq": 1, "x": 1, "y": 1}],
        })
        task = asyncio.create_task(manager.run_patrol())
        await asyncio.sleep(0.1)
        self.assertEqual(navigator.goals, [(1, 1), (0, 0)])
        self.assertEqual(manager.state, RobotState.RETURNING)
        self.assertFalse(task.done())
        point_ack.set()
        await asyncio.wait_for(task, 1)
        self.assertEqual(manager.state, RobotState.IDLE)
