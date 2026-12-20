import asyncio
import math
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from geometry_msgs.msg import TransformStamped
from kinematics_msgs.srv import SetJointValue, SetRobotPose
from ros_robot_controller_msgs.msg import BusServoState
from ros_robot_controller_msgs.srv import GetBusServoState

from jubjub_robot.pick_executor import PickExecutor


class FakeClient:
    def __init__(self):
        self.available = True
        self.response = None
        self.request = None

    def service_is_ready(self):
        return self.available

    def call_async(self, request):
        self.request = request
        future = asyncio.get_running_loop().create_future()
        future.set_result(self.response)
        return future


class FakeNode:
    def __init__(self, client):
        self.client = client
        self.ik_client = FakeClient()
        self.tf_buffer = self

    def create_client(self, service_type, name):
        if service_type is GetBusServoState:
            assert name == "/ros_robot_controller/bus_servo/get_state"
            return self.client
        assert service_type is SetRobotPose
        assert name == "/kinematics/set_pose_target"
        return self.ik_client

    def is_track_fresh(self, stamp):
        return True

    def lookup_transform(self, target_frame, source_frame, stamp):
        assert (target_frame, source_frame) == ("base_footprint", "map")
        transform = TransformStamped()
        transform.transform.rotation.w = 1.0
        return transform


