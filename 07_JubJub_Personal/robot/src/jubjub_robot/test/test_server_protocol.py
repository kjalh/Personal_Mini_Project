import asyncio
import json
import unittest
from uuid import uuid4

from jubjub_robot.jubjub_manager import JubjubManager, RobotState, to_server_state
from jubjub_robot.robot_types import NavigationResult
from jubjub_robot.server_adapter import SERVER_COMMANDS, ServerAdapter


class FakeAdapter:
    def __init__(self):
        self.acks = []
        self.events = []

    async def send_command_ack(self, command_id, accepted, reason=None):
        self.acks.append((command_id, accepted, reason))

    async def send_event(self, kind, data):
        self.events.append((kind, data))


class FakeInputs:
    def __init__(self, position=None):
        self.position = position or {"x": 1.0, "y": 0.0, "yaw": 0.0}
        self.battery_voltage = 11.8
        self.latest_plan = None
        self.initial_poses = []
        self.trail_resets = []

    def ready(self):
        return self.position is not None

    def motion_ready(self):
        return self.motion_block_reason() is None

    def motion_block_reason(self):
        return None if self.position is not None else "pose_or_battery_unavailable"

    async def wait_stopped(self, timeout=3.0):
        return True

    def set_initial_pose(self, x, y, yaw=0.0):
        self.initial_poses.append((x, y, yaw))

    def reset_trail(self, patrol_id=None):
        self.trail_resets.append(patrol_id)


class ControllableNavigator:
    def __init__(self):
        self.moving = False
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.canceled = False
        self.goals = []

    def ready(self):
        return True

    def plan(self, points):
        return list(points)

    def home_distance(self, start, home):
        return 1.0

    async def go_patrol(self, x, y):
        self.goals.append((x, y))
        self.moving = True
        self.canceled = False
        self.started.set()
        try:
            await self.finish.wait()
            return NavigationResult.CANCELED if self.canceled else NavigationResult.SUCCEEDED
        finally:
            self.moving = False

    async def go_to(self, x, y, yaw=None):
        return await self.go_patrol(x, y)

    async def cancel(self):
        self.canceled = True
        self.finish.set()


