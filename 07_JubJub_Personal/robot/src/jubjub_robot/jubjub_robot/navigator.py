"""Own Nav2 actions for corridor patrols and precise pickup approaches."""

import asyncio
import math
import logging
from pathlib import Path
from typing import Any
from .corridor import STEP, TURN_FIRST, corridor_route, find_corridor
from .patrol_goal import ARRIVAL_TOLERANCE, Grid, approach_allowed, patrol_goal

from rclpy.task import Future as RosFuture
from rclpy.action.client import ClientGoalHandle
from .robot_inputs import RobotInputs, _cached_grid
from .robot_types import NavigationResult, Pose


from action_msgs.msg import GoalStatus
from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import PoseStamped
from nav2_msgs.action import NavigateThroughPoses, NavigateToPose, Spin, DriveOnHeading, BackUp
from rclpy.action import ActionClient


logger = logging.getLogger(__name__)


class _PatrolReplan(Exception):
    """A completed turn changed the map origin used for corridor routing."""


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
    CANCEL_ACK_SECONDS = 5.0
    # Patrol 326: Nav2 replied after 12.1 s following a lidar restart.
    # Bound silence without resending a goal that may already be running.
    ACCEPT_TIMEOUT_SECONDS = 30.0
    EXIT_RESULT_WAIT_SECONDS = 10.0

    @property
    def awaiting_acceptance(self) -> bool:
        return self._busy and self.goal_handle is None

    def __init__(self, node: RobotInputs) -> None:
        self.node = node
        self._lane_speed_pub = None
        self._lane_speed_active = False
        try:
            from nav2_msgs.msg import SpeedLimit
            self._lane_speed_pub = node.create_publisher(SpeedLimit, "speed_limit", 1)
        except (ImportError, AttributeError):
            logger.warning("corridor_speed_topic_unavailable")
        self.tree_dir = Path(get_package_share_directory("jubjub_robot")) / "config"
        self.client = ActionClient(node, NavigateToPose, "navigate_to_pose")
        self.through = ActionClient(node, NavigateThroughPoses, "navigate_through_poses")
        self.spin = ActionClient(node, Spin, "spin")
        self.forward = ActionClient(node, DriveOnHeading, "drive_on_heading")
        self.backup = ActionClient(node, BackUp, "backup")
        self.corridors = None
        self._corridor_grid = None
        self.goal_handle: ClientGoalHandle | None = None
        self.cancel_requested = False
        self._cancel_sent = False
        self._busy = False
        self._faulted = False
        self._failed_legs: list[tuple[int, float, tuple[float, float], tuple[float, float]]] = []
        self._cancel_lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self.distance_remaining: float | None = None
        self.estimated_time_remaining: float | None = None

    def ready(self) -> bool:
        return not self._faulted and self.client.server_is_ready() and self.through.server_is_ready()

    @property
    def moving(self) -> bool:
        return self._busy

    def on_feedback(self, message: Any) -> None:
        feedback = message.feedback
        self.distance_remaining = float(feedback.distance_remaining)
        duration = feedback.estimated_time_remaining
        self.estimated_time_remaining = duration.sec + duration.nanosec / 1e9

    def _locate_corridors(self, pose: Pose) -> None:
        self._corridor_grid = self.node.map_grid
        self.corridors = find_corridor(self._corridor_grid, pose["x"], pose["y"])

    def plan(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        pose = self.node.position
        if pose is None:
            self.corridors = self._corridor_grid = None
            return []
        origin = (pose["x"], pose["y"])
        self._locate_corridors(pose)
        route = [origin]
        for waypoint in points:
            destination = self._resolve_patrol_goal(route[-1], waypoint)
            if destination is None:
                break
            if destination != waypoint:
                route.append(destination)
            else:
                route.extend(corridor_route(self.corridors, route[-1], waypoint))
        return route

    def _resolve_patrol_goal(self, start, goal):
        cost = self.node.global_costmap
        if cost is not None and not self.node.is_fresh(cost.header.stamp):
            cost = None
        try:
            return patrol_goal(self.node.keepout_mask, cost, start, goal)
        except ValueError as error:
            logger.warning("patrol_grid_invalid: %s", error)
            return None

    def home_distance(self, start: tuple[float, float], home: tuple[float, float]) -> float:
        route = [start, *corridor_route(self.corridors, start, home)]
        return sum(math.dist(a, b) for a, b in zip(route, route[1:]))

    def _pose(self, x: float, y: float, yaw: float) -> PoseStamped:
        pose = PoseStamped()
        pose.header.frame_id = "map"
        pose.header.stamp = self.node.get_clock().now().to_msg()
        pose.pose.position.x, pose.pose.position.y = float(x), float(y)
        pose.pose.orientation.z = math.sin(yaw / 2)
        pose.pose.orientation.w = math.cos(yaw / 2)
        return pose

    async def go_patrol(self, x: float, y: float) -> NavigationResult:
        return await self._drive(x, y, None, patrol=True)

    async def go_to(self, x: float, y: float, yaw: float | None = None) -> NavigationResult:
        return await self._drive(x, y, yaw, patrol=False)

    def approach_allowed(self, x: float, y: float) -> bool:
        cost = self.node.global_costmap
        if cost is not None and not self.node.is_fresh(cost.header.stamp):
            cost = None
        try:
            return approach_allowed(self.node.keepout_mask, cost, (x, y))
        except ValueError as error:
            logger.warning("approach_grid_invalid: %s", error)
            return False

    def preferred_pick_start(self, goal):
        from .navigation_geometry import footprint_clear
        mask = self.node.keepout_mask
        return mask is None or footprint_clear(_cached_grid(self.node, "keepout_mask", mask, Grid), (goal["x"], goal["y"]), 0, 0)

    def approach_options(self, start, target, standoff):
        from .navigation_geometry import approach_positions, footprint_clear, physical_clear
        read = getattr(self.node, "navigation_grids", None)
        grids = read() if callable(read) else None
        pose, odom = self.node.position, getattr(self.node, "odom_position", None)
        if grids is None or pose is None or odom is None:
            return []
        mask, cost, static, local = grids
        return [p for p in approach_positions(start, target, standoff)
                if footprint_clear(mask, p, 0, 0) and 0 <= cost.sample(*p) < 99
                and physical_clear(static, local, [p], pose, odom)]

    async def _fresh_navigation(self, after_ns=0):
        """Wait briefly for post-turn TF and a costmap built after that turn."""
        snapshot = getattr(self.node, "navigation_snapshot", None)
        if not callable(snapshot):
            # Lightweight adapters have no ROS timestamps; still refresh their current pose.
            return self.node.position if self.node.motion_ready() else None
        deadline = asyncio.get_running_loop().time() + 3.
        previous = None
        stable_since = None
        while asyncio.get_running_loop().time() < deadline:
            manager = getattr(self.node, "manager", None)
            if self.cancel_requested or getattr(manager, "navigation_inhibited", False) is True:
                return None
            pose = snapshot(after_ns)
            now = asyncio.get_running_loop().time()
            if pose is not None:
                if (previous is None or math.dist((pose["x"],pose["y"]), (previous["x"],previous["y"])) > .025
                        or abs(math.remainder(pose["yaw"]-previous["yaw"], 2*math.pi)) > math.radians(2)):
                    stable_since = now
                    previous = pose
                elif stable_since is not None and now-stable_since >= .20:
                    return pose
            else:
                previous = stable_since = None
            await asyncio.sleep(.05)
        logger.warning("navigation_snapshot_unavailable after_ns=%s", after_ns)
        return None

    async def _clear_keepout_start(self):
        """Recover only a map-mask overlap, once per owned navigation request."""
        from .navigation_geometry import escape_plan, escape_progress, in_odom, physical_clear, footprint_clear
        mask = getattr(self.node, "keepout_mask", None)
        pose = self.node.position
        if pose is None:
            return False
        if mask is None:
            return True  # The normal patrol destination validator handles missing masks.
        try:
            mask_grid = _cached_grid(self.node, "keepout_mask", mask, Grid)
            value = mask_grid.sample(pose["x"], pose["y"])
        except (ValueError, TypeError, OverflowError):
            return False
        if value == 0 and footprint_clear(mask_grid,(pose["x"],pose["y"]),0,0):
            return True
        if value < 0 or getattr(self, "_escape_attempted", False):
            return False
        self._escape_attempted = True
        read = getattr(self.node, "navigation_grids", None)
        if not callable(read) or not await self.node.wait_stopped():
            return False
        # A settled TF and a new costmap after stopping can resolve a marginal overlap.
        clock = getattr(self.node, "get_clock", None)
        if callable(clock) and await self._fresh_navigation(clock().now().nanoseconds) is None:
            return False
        grids = read()
        pose, odom = self.node.position, getattr(self.node, "odom_position", None)
        if grids is None or pose is None or odom is None:
            return False
        pose, odom = pose.copy(), odom.copy()
        def center_ready():
            pt = pose["x"], pose["y"]
            return (grids[0].sample(*pt) == 0 and 0 <= grids[1].sample(*pt) < 99
                    and physical_clear(grids[2], grids[3], [pt], pose, odom))

        def inhibited():
            return (getattr(self, "cancel_requested", False) or
                    getattr(getattr(self.node, "manager", None), "navigation_inhibited", False))

        if inhibited():
            return False
        if center_ready():
            logger.info("keepout_center_clear pose=%s; planning via Nav2", pose)
            self._escape_attempted = False  # No recovery motion issued.
            return True
        plan = escape_plan(*grids, pose, odom)
        if plan is None:
            from .navigation_geometry import escape_turn
            turn = escape_turn(*grids, pose, odom)
            if (turn is None or not callable(clock) or inhibited()
                    or not self.spin.server_is_ready() or not self.node.motion_ready()):
                logger.warning("keepout_exit_unavailable pose=%s", pose)
                return False
            spin = Spin.Goal(target_yaw=turn)
            spin.time_allowance.sec = 10
            logger.info("keepout_exit_turn radians=%.3f", turn)
            result = await self._send(self.spin, spin)
            if result != NavigationResult.SUCCEEDED or inhibited() or not await self.node.wait_stopped():
                return False
            fresh = await self._fresh_navigation(clock().now().nanoseconds)
            grids = read()
            after = getattr(self.node, "odom_position", None)
            if fresh is None or grids is None or after is None or inhibited():
                return False
            if (math.dist((odom["x"], odom["y"]), (after["x"], after["y"])) > .04
                    or abs(math.remainder(after["yaw"]-odom["yaw"]-turn, 2*math.pi)) > math.radians(8)):
                return False
            pose, odom = fresh.copy(), after.copy()
            if center_ready():
                return True
            plan = escape_plan(*grids, pose, odom)
            if plan is None:
                return False
        signed, end = plan
        client = self.forward if signed > 0 else self.backup
        if self.cancel_requested or not client.server_is_ready():
            return False
        # Native Nav2 behavior collision checks stay enabled. No extra cmd_vel publisher.
        action = DriveOnHeading.Goal() if signed > 0 else BackUp.Goal()
        from geometry_msgs.msg import Point
        action.target = Point(x=float(signed), y=0., z=0.)
        action.speed = .04
        action.time_allowance.sec = 10
        points = [(pose["x"]+(end[0]-pose["x"])*k/30,
                   pose["y"]+(end[1]-pose["y"])*k/30) for k in range(31)]
        started = asyncio.get_running_loop().time()
        interrupted = False
        peak_progress = 0.
        task = asyncio.create_task(self._send(client, action))
        logger.info("keepout_exit_started distance=%.3f owner_retained=True", signed)
        try:
            while not task.done():
                current = read()
                p, o = self.node.position, getattr(self.node, "odom_position", None)
                manager = getattr(self.node, "manager", None)
                safe = (current is not None and p is not None and o is not None
                        and not self.cancel_requested and not getattr(manager, "navigation_inhibited", False)
                        and asyncio.get_running_loop().time()-started <= 10.)
                if safe:
                    predicted = in_odom((p["x"], p["y"]), pose, odom)
                    correction = math.dist(predicted, (o["x"], o["y"]))
                    yaw_change = math.remainder((p["yaw"]-o["yaw"])-(pose["yaw"]-odom["yaw"]), 2*math.pi)
                    travel = math.dist((o["x"],o["y"]), (odom["x"],odom["y"]))
                    on_path,progress = escape_progress(odom,o,signed)
                    safe = (correction <= .05 and abs(yaw_change) <= math.radians(5)
                            and travel <= abs(signed)+.04
                            and on_path and progress >= peak_progress-.01
                            and current[0].sample(p["x"],p["y"]) >= 0
                            and physical_clear(current[2],current[3],points+[(p["x"],p["y"])],p,o)
                            and footprint_clear(current[0],end,0,0) and 0 <= current[1].sample(*end) < 99)
                    peak_progress = max(peak_progress,progress)
                if not safe:
                    interrupted = True
                    logger.warning("keepout_exit_interrupted; awaiting same owner terminal result")
                    await self._request_cancel()
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=self.EXIT_RESULT_WAIT_SECONDS)
                    except asyncio.TimeoutError as error:
                        self._faulted = True
                        raise RuntimeError("keepout_exit_terminal_timeout") from error
                    break
                await asyncio.wait({task},timeout=.05)
            result = task.result()
        finally:
            if not task.done():
                self._faulted = True
                self._cancel_unowned_goal(self.goal_handle)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if interrupted:
            # #631: discard the interrupted leg. Release the internal cancel
            # only after its terminal result, stop and fresh inputs. The outer
            # owner can then replan within its existing attempt limit.
            if (not getattr(self, "_external_cancel", False) and not self._faulted
                    and await self.node.wait_stopped()):
                for _ in range(5):
                    if (getattr(self, "_external_cancel", False)
                            or getattr(manager, "navigation_inhibited", False)
                            or getattr(manager, "stop_requested", False)):
                        break
                    if read() is not None and self.node.motion_ready():
                        self.cancel_requested = False
                        logger.info("keepout_exit_interrupted_stopped replan_required=True")
                        break
                    await asyncio.sleep(.08)
            return False
        if result != NavigationResult.SUCCEEDED or not await self.node.wait_stopped():
            return False
        fresh = await self._fresh_navigation()
        grids = read()
        after = getattr(self.node,"odom_position",None)
        if fresh is None or grids is None or after is None:
            return False
        dx,dy = after["x"]-odom["x"], after["y"]-odom["y"]
        forward = dx*math.cos(odom["yaw"])+dy*math.sin(odom["yaw"])
        lateral = dy*math.cos(odom["yaw"])-dx*math.sin(odom["yaw"])
        confirmed = (abs(forward-signed) <= .05 and abs(lateral) <= .04
                     and abs(math.remainder(after["yaw"]-odom["yaw"],2*math.pi)) <= math.radians(10)
                     and footprint_clear(grids[0], (fresh["x"],fresh["y"]),0,0)
                     and 0 <= grids[1].sample(fresh["x"],fresh["y"]) < 99)
        logger.info("keepout_exit_finished confirmed=%s forward=%.3f lateral=%.3f",confirmed,forward,lateral)
        return confirmed

    def drop_reverse_clear(self, distance):
        from .navigation_geometry import physical_clear, footprint_clear
        grids = self.node.navigation_grids()
        pose, odom = self.node.position, self.node.odom_position
        if grids is None or pose is None or odom is None or not 0 <= distance <= .11:
            return False
        mask, cost, static, local = grids
        direction = math.cos(pose["yaw"]), math.sin(pose["yaw"])
        points = [(pose["x"]-direction[0]*d, pose["y"]-direction[1]*d)
                  for d in ((distance+.035)*i/10 for i in range(11))]
        return (all(footprint_clear(mask, pt, 0, 0) and 0 <= cost.sample(*pt) < 99 for pt in points)
                and physical_clear(static, local, points, pose, odom))

    async def back_up_for_drop(self, distance):
        if not .05 <= distance <= .10 or not self.drop_reverse_clear(distance):
            return NavigationResult.FAILED
        pose = self.node.position
        return await self._drive(pose["x"], pose["y"], pose["yaw"], patrol=False, reverse_m=distance)

    async def _drive(self, x: float, y: float, yaw: float | None, *, patrol: bool, reverse_m=0.) -> NavigationResult:
        client = self.backup if reverse_m else (self.through if patrol else self.client)
        if self._busy or self._faulted or not client.server_is_ready() or not self.node.motion_ready():
            return NavigationResult.FAILED
        pose = self.node.position
        if pose is None or not all(math.isfinite(v) for v in (x, y)) or (yaw is not None and not math.isfinite(yaw)):
            return NavigationResult.FAILED

        self._busy = True
        self._idle.clear()
        self._external_cancel = False
        self.cancel_requested = False
        self._cancel_sent = False
        self.distance_remaining = None
        self.estimated_time_remaining = None
        self._escape_attempted = False
        try:
            if reverse_m:
                from geometry_msgs.msg import Point
                action = BackUp.Goal()
                action.target = Point(x=-reverse_m, y=0., z=0.)
                action.speed = .04
                action.time_allowance.sec = 5
                return await self._send(client, action)
            logger.info("navigation_started goal=(%.3f, %.3f) mode=%s", x, y, "patrol" if patrol else "pick")
            if not patrol:
                if yaw is None:
                    yaw = math.atan2(y - pose["y"], x - pose["x"])
                return await self._send(self.client, NavigateToPose.Goal(
                    pose=self._pose(x, y, yaw), behavior_tree=str(self.tree_dir / "pick_to_pose.xml")))
            pose = await self._fresh_navigation()
            if pose is None or not await self._clear_keepout_start():
                return NavigationResult.CANCELED if self.cancel_requested else NavigationResult.FAILED
            pose = self.node.position
            if self.node.map_grid is not self._corridor_grid:
                self._locate_corridors(pose)
            requested = (x, y)
            destination = self._resolve_patrol_goal((pose["x"], pose["y"]), requested)
            if destination is None:
                logger.warning("patrol_goal_unavailable requested=%s", requested)
                return NavigationResult.FAILED
            if destination != requested:
                logger.info("patrol_goal_adjusted requested=%s destination=%s", requested, destination)
                # Let the global planner choose the route to the substitute, including corners.
                return await self._patrol_leg(*destination, adjusted=True)
            for attempt in range(3):
                pose = await self._fresh_navigation()
                if pose is None or not await self._clear_keepout_start():
                    return NavigationResult.CANCELED if self.cancel_requested else NavigationResult.FAILED
                pose = self.node.position
                self._locate_corridors(pose)
                destination = self._resolve_patrol_goal((pose["x"],pose["y"]), requested)
                if destination is None:
                    return NavigationResult.FAILED
                route = ([destination] if destination != requested else
                         corridor_route(self.corridors, (pose["x"],pose["y"]), requested))
                try:
                    for wx, wy in route:
                        result = await self._corridor_leg(wx, wy, adjusted=destination != requested)
                        if result != NavigationResult.SUCCEEDED:
                            return result
                    return NavigationResult.SUCCEEDED
                except _PatrolReplan:
                    logger.info("patrol_route_recomputed attempt=%d", attempt+1)
            logger.warning("patrol_localization_unstable")
            return NavigationResult.FAILED
        except BaseException:
            # An unknown goal outcome must not permit a second motion goal.
            self._faulted = True
            logger.exception("navigation_outcome_unknown; verify physical stop")
            raise
        finally:
            self.goal_handle = None
            self._busy = False
            self._idle.set()

    def _lane_speed(self, enable):
        pub = getattr(self, "_lane_speed_pub", None)
        if pub is None or enable == self._lane_speed_active:
            return
        # Yield to any other speed-limit owner. Never publish base velocity.
        if self.node.count_publishers(pub.topic_name) != 1:
            self._lane_speed_active = False
            logger.warning("corridor_speed_external_owner")
            return
        if enable and not pub.get_subscription_count():
            logger.warning("corridor_speed_no_listener")
            return
        from nav2_msgs.msg import SpeedLimit
        msg = SpeedLimit()
        msg.header.stamp = self.node.get_clock().now().to_msg()
        msg.percentage = True
        msg.speed_limit = 40.0 if enable else 0.0
        pub.publish(msg)
        self._lane_speed_active = enable
        logger.info("corridor_speed_requested percent=%s", msg.speed_limit)

    async def _corridor_leg(self, x, y, *, adjusted=False):
        from .navigation_geometry import narrow_lane, physical_clear, footprint_clear
        mask = getattr(self.node, "keepout_mask", None)
        pose = self.node.position
        if adjusted or mask is None or pose is None:
            return await self._patrol_leg(x, y, adjusted=adjusted)
        lane = narrow_lane(_cached_grid(self.node, "keepout_mask", mask, Grid), (pose["x"],pose["y"]), (x,y))
        if lane is None:
            return await self._patrol_leg(x, y)
        center, gate, heading = lane
        logger.info("corridor_pass center=%.3f gate=%s goal=%s", center, gate, (x,y))
        try:
            self._lane_speed(True)
            if gate is not None:
                grids = self.node.navigation_grids()
                odom = self.node.odom_position
                if (grids is None or odom is None or not self.client.server_is_ready()
                        or not self.node.motion_ready() or not footprint_clear(grids[0],gate,0,0)
                        or not 0 <= grids[1].sample(*gate) < 99
                        or not physical_clear(grids[2],grids[3],[gate],pose,odom)):
                    logger.warning("corridor_gate_unavailable; defer to Nav2")
                else:
                    # The existing precision checker has a 5 cm goal tolerance.
                    result = await self._send(self.client, NavigateToPose.Goal(
                        pose=self._pose(*gate,heading), behavior_tree=str(self.tree_dir / "pick_to_pose.xml")))
                    if result != NavigationResult.SUCCEEDED or self.cancel_requested:
                        return NavigationResult.CANCELED if self.cancel_requested else result
                    if not await self.node.wait_stopped():
                        raise RuntimeError("corridor_gate_stop_unconfirmed")
                    fresh = await self._fresh_navigation(self.node.get_clock().now().nanoseconds)
                    if self.cancel_requested:
                        return NavigationResult.CANCELED
                    if (fresh is None or abs(fresh["x"]-center) > .075
                            or abs(fresh["y"]-gate[1]) > .10
                            or abs(math.remainder(fresh["yaw"]-heading,2*math.pi)) > .35):
                        logger.warning("corridor_gate_pose_changed")
                        raise _PatrolReplan()
            return await self._patrol_leg(x, y, single=True)
        finally:
            self._lane_speed(False)

    async def _patrol_leg(self, x: float, y: float, *, adjusted: bool = False, single=False) -> NavigationResult:
        if self.cancel_requested:
            return NavigationResult.CANCELED
        pose = self.node.position
        if pose is None or not self.node.motion_ready() or not self.through.server_is_ready():
            return NavigationResult.FAILED
        dx, dy = x - pose["x"], y - pose["y"]
        yaw = math.atan2(dy, dx) if dx or dy else pose["yaw"]
        turn = (yaw - pose["yaw"] + math.pi) % (2 * math.pi) - math.pi
        # In the optional short-route mode, leave turning to the path controller.
        # This avoids a separate Spin acceptance window before each leg (#308).
        manager = getattr(self.node, "manager", None)
        waypoint_mode = getattr(manager, "waypoint_collection", False) is True
        patrol_id = getattr(manager, "patrol_id", None)
        start = (pose["x"], pose["y"])
        # A patrol and its return may alternate several blocked corridors (#307).
        # Re-evaluate after movement, expiry, task change or clearance of the mask.
        now = asyncio.get_running_loop().time()
        mask = getattr(self.node, "keepout_mask", None)
        if waypoint_mode and patrol_id is not None and mask is not None and _cached_grid(self.node, "keepout_mask", mask, Grid).sample(*start) > 0:
            self._failed_legs = [
                leg for leg in getattr(self, "_failed_legs", ())
                if leg[0] == patrol_id and now - leg[1] <= 30. and math.dist(leg[2], start) < .05
            ]
            if any(math.dist(leg[3], (x, y)) < .05 for leg in self._failed_legs):
                logger.warning("patrol_leg_blocked_repeat patrol_id=%s start=%s goal=%s", patrol_id, start, (x, y))
                return NavigationResult.FAILED
        else:
            self._failed_legs = []
        if not adjusted and not waypoint_mode and abs(math.degrees(turn)) > TURN_FIRST and self.spin.server_is_ready():
            spin = Spin.Goal(target_yaw=turn)
            spin.time_allowance.sec = 10
            result = await self._send(self.spin, spin)
            if self.cancel_requested or result == NavigationResult.CANCELED:
                return NavigationResult.CANCELED
            if result == NavigationResult.FAILED:
                logger.warning("patrol_pre_turn_failed; Nav2 will attempt the leg")
            stopped = getattr(self.node, "wait_stopped", None)
            if callable(stopped) and not await stopped():
                logger.warning("patrol_post_turn_stop_unconfirmed")
                return NavigationResult.FAILED
            clock = getattr(self.node, "get_clock", None)
            after_ns = clock().now().nanoseconds if callable(clock) else 0
            fresh = await self._fresh_navigation(after_ns)
            if fresh is None:
                return NavigationResult.CANCELED if self.cancel_requested else NavigationResult.FAILED
            if math.dist((fresh["x"], fresh["y"]), start) > .05:
                logger.info("patrol_post_turn_relocalized before=%s after=%s", start, (fresh["x"], fresh["y"]))
                raise _PatrolReplan()
        if not self.node.motion_ready():
            return NavigationResult.FAILED
        # AMCL can correct the map pose during Spin without wheel translation (#627).
        # Never interpolate poses from the pre-turn origin.
        pose = self.node.position
        if pose is None or self.cancel_requested:
            return NavigationResult.CANCELED if self.cancel_requested else NavigationResult.FAILED
        dx, dy = x-pose["x"], y-pose["y"]
        yaw = math.atan2(dy, dx) if dx or dy else pose["yaw"]
        count = 1 if adjusted or single else max(1, int(math.hypot(dx, dy) / STEP))
        poses = [self._pose(pose["x"] + dx * i / count, pose["y"] + dy * i / count, yaw)
                 for i in range(1, count + 1)]
        logger.info("patrol_leg goal=(%.3f, %.3f) poses=%d", x, y, count)
        result = await self._send(self.through, NavigateThroughPoses.Goal(poses=poses))
        end = self.node.position
        if adjusted and result == NavigationResult.SUCCEEDED:
            if end is None or math.dist((end["x"], end["y"]), (x, y)) > ARRIVAL_TOLERANCE:
                logger.warning("adjusted_goal_arrival_unconfirmed destination=%s", (x, y))
                result = NavigationResult.FAILED
        if waypoint_mode and patrol_id is not None and result == NavigationResult.FAILED and end is not None:
            self._failed_legs.append((patrol_id, asyncio.get_running_loop().time(),
                                      (end["x"], end["y"]), (x, y)))
            self._failed_legs = self._failed_legs[-16:]
        elif result == NavigationResult.SUCCEEDED:
            self._failed_legs.clear()
        return result

    def _cancel_unowned_goal(self, handle) -> None:
        """Best-effort cancellation. Never treat an acknowledgement as a stop."""
        if handle is None or not handle.accepted or self._cancel_sent:
            return
        self._cancel_sent = True
        try:
            handle.cancel_goal_async()
            logger.error("navigation_late_cancel_sent; verify physical stop")
        except Exception:
            logger.exception("navigation_late_cancel_failed; verify physical stop")

    def _late_acceptance(self, pending: asyncio.Task) -> None:
        if pending.cancelled():
            return
        try:
            self._cancel_unowned_goal(pending.result())
        except Exception:
            logger.exception("navigation_late_accept_error; verify physical stop")

    async def _send(self, client, goal) -> NavigationResult:
        # A terminal callback can win the race with the manager's cancel task.
        # Do not submit the next corridor leg or follow a Spin while paused.
        manager = getattr(getattr(self, "node", None), "manager", None)
        if self.cancel_requested or getattr(manager, "navigation_inhibited", False) is True:
            return NavigationResult.CANCELED
        self._cancel_sent = False
        feedback = self.on_feedback if client is self.through or client is getattr(self,"client",None) else None
        loop = asyncio.get_running_loop()
        started = loop.time()
        action = ("spin" if client is self.spin else "through" if client is self.through
                  else "pose" if client is getattr(self,"client",None) else "keepout_exit")
        timer = loop.call_later(2., logger.warning, "navigation_accept_pending action=%s", action)
        try:
            # Keep ownership of a delayed Nav2 response even when the waiter
            # is canceled. wait() leaves the ROS bridge alive after a timeout.
            request = client.send_goal_async(goal, feedback_callback=feedback)
            pending = asyncio.create_task(await_ros_future(request))
            try:
                done, _ = await asyncio.wait({pending}, timeout=self.ACCEPT_TIMEOUT_SECONDS)
                if not done:
                    raise RuntimeError("navigation_accept_timeout")
                handle = pending.result()
            except BaseException:
                self._faulted = True
                pending.add_done_callback(self._late_acceptance)
                raise
        finally:
            timer.cancel()
        logger.info("navigation_accept action=%s elapsed_s=%.3f accepted=%s cancel_pending=%s",
                    action, loop.time() - started, handle.accepted, self.cancel_requested)
        if not handle.accepted:
            logger.warning("navigation_goal_rejected")
            return NavigationResult.FAILED
        self.goal_handle = handle
        try:
            if self.cancel_requested:
                await self._request_cancel()
            response = await await_ros_future(handle.get_result_async())
        except BaseException:
            self._faulted = True
            self._cancel_unowned_goal(handle)
            raise
        finally:
            self.goal_handle = None
        result = {GoalStatus.STATUS_SUCCEEDED: NavigationResult.SUCCEEDED,
                  GoalStatus.STATUS_CANCELED: NavigationResult.CANCELED}.get(response.status, NavigationResult.FAILED)
        logger.info("navigation_finished result=%s ros_status=%s", result.value, response.status)
        if (client is self.through and response.status == getattr(GoalStatus,"STATUS_ABORTED",6)
                and not self.cancel_requested and callable(getattr(self.node, "wait_stopped", None))):
            # Reuse the manager's one retry, never enqueue a second owner.
            if not await self.node.wait_stopped():
                raise RuntimeError("corridor_abort_stop_unconfirmed")
            await asyncio.sleep(1.)
            if self.cancel_requested:
                return NavigationResult.CANCELED
            if await self._fresh_navigation(self.node.get_clock().now().nanoseconds) is None:
                logger.warning("corridor_retry_no_fresh_pose")
                return NavigationResult.CANCELED if self.cancel_requested else NavigationResult.FAILED
        return result

    async def cancel(self) -> None:
        """Request cancellation and leave the terminal result to the goal owner."""
        self._external_cancel = True
        await self._request_cancel()

    async def _request_cancel(self) -> None:
        if not self._busy:
            return
        self.cancel_requested = True
        async with self._cancel_lock:
            handle = self.goal_handle
            if handle is None:
                logger.warning("navigation_cancel_pending_handle")
            elif not self._cancel_sent:
                logger.info("navigation_cancel_requested")
                request = handle.cancel_goal_async()
                self._cancel_sent = True
                try:
                    response = await asyncio.wait_for(
                        await_ros_future(request), timeout=self.CANCEL_ACK_SECONDS
                    )
                except asyncio.TimeoutError:
                    # The request may already be executing. Its terminal result is
                    # owned by _send; the manager still requires that result and a stop.
                    logger.warning("navigation_cancel_ack_timeout; waiting for terminal result")
                    return
                if not response.goals_canceling:
                    logger.warning("navigation_cancel_not_accepted; waiting for final result")

    async def wait_idle(self) -> None:
        """Wait for the local goal owner; this alone is not physical-stop proof."""
        await self._idle.wait()
