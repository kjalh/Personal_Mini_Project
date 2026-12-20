import asyncio
import math
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from action_msgs.msg import GoalStatus
from builtin_interfaces.msg import Time
from nav2_msgs.action import NavigateThroughPoses, NavigateToPose, Spin

from jubjub_robot.navigator import Navigator
from jubjub_robot.robot_types import NavigationResult


class Action:
    def __init__(self):
        self.goals = asyncio.Queue()

    def server_is_ready(self):
        return True

    def send_goal_async(self, goal, feedback_callback=None):
        accepted = asyncio.get_running_loop().create_future()
        self.goals.put_nowait((goal, accepted))
        return accepted


def handle(accepted):
    loop = asyncio.get_running_loop()
    result, canceled = loop.create_future(), loop.create_future()
    cancel_response = SimpleNamespace(goals_canceling=[1])
    def cancel():
        canceled.set_result(cancel_response)
        return canceled
    accepted.set_result(SimpleNamespace(accepted=True, get_result_async=lambda: result, cancel_goal_async=cancel))
    return result, canceled


class PatrolActionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = Mock(map_grid=None, keepout_mask=None, global_costmap=None, position={"x": 0., "y": 0., "yaw": 0.})
        self.node.get_clock().now().to_msg.return_value = Time()
        self.node.motion_ready.return_value = True
        self.node.navigation_snapshot = None
        self.node.wait_stopped = AsyncMock(return_value=True)
        self.node.get_clock().now().nanoseconds = 0
        with patch("jubjub_robot.navigator.ActionClient", side_effect=lambda *_: Action()):
            self.nav = Navigator(self.node)
        self.nav._resolve_patrol_goal = lambda _start, goal: goal

    async def test_cancel_before_spin_acceptance_waits_for_terminal_status(self):
        task = asyncio.create_task(self.nav.go_patrol(-1., 1.))
        spin, accepted = await asyncio.wait_for(self.nav.spin.goals.get(), 1)
        self.assertIsInstance(spin, Spin.Goal)
        self.assertAlmostEqual(spin.target_yaw, 3 * math.pi / 4, places=5)
        await self.nav.cancel()
        result, canceled = handle(accepted)
        await asyncio.wait_for(canceled, 1)
        self.assertFalse(task.done())
        self.assertTrue(self.nav.moving)
        self.assertEqual(await self.nav.go_to(1., 0.), NavigationResult.FAILED)
        result.set_result(SimpleNamespace(status=GoalStatus.STATUS_CANCELED))
        self.assertEqual(await asyncio.wait_for(task, 1), NavigationResult.CANCELED)
        self.assertTrue(self.nav.through.goals.empty())

    async def test_corridor_uses_through_poses_and_pick_uses_direct_yaw(self):
        task = asyncio.create_task(self.nav.go_patrol(3., 0.))
        line, accepted = await asyncio.wait_for(self.nav.through.goals.get(), 1)
        self.assertIsInstance(line, NavigateThroughPoses.Goal)
        self.assertEqual(line.behavior_tree, "")  # integrated Nav2 supplies the patrol default
        self.assertEqual([p.pose.position.x for p in line.poses], [1.5, 3.])
        result, _ = handle(accepted)
        result.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED))
        self.assertEqual(await task, NavigationResult.SUCCEEDED)
        task = asyncio.create_task(self.nav.go_to(.25, 0., yaw=.7))
        goal, accepted = await asyncio.wait_for(self.nav.client.goals.get(), 1)
        self.assertIsInstance(goal, NavigateToPose.Goal)
        self.assertEqual(Path(goal.behavior_tree).name, "pick_to_pose.xml")
        self.assertAlmostEqual(goal.pose.pose.orientation.z, math.sin(.35))
        result, _ = handle(accepted)
        result.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED))
        self.assertEqual(await task, NavigationResult.SUCCEEDED)

    async def test_waypoint_mode_leaves_turn_to_path_controller(self):
        self.node.manager.waypoint_collection = True
        task = asyncio.create_task(self.nav.go_patrol(-1., 1.))
        _, accepted = await asyncio.wait_for(self.nav.through.goals.get(), 1)
        self.assertTrue(self.nav.spin.goals.empty())
        result, _ = handle(accepted)
        result.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED))
        self.assertEqual(await task, NavigationResult.SUCCEEDED)

    async def test_aborted_pre_turn_can_still_drive_a_short_leg(self):
        task = asyncio.create_task(self.nav.go_patrol(-2.9, 0.))
        _, accepted = await asyncio.wait_for(self.nav.spin.goals.get(), 1)
        terminal, _ = handle(accepted)
        terminal.set_result(SimpleNamespace(status=GoalStatus.STATUS_ABORTED))
        line, accepted = await asyncio.wait_for(self.nav.through.goals.get(), 1)
        self.assertEqual([p.pose.position.x for p in line.poses], [-2.9])
        terminal, _ = handle(accepted)
        terminal.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED))
        self.assertEqual(await task, NavigationResult.SUCCEEDED)