class PickReadinessTest(unittest.IsolatedAsyncioTestCase):
    async def test_arm_feedback_rereads_once_without_repeating_the_command(self):
        executor = PickExecutor(FakeNode(FakeClient()))
        executor.read_servo_positions = AsyncMock(side_effect=[None, {1: 501}, {1: 521}, {1: 525}])
        with patch("jubjub_robot.pick_executor.asyncio.sleep", new_callable=AsyncMock):
            self.assertEqual(await executor._confirm_arm((1,), (500,), "lift"), {1: 501})
            with self.assertRaisesRegex(RuntimeError, "arm_position_unconfirmed"):
                await executor._confirm_arm((1,), (500,), "carry")
        self.assertEqual(executor.read_servo_positions.await_count, 4)

    async def test_gripper_commands_only_id_10_and_returns_feedback(self):
        node = FakeNode(FakeClient())
        executor = PickExecutor(node)
        pub = Mock()
        pub.get_subscription_count.return_value = 1
        node.create_publisher = Mock(return_value=pub)
        node.destroy_publisher = Mock()
        executor.read_servo_positions = AsyncMock(side_effect=[{10: 0}, {10: 490}])
        with patch("jubjub_robot.pick_executor.asyncio.sleep", new_callable=AsyncMock):
            self.assertEqual(await executor.move_gripper(1000), 490)
        cmd = pub.publish.call_args.args[0]
        self.assertEqual([(p.id, p.position) for p in cmd.position], [(10, 1000.0)])
        self.assertEqual(cmd.position_unit, "pulse")
        node.destroy_publisher.assert_called_once_with(pub)

        pub.publish.reset_mock()
        executor.read_servo_positions = AsyncMock(return_value=None)
        with self.assertRaisesRegex(RuntimeError, "before move"):
            await executor.move_gripper(700)
        pub.publish.assert_not_called()

    async def test_all_servos_must_reply_recently(self):
        client = FakeClient()
        executor = PickExecutor(FakeNode(client))
        self.assertFalse(executor.ready())

        response = GetBusServoState.Response()
        response.success = True
        response.state = [BusServoState(present_id=[servo_id], position=[500])
                          for servo_id in executor.SERVO_IDS]
        client.response = response
        self.assertTrue(await executor.verify_servos())
        self.assertEqual([cmd.id for cmd in client.request.cmd], [1, 2, 3, 4, 5, 10])
        self.assertTrue(all(cmd.get_id == 0 and cmd.get_position == 1
                            for cmd in client.request.cmd))
        self.assertEqual(executor.last_servo_positions[10], 500)
        self.assertTrue(executor.ready())

        client.available = False
        self.assertFalse(executor.ready())
        client.available = True

        executor._last_servo_feedback_at = time.monotonic() - 11
        self.assertFalse(executor.ready())

        response.state[-1].position = []
        self.assertFalse(await executor.verify_servos())
        self.assertFalse(executor.ready())
        self.assertEqual(executor.last_servo_positions, {})

    async def test_servo_readiness_changes_only_after_reply(self):
        executor = PickExecutor(FakeNode(FakeClient()))
        executor._last_servo_feedback_at = time.monotonic()
        executor.last_servo_positions = {servo_id: 500 for servo_id in executor.SERVO_IDS}
        waiting = asyncio.Event()

        async def delayed_read(_ids):
            await waiting.wait()
            return None

        executor.read_servo_positions = delayed_read
        check = asyncio.create_task(executor.verify_servos())
        await asyncio.sleep(0)
        self.assertTrue(executor.ready())
        self.assertEqual(executor.last_servo_positions[10], 500)
        waiting.set()
        self.assertFalse(await check)
        self.assertFalse(executor.ready())
        self.assertEqual(executor.last_servo_positions, {})

    async def test_pick_plans_without_moving_or_claiming_collection(self):
        client = FakeClient()
        node = FakeNode(client)
        executor = PickExecutor(node)
        client.response = GetBusServoState.Response(
            success=True,
            state=[BusServoState(position=[500]) for _ in executor.SERVO_IDS],
        )
        node.ik_client.response = SetRobotPose.Response(
            success=True, pulse=[500] * 5
        )
        result = await executor.check_pick_pose({
            "track_id": 7, "observed": True, "last_seen": {"sec": 1, "nanosec": 0},
            "x": 0.15, "y": 0.02, "z": 0.12,
        })
        self.assertEqual(result, (True, None))
        self.assertEqual(list(node.ik_client.request.position), [0.15, 0.02, 0.12])

    async def test_floor_pick_sequence_and_failure_paths(self):
        for case in ("held", "empty", "not_closed", "large_change", "out_of_range", "no_ik", "stalled", "oriented", "oriented_flipped"):
            with self.subTest(case=case):
                node = FakeNode(FakeClient())
                executor = PickExecutor(node)
                node.manager = Mock(stop_requested=False)
                node.position = {"x": 0, "y": 0, "yaw": 0}
                node.motion_ready = lambda: True
                node.destroy_client = Mock()
                node.destroy_publisher = Mock()
                pub = Mock()
                pub.get_subscription_count.return_value = 1
                node.create_publisher = Mock(return_value=pub)
                fk = FakeClient()
                fk.response = SetJointValue.Response(success=True, solution=True)
                fk.response.pose.position.z = 0.2
                node.create_client = Mock(return_value=fk)
                tip = TransformStamped()
                tip.transform.translation.z = 0.2
                original_lookup = node.lookup_transform
                node.lookup_transform = lambda a,b,t: tip if b == "end_effector_link" else original_lookup(a,b,t)
                poses = {}
                def solve(req):
                    pulse = 1000 if case == "out_of_range" else 501 + len(poses)
                    poses[pulse] = list(req.position)
                    future = asyncio.get_running_loop().create_future()
                    future.set_result(SetRobotPose.Response(success=True, pulse=[] if case == "no_ik" else [pulse]*5))
                    return future
                node.ik_client.call_async = solve
                actual = dict.fromkeys(executor.SERVO_IDS, 500)
                if case == "large_change":
                    actual[2] = 990
                def publish(msg):
                    pulse = int(msg.position[0].position)
                    x,y,z = (0.0, 0.0, 0.2) if pulse == 500 else poses[pulse]
                    tip.transform.translation.x, tip.transform.translation.y, tip.transform.translation.z = x,y,z
                    for goal in msg.position:
                        actual[goal.id] = 100 if case == "stalled" else int(goal.position)
                pub.publish.side_effect = publish
                executor.read_servo_positions = AsyncMock(side_effect=lambda ids: {i:actual[i] for i in ids})
                def grip(pulse):
                    actual[10] = 130 if pulse == 130 or case == "not_closed" else 665
                    return 130 if pulse == 130 or case == "not_closed" else (664 if case == "empty" else 500)
                executor.move_gripper = AsyncMock(side_effect=grip)
                track = {"track_id":7, "observed":True, "last_seen":{}, "x":0.2, "y":0.01, "z":0.04}
                with patch("jubjub_robot.pick_executor.asyncio.sleep", new_callable=AsyncMock):
                    axis = math.pi if case == "oriented_flipped" else (0.0 if case == "oriented" else None)
                    result = await executor.pick(track, grasp_axis_map=axis)
                reason = {"held":None, "empty":None, "large_change":None,
                          "not_closed":"gripper_not_closed", "out_of_range":"joint_limit",
                          "no_ik":"target_unreachable", "stalled":"arm_position_unconfirmed",
                          "oriented":None, "oriented_flipped":None}[case]
                self.assertEqual(result, (case in ("held", "empty", "large_change", "oriented", "oriented_flipped"), reason))
                self.assertEqual(pub.publish.call_count, {"no_ik":0,"out_of_range":0,"stalled":1}.get(case,4))
                if case in ("no_ik", "out_of_range"):
                    executor.move_gripper.assert_not_called()
                if case in ("held", "empty", "not_closed", "large_change"):
                    self.assertEqual([call.args[0] for call in executor.move_gripper.await_args_list], [130, 665])
                    self.assertEqual([call.args[0].duration for call in pub.publish.call_args_list],
                                     [1.35, 0.9, 2.25, 2.7])
                if case in ("oriented", "oriented_flipped"):
                    expected = round(500 + math.degrees(math.remainder(
                        math.atan2(.01, .2) + math.pi / 2, math.pi)) * 1000 / 240)
                    for call in pub.publish.call_args_list[:2]:
                        self.assertEqual(call.args[0].position[4].id, 5)
                        self.assertEqual(call.args[0].position[4].position, float(expected))

    async def test_missing_servo_position_blocks_pick_before_ik(self):
        client = FakeClient()
        node = FakeNode(client)
        executor = PickExecutor(node)
        client.response = GetBusServoState.Response(
            success=True,
            state=[BusServoState(position=[500]) for _ in executor.SERVO_IDS[:-1]]
            + [BusServoState(position=[])],
        )
        result = await executor.pick({
            "track_id": 7, "observed": True, "last_seen": {"sec": 1, "nanosec": 0},
            "x": 0.15, "y": 0.02, "z": 0.12,
        })
        self.assertEqual(result, (False, "servo_feedback_unavailable"))
        self.assertIsNone(node.ik_client.request)

    async def test_deposit_uses_front_third_on_selected_side(self):
        self.assertEqual(await PickExecutor(FakeNode(FakeClient())).deposit("metal"),
                         (False, "unknown_material"))
        for material, expected_y in (("plastic", .1121295), ("can", .1121295),
                                     ("general", -.1121295), ("glass", -.1121295)):
            with self.subTest(material=material):
                node = FakeNode(FakeClient())
                executor = PickExecutor(node)
                node.manager = Mock(stop_requested=False)
                node.position = {"x": 0, "y": 0, "yaw": 0}
                health = {"fault": False, "waits": 0}
                node.motion_ready = lambda: not health["fault"]
                node.motion_block_reason = lambda: "lidar_unhealthy" if health["fault"] else None
                node.destroy_client = Mock()
                node.destroy_publisher = Mock()
                pub = Mock()
                pub.get_subscription_count.return_value = 1
                node.create_publisher = Mock(return_value=pub)
                fk = FakeClient()
                fk.response = SetJointValue.Response(success=True, solution=True)
                fk.response.pose.position.x = .104
                fk.response.pose.position.z = .265
                node.create_client = Mock(return_value=fk)
                tip = TransformStamped()
                tip.transform.translation.x = .104
                tip.transform.translation.z = .265
                node.lookup_transform = lambda *_: tip
                executor.verify_servos = AsyncMock(return_value=True)
                executor.last_servo_positions = {i: 500 for i in executor.SERVO_IDS}
                executor.read_servo_positions = AsyncMock(return_value={i: 500 for i in executor.SERVO_IDS})
                async def open_gripper(_pulse):
                    if material == "general":
                        health["fault"] = True
                    return 130

                executor.move_gripper = AsyncMock(side_effect=open_gripper)
                requests = []

                def solve(request):
                    requests.append(request)
                    future = asyncio.get_running_loop().create_future()
                    future.set_result(SetRobotPose.Response(success=True, pulse=[500 + len(requests)] * 5))
                    return future

                executor.ik_client.call_async = solve
                async def sleep(duration):
                    if duration == .2 and health["fault"]:
                        health["waits"] += 1
                        if health["waits"] == 3:
                            health["fault"] = False

                with patch("jubjub_robot.pick_executor.asyncio.sleep", new=sleep):
                    self.assertEqual(await executor.deposit(material), (True, None))
                self.assertEqual(len(requests), 4)
                self.assertAlmostEqual(requests[1].position[0], .0325043333)
                self.assertAlmostEqual(requests[1].position[1], expected_y)
                self.assertAlmostEqual(requests[1].position[2], .265)
                self.assertAlmostEqual(requests[2].position[0], .0325043333)
                self.assertAlmostEqual(requests[2].position[1], expected_y)
                self.assertAlmostEqual(requests[2].position[2], .305)
                self.assertAlmostEqual(requests[3].position[0], .104)
                self.assertAlmostEqual(requests[3].position[1], expected_y)
                self.assertAlmostEqual(requests[3].position[2], .305)
                self.assertEqual([args.args[0].position[0].position for args in pub.publish.call_args_list],
                                 [504, 503, 502, 503, 504, 500])
                self.assertIn(((10,),), [args.args for args in executor.read_servo_positions.await_args_list])
                executor.move_gripper.assert_awaited_once_with(130)
                if material == "general":
                    self.assertEqual(health["waits"], 3)
                if material == "plastic":
                    with patch("jubjub_robot.pick_executor.asyncio.sleep", new=sleep):
                        for pulse, failure in [(657, "deposit_grip_lost"), (None, "deposit_grip_unconfirmed")]:
                            requests.clear()
                            pub.reset_mock()
                            executor.read_servo_positions.return_value = {
                                **{i: 500 for i in executor.SERVO_IDS[:-1]}, 10: pulse}
                            self.assertEqual(await executor.deposit(material), (False, failure))
                            self.assertEqual(pub.publish.call_count, 6)
                        # A credible last pulse cannot erase lost carry evidence.
                        # A single lost service reply may be re-read without repeating a move.
                        for samples, expected in (
                            ([660, 660, 530], (False, "deposit_grip_unconfirmed")),
                            ([None, None, 530], (False, "deposit_grip_unconfirmed")),
                            ([540, None, 545], (True, None)),
                            ([540, 660, 660], (False, "deposit_grip_lost")),
                        ):
                            requests.clear()
                            pub.reset_mock()
                            executor.move_gripper.reset_mock()
                            readings = iter(samples)
                            async def read(ids):
                                if ids == (10,):
                                    pulse = next(readings)
                                    return None if pulse is None else {10: pulse}
                                return {i: 500 for i in ids}
                            executor.read_servo_positions.side_effect = read
                            with self.subTest(samples=samples):
                                self.assertEqual(await executor.deposit(material), expected)
                                self.assertEqual(pub.publish.call_count, 6)
                                executor.move_gripper.assert_awaited_once_with(130)
                        executor.read_servo_positions.side_effect = None


if __name__ == "__main__":
    unittest.main()