class TestTeamServerProtocol(unittest.IsolatedAsyncioTestCase):
    async def test_server_adapter_queues_all_five_commands(self):
        adapter = ServerAdapter("ws://localhost:8000/ws/robots", 26, "tok")
        incoming = [
            json.dumps({"type": cmd, "message_id": str(uuid4()), "data": {"patrol_id": 1}})
            for cmd in SERVER_COMMANDS
        ]

        class FakeWS:
            def __aiter__(self):
                self._it = iter(incoming)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration:
                    raise StopAsyncIteration

        adapter.websocket = FakeWS()
        await adapter.receive_loop()
        received = []
        while not adapter.server_commands.empty():
            received.append((await adapter.server_commands.get())["type"])
        self.assertEqual(tuple(received), SERVER_COMMANDS)

    async def test_stop_pauses_then_resume_completes_patrol(self):
        adapter = FakeAdapter()
        inputs = FakeInputs()
        nav = ControllableNavigator()
        manager = JubjubManager(adapter, nav, None, inputs)

        await manager.handle_command({
            "type": "patrol_start",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 201, "home": {"x": 0.0, "y": 0.0}, "points": [{"seq": 0, "x": 3.0, "y": 0.0}]},
        })
        await asyncio.wait_for(nav.started.wait(), timeout=2.0)

        # patrol_stop pauses in place (does NOT return home!)
        await manager.handle_command({
            "type": "patrol_stop",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 201},
        })
        self.assertEqual(manager.state, RobotState.PAUSED)
        self.assertEqual(to_server_state(manager.state), "paused")
        self.assertEqual(manager.patrol_id, 201)
        await asyncio.sleep(0.05)
        self.assertEqual(adapter.events, [])

        # patrol_resume resumes working -> arrives at seq=0 -> returns home -> completed
        nav.started.clear()
        nav.finish.set()
        await manager.handle_command({
            "type": "patrol_resume",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 201},
        })
        self.assertEqual(manager.state, RobotState.PATROLLING)
        await asyncio.wait_for(manager.patrol_task, timeout=2.0)
        self.assertEqual(manager.state, RobotState.IDLE)
        self.assertEqual(adapter.events[-1], ("patrol_end", {"patrol_id": 201, "result": "completed"}))

    async def test_stop_then_patrol_return_sends_stopped_end(self):
        adapter = FakeAdapter()
        inputs = FakeInputs()
        nav = ControllableNavigator()
        manager = JubjubManager(adapter, nav, None, inputs)

        await manager.handle_command({
            "type": "patrol_start",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 202, "home": {"x": 0.0, "y": 0.0}, "points": [{"seq": 0, "x": 3.0, "y": 0.0}]},
        })
        await asyncio.wait_for(nav.started.wait(), timeout=2.0)

        await manager.handle_command({
            "type": "patrol_stop",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 202},
        })
        self.assertEqual(manager.state, RobotState.PAUSED)

        nav.finish.set()
        await manager.handle_command({
            "type": "patrol_return",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 202},
        })
        await asyncio.wait_for(manager.patrol_task, timeout=2.0)
        self.assertEqual(manager.state, RobotState.IDLE)
        self.assertEqual(adapter.events, [("patrol_end", {"patrol_id": 202, "result": "stopped"})])

    async def test_pose_reset_from_paused_converges_acks_and_clears_without_patrol_end(self):
        adapter = FakeAdapter()
        inputs = FakeInputs(position={"x": 2.5, "y": 0.5, "yaw": 1.0})
        nav = ControllableNavigator()
        manager = JubjubManager(adapter, nav, None, inputs)
        manager.pose_reset_wait_s = 0.5

        await manager.handle_command({
            "type": "patrol_start",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 203, "home": {"x": 0.0, "y": 0.0}, "points": [{"seq": 0, "x": 3.0, "y": 0.0}]},
        })
        await asyncio.wait_for(nav.started.wait(), timeout=2.0)
        await manager.handle_command({
            "type": "patrol_stop",
            "message_id": str(uuid4()),
            "data": {"patrol_id": 203},
        })
        self.assertEqual(manager.state, RobotState.PAUSED)

        # Simulate AMCL converging to (0, 0) as soon as set_initial_pose is called
        orig_set = inputs.set_initial_pose
        def converge(x, y, yaw=0.0):
            orig_set(x, y, yaw)
            inputs.position = {"x": x, "y": y, "yaw": yaw}
        inputs.set_initial_pose = converge

        cmd_id = str(uuid4())
        await manager.handle_command({
            "type": "pose_reset",
            "message_id": cmd_id,
            "data": {"position": {"x": 0.0, "y": 0.0, "yaw": 0.0}},
        })
        self.assertEqual(adapter.acks[-1], (cmd_id, True, None))
        self.assertEqual(manager.state, RobotState.IDLE)
        self.assertIsNone(manager.patrol_id)
        self.assertEqual(inputs.initial_poses, [(0.0, 0.0, 0.0)])
        # Server closes task itself on pose_reset ACK; robot must NOT send patrol_end.
        self.assertEqual(adapter.events, [])

    async def test_pose_reset_rejected_when_moving_or_localization_fails(self):
        adapter = FakeAdapter()
        inputs = FakeInputs(position={"x": 4.0, "y": 0.0, "yaw": 0.0})
        nav = ControllableNavigator()
        manager = JubjubManager(adapter, nav, None, inputs)
        manager.pose_reset_wait_s = 0.15

        # Rejected when pose doesn't converge within 0.5m
        cmd_id = str(uuid4())
        await manager.handle_command({
            "type": "pose_reset",
            "message_id": cmd_id,
            "data": {"position": {"x": 0.0, "y": 0.0, "yaw": 0.0}},
        })
        self.assertEqual(adapter.acks[-1], (cmd_id, False, "localization_failed"))

    async def test_debug_frame_includes_phase_and_device_telemetry(self):
        import json
        from jubjub_robot.main import send_latest_debug_frame
        from jubjub_robot.server_adapter import ServerAdapter

        sent = []

        class FakeSocket:
            async def send(self, payload):
                sent.append(json.loads(payload))

        adapter = ServerAdapter("ws://example", 1, "tok")
        adapter.ready = True
        adapter.websocket = FakeSocket()
        inputs = FakeInputs()
        inputs.lidar_healthy = False
        inputs.motion_block_reason = lambda: "lidar_unhealthy"
        inputs.get_debug_frame = lambda: {
            "stamp": {"sec": 100, "nanosec": 5},
            "frame_id": "map",
            "image_frame_id": "depth_cam_color_optical_frame",
            "jpeg": b"\xff\xd8test\xff\xd9",
            "tracks": [],
        }
        manager = JubjubManager(adapter, None, None, inputs)
        manager.image_size = (640, 360)
        manager.active_track_id = 19
        manager.request_pause("lidar_unhealthy")

        stamp = await send_latest_debug_frame(adapter, manager, inputs, None)
        self.assertEqual(stamp, (100, 5))
        self.assertEqual(len(sent), 1)
        data = sent[0]["data"]
        self.assertEqual(sent[0]["type"], "debug_frame")
        self.assertEqual((data["image_width"], data["image_height"]), (640, 360))
        self.assertEqual(data["active_track_id"], 19)
        self.assertEqual(data["phase"], "lidar_recovering")
        self.assertIn("라이다", data["phase_detail"])
        self.assertEqual(data["telemetry"]["lidar_healthy"], False)
        self.assertAlmostEqual(data["telemetry"]["battery_voltage"], 11.8)


if __name__ == "__main__":
    unittest.main()
