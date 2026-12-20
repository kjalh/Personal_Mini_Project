"""Thin Nav2 action client for map-frame x/y goals."""

import asyncio
import math
import logging
from typing import Any

from rclpy.task import Future as RosFuture
from rclpy.action.client import ClientGoalHandle
from .robot_inputs import RobotInputs
from .robot_types import NavigationResult


from action_msgs.msg import GoalStatus
from geometry_msgs.msg import PoseStamped
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient


logger = logging.getLogger(__name__)


async def await_ros_future(ros_future: RosFuture) -> Any:
    """Allow an rclpy future to be awaited from the asyncio command loop."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(value: Any, error: Exception | None = None) -> None:
        """Ignore a late ROS callback after asyncio cancellation."""
        if not future.done():
            if error is None:
                future.set_result(value)
            else:
                future.set_exception(error)

    def complete(done: RosFuture) -> None:
        """Forward the ROS result to the asyncio loop thread."""
        try:
            result = done.result()
        except Exception as error:  # noqa: BLE001 - ROS future may raise action-specific errors.
            loop.call_soon_threadsafe(settle, None, error)
        else:
            loop.call_soon_threadsafe(settle, result)

    ros_future.add_done_callback(complete)
    return await future


class Navigator:
    """Own at most one Nav2 goal, including the acceptance interval."""

    def __init__(self, node: RobotInputs) -> None:
        self.node = node
        self.client = ActionClient(node, NavigateToPose, "navigate_to_pose")
        self.goal_handle: ClientGoalHandle | None = None
        self.cancel_requested = False
        self._cancel_sent = False
        self._busy = False
        self._faulted = False
        self._cancel_lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self.distance_remaining: float | None = None
        self.estimated_time_remaining: float | None = None

    def ready(self) -> bool:
        return not self._faulted and self.client.server_is_ready()

    @property
    def moving(self) -> bool:
        return self._busy

    def on_feedback(self, message: Any) -> None:
        feedback = message.feedback
        self.distance_remaining = float(feedback.distance_remaining)
        duration = feedback.estimated_time_remaining
        self.estimated_time_remaining = duration.sec + duration.nanosec / 1e9

    async def go_to(self, x: float, y: float) -> NavigationResult:
        if self._busy or not self.ready() or not self.node.motion_ready():
            return NavigationResult.FAILED
        pose = self.node.position
        if pose is None or not all(math.isfinite(v) for v in (x, y)):
            return NavigationResult.FAILED

        self._busy = True
        self._idle.clear()
        self.cancel_requested = False
        self._cancel_sent = False
        self.distance_remaining = None
        self.estimated_time_remaining = None
        try:
            yaw = math.atan2(y - pose["y"], x - pose["x"])
            goal = NavigateToPose.Goal()
            goal.pose = PoseStamped()
            goal.pose.header.frame_id = "map"
            goal.pose.header.stamp = self.node.get_clock().now().to_msg()
            goal.pose.pose.position.x = float(x)
            goal.pose.pose.position.y = float(y)
            goal.pose.pose.orientation.z = math.sin(yaw / 2)
            goal.pose.pose.orientation.w = math.cos(yaw / 2)

            logger.info("navigation_started goal=(%.3f, %.3f)", x, y)
            handle = await await_ros_future(
                self.client.send_goal_async(goal, feedback_callback=self.on_feedback)
            )
            if not handle.accepted:
                logger.warning("navigation_goal_rejected goal=(%.3f, %.3f)", x, y)
                return NavigationResult.FAILED
            self.goal_handle = handle
            if self.cancel_requested:
                await self.cancel()
            response = await await_ros_future(handle.get_result_async())
            if response.status == GoalStatus.STATUS_SUCCEEDED:
                result = NavigationResult.SUCCEEDED
            elif response.status == GoalStatus.STATUS_CANCELED:
                result = NavigationResult.CANCELED
            else:
                result = NavigationResult.FAILED
            logger.info("navigation_finished result=%s ros_status=%s", result.value, response.status)
            return result
        except BaseException:
            # An unknown goal outcome must not permit a second motion goal.
            self._faulted = True
            logger.exception("navigation_outcome_unknown; verify physical stop")
            raise
        finally:
            self.goal_handle = None
            self._busy = False
            self._idle.set()

    async def cancel(self) -> None:
        """Request cancellation; go_to still owns the final action result."""
        if not self._busy:
            return
        self.cancel_requested = True
        async with self._cancel_lock:
            handle = self.goal_handle
            if handle is not None and not self._cancel_sent:
                logger.info("navigation_cancel_requested")
                response = await asyncio.wait_for(
                    await_ros_future(handle.cancel_goal_async()), timeout=5.0
                )
                self._cancel_sent = True
                if not response.goals_canceling:
                    logger.warning("navigation_cancel_not_accepted; waiting for final result")

    async def wait_idle(self) -> None:
        """Wait for the local goal owner; this alone is not physical-stop proof."""
        await self._idle.wait()
