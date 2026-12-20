"""Nav2 navigate_to_pose로 map 좌표 (x, y)에 보낸다. 한 번에 목표 하나만."""
import asyncio
import logging
import math
from typing import Any

from action_msgs.msg import GoalStatus
from geometry_msgs.msg import PoseStamped
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient
from rclpy.action.client import ClientGoalHandle
from rclpy.task import Future as RosFuture

from .robot_inputs import RobotInputs
from .robot_types import NavigationResult

logger = logging.getLogger(__name__)

STATUS_TO_RESULT = {GoalStatus.STATUS_SUCCEEDED: NavigationResult.SUCCEEDED,
                    GoalStatus.STATUS_CANCELED: NavigationResult.CANCELED}


async def await_ros_future(ros_future: RosFuture) -> Any:
    """rclpy future를 asyncio에서 await 할 수 있게 한다."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(value: Any, error: Exception | None = None) -> None:
        if not future.done():   # asyncio 쪽에서 이미 취소됐으면 무시
            if error is None:
                future.set_result(value)
            else:
                future.set_exception(error)

    def complete(done: RosFuture) -> None:
        try:
            result = done.result()
        except Exception as error:  # noqa: BLE001
            loop.call_soon_threadsafe(settle, None, error)
        else:
            loop.call_soon_threadsafe(settle, result)

    ros_future.add_done_callback(complete)
    return await future


class Navigator:

    def __init__(self, node: RobotInputs) -> None:
        self.node = node
        self.client = ActionClient(node, NavigateToPose, "navigate_to_pose")
        self.goal_handle: ClientGoalHandle | None = None
        self.cancel_requested = False
        self._cancel_sent = False
        self._busy = False
        self._faulted = False   # 결과를 모르는 이동이 있었으면 더는 안 움직인다
        self._cancel_lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()

    def ready(self) -> bool:
        return not self._faulted and self.client.server_is_ready()

    @property
    def moving(self) -> bool:
        return self._busy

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
        try:
            yaw = math.atan2(y - pose["y"], x - pose["x"])   # 가는 방향을 바라보게
            goal = NavigateToPose.Goal()
            goal.pose = PoseStamped()
            goal.pose.header.frame_id = "map"
            goal.pose.header.stamp = self.node.get_clock().now().to_msg()
            goal.pose.pose.position.x = float(x)
            goal.pose.pose.position.y = float(y)
            goal.pose.pose.orientation.z = math.sin(yaw / 2)
            goal.pose.pose.orientation.w = math.cos(yaw / 2)

            logger.info("navigation_started goal=(%.3f, %.3f)", x, y)
            handle = await await_ros_future(self.client.send_goal_async(goal))
            if not handle.accepted:
                logger.warning("navigation_goal_rejected goal=(%.3f, %.3f)", x, y)
                return NavigationResult.FAILED
            self.goal_handle = handle
            if self.cancel_requested:   # 수락 기다리는 사이 취소가 왔으면
                await self.cancel()
            response = await await_ros_future(handle.get_result_async())
            result = STATUS_TO_RESULT.get(response.status, NavigationResult.FAILED)
            logger.info("navigation_finished result=%s ros_status=%s", result.value, response.status)
            return result
        except BaseException:
            self._faulted = True
            logger.exception("navigation_outcome_unknown; verify physical stop")
            raise
        finally:
            self.goal_handle = None
            self._busy = False
            self._idle.set()

    async def cancel(self) -> None:
        """취소 요청만 한다. 최종 결과는 go_to가 받는다."""
        if not self._busy:
            return
        self.cancel_requested = True
        async with self._cancel_lock:
            handle = self.goal_handle
            if handle is not None and not self._cancel_sent:
                logger.info("navigation_cancel_requested")
                response = await asyncio.wait_for(await_ros_future(handle.cancel_goal_async()), timeout=5.0)
                self._cancel_sent = True
                if not response.goals_canceling:
                    logger.warning("navigation_cancel_not_accepted; waiting for final result")

    async def wait_idle(self) -> None:
        """이동 task가 끝날 때까지 (실제로 멈췄다는 보장은 아님)."""
        await self._idle.wait()
