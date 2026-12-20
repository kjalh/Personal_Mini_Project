"""Make patrol decisions; the adapter owns WebSocket and ROS clients own actions."""

import asyncio
import base64
import logging
import math
import time
from enum import Enum
from uuid import uuid4

from .robot_types import EndResult, JsonObject, MapTrack, NavigationResult, Pose, XY, Waypoint
from .robot_ports import InputsPort, NavigatorPort, PickPort
from .server_adapter import ServerAdapter

logger = logging.getLogger(__name__)


class RobotState(str, Enum):
    """Local states; two active phases map to the server's working state."""

    IDLE = "idle"
    PATROLLING = "patrolling"
    PICKING = "picking"
    RETURNING = "returning"
    ERROR = "error"
    EMPTYING = "emptying"


def to_server_state(state: RobotState) -> str:
    """Convert the manager's detailed state to a server Status.state value."""
    if state in (RobotState.PATROLLING, RobotState.PICKING):
        return "working"
    return state.value


class JubjubManager:
    """Accept server commands and run one patrol through injected robot interfaces."""

    def __init__(
        self,
        adapter: ServerAdapter,
        navigator: NavigatorPort | None = None,
        pick_executor: PickPort | None = None,
        inputs: InputsPort | None = None,
    ) -> None:
        """Keep the transport, action clients, and latest robot observations."""
        self.adapter = adapter
        self.navigator = navigator
        self.pick_executor = pick_executor
        self.inputs = inputs
        self.state = RobotState.IDLE
        self.patrol_id: int | None = None
        self.home: XY | None = None
        self.points: list[Waypoint] = []
        self.latest_tracks: list[MapTrack] = []
        self.stop_event = asyncio.Event()
        self.shutdown_requested = False
        self.tracks_updated = asyncio.Event()
        self.patrol_task: asyncio.Task[None] | None = None
        self.event_tail: asyncio.Task[None] | None = None
        self.handled_tracks: set[int] = set()
        self.active_track_id: int | None = None
        # Provisional collection policy; physical picking stays disabled until verified.
        self.max_target_distance_m = 1.0
        self.max_detour_m = 2.0
        self.detour_used_m = 0.0
        self.max_collection_attempts = 3
        self.collection_attempts = 0

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(self) -> None:
        self.stop_event.set()
        logger.info("stop_requested patrol_id=%s state=%s", self.patrol_id, self.state.value)

    def request_shutdown(self) -> None:
        self.shutdown_requested = True
        self.request_stop()

    def update_tracks(self, tracks: list[MapTrack]) -> None:
        """Remember the latest map-frame tracks from hurwan_robot_interfaces."""
        self.latest_tracks = tracks
        self.tracks_updated.set()

    def queue_event(self, kind: str, data: JsonObject) -> None:
        """Report waypoint results in order without blocking the next safe movement."""
        previous = self.event_tail

        async def deliver() -> None:
            if previous is not None:
                await previous
            await self.adapter.send_event(kind, data)

        self.event_tail = asyncio.create_task(deliver(), name=f"event:{kind}")

    def queue_error(self, code: str, detail: str) -> None:
        pose = self.inputs.position if self.inputs is not None else None
        if pose is None:
            logger.error("Cannot report %s without a measured map pose", code)
            return
        self.queue_event("error", {
            "code": code, "patrol_id": self.patrol_id, "action": "returning",
            "position": {"x": pose["x"], "y": pose["y"]}, "detail": detail,
        })

    def status_data(self, position: Pose, battery_voltage: float) -> JsonObject:
        """Build server status from a measured map pose and battery voltage."""
        return {
            "state": to_server_state(self.state),
            "patrol_id": self.patrol_id,
            "position": position,
            "battery_voltage": battery_voltage,
        }

    def reconcile_finished_patrol(self) -> bool:
        """Accept the server's terminal task only after local motion has stopped."""
        if (self.state != RobotState.ERROR or self.patrol_id is None
            or (self.navigator is not None and self.navigator.moving)):
            return False
        logger.warning("Server already finished failed patrol_id=%s", self.patrol_id)
        self._clear_patrol(RobotState.ERROR)
        return True

    def _clear_patrol(self, state: RobotState) -> None:
        self.state = state
        self.patrol_id = None
        self.home = None
        self.points = []
        self.active_track_id = None

    async def command_loop(self) -> None:
        """Wait on the adapter queue while navigation runs in another task."""
        while True:
            command = await self.adapter.server_commands.get()
            try:
                await self.handle_command(command)
            except Exception:
                logger.exception("Command failed; continuing to receive commands")

    async def handle_command(self, command: JsonObject) -> None:
        """Dispatch one complete server message and ACK its message_id."""
        if command["type"] == "patrol_start":
            accepted, reason = await self.accept_start(command["data"])
        elif command["type"] == "patrol_stop":
            accepted, reason = await self.accept_stop(command["data"])
        else:
            accepted, reason = False, "unsupported_command"
        try:
            await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        except Exception:
            if accepted and command["type"] == "patrol_start":
                # No motion begins until the server command ACK has been sent.
                self.state = RobotState.IDLE
                self.patrol_id = None
                self.home = None
                self.points = []
            raise
        logger.info("command_processed type=%s message_id=%s accepted=%s reason=%s", command["type"], command["message_id"], accepted, reason)
        if accepted and command["type"] == "patrol_start":
            self.patrol_task = asyncio.create_task(self.run_patrol(), name=f"patrol:{self.patrol_id}")
            self.patrol_task.add_done_callback(self._patrol_done)

    def _patrol_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Patrol task failed; client remains running",
                         exc_info=(type(error), error, error.__traceback__))
            self.state = RobotState.ERROR

    async def accept_start(self, data: JsonObject) -> tuple[bool, str | None]:
        """Validate a new patrol and save its home and ordered route."""
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.IDLE:
            return False, "already_working"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.motion_ready():
            return False, "map_pose_lidar_or_battery_not_ready"
        try:
            patrol_id = data["patrol_id"]
            home = data["home"]
            points = data["points"]
            if (
                type(patrol_id) is not int
                or patrol_id <= 0
                or not isinstance(points, list)
            ):
                raise ValueError
            for point in [home, *points]:
                if not all(math.isfinite(float(point[key])) for key in ("x", "y")):
                    raise ValueError
            if len({point["seq"] for point in points}) != len(points):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return False, "invalid_patrol_route"
        self.patrol_id = patrol_id
        self.home = home
        self.points = sorted(points, key=lambda point: point["seq"])
        self.stop_event.clear()
        self.handled_tracks.clear()
        self.detour_used_m = 0.0
        self.collection_attempts = 0
        self.state = RobotState.PATROLLING
        logger.info("Patrol accepted: %s", patrol_id)
        return True, None

    async def accept_stop(self, data: JsonObject) -> tuple[bool, str | None]:
        """Request a return home; the patrol task cancels its active navigation."""
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        # The navigation owner observes the event and performs goal cancellation.
        self.request_stop()
        return True, None

    async def run_patrol(self) -> None:
        """Visit points in order, report arrivals or skips, then return home."""
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        skipped = 0
        logger.info("patrol_started patrol_id=%s points=%s", self.patrol_id, len(self.points))
        try:
            for point in self.points:
                if self.stop_requested:
                    break
                logger.info("waypoint_started patrol_id=%s seq=%s goal=(%s,%s)", self.patrol_id, point["seq"], point["x"], point["y"])
                result = await self._visit_point(point)
                if result == NavigationResult.FAILED and not self.stop_requested:
                    logger.warning("waypoint_retry patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                    result = await self._visit_point(point)
                if self.stop_requested:
                    break
                if result == NavigationResult.CANCELED:
                    logger.error("Unexpected navigation cancellation; returning home")
                    self.queue_error("device_failure", "Unexpected navigation cancellation")
                    await self.return_home("aborted")
                    return
                if result == NavigationResult.SUCCEEDED:
                    skipped = 0
                    self.queue_event(
                        "point_arrived",
                        {
                            "patrol_id": self.patrol_id,
                            "seq": point["seq"],
                            "result": "arrived",
                        },
                    )
                    # Collection is coordinated inside _visit_point().
                else:
                    skipped += 1
                    self.queue_event(
                        "point_arrived",
                        {
                            "patrol_id": self.patrol_id,
                            "seq": point["seq"],
                            "result": "skipped",
                            "reason": "navigation_failed",
                        },
                    )
                    if skipped >= 2:
                        logger.error("Two consecutive points were skipped; returning home")
                        self.queue_error("path_blocked", "Two consecutive points were skipped")
                        await self.return_home("aborted")
                        return
            if not self.shutdown_requested:
                await self.return_home("stopped" if self.stop_requested else "completed")
        except Exception:
            logger.exception("Patrol failed")
            if (not self.shutdown_requested and self.state in (RobotState.PATROLLING, RobotState.PICKING)
                and self.home is not None and self.navigator.ready()):
                try:
                    await self.return_home("aborted")
                    return
                except Exception:
                    logger.exception("Fallback return failed")
            self.state = RobotState.ERROR

    async def return_home(self, end_result: EndResult) -> None:
        """Navigate to the server's home point and report the final result."""
        if self.shutdown_requested:
            return
        self.state = RobotState.RETURNING
        logger.info("return_started patrol_id=%s result=%s", self.patrol_id, end_result)
        if self.home is None or self.navigator is None:
            raise RuntimeError("No home point")
        for _ in range(2):
            if self.shutdown_requested:
                return
            for _ in range(60):
                if self.inputs is not None and self.inputs.motion_ready() and self.navigator.ready():
                    break
                await asyncio.sleep(0.5)
            else:
                logger.error("Return blocked: map pose, lidar, battery or Nav2 unavailable")
                await self._finish_return_failure("Map pose, lidar, battery or Nav2 unavailable")
                return
            result = await self.navigator.go_to(self.home["x"], self.home["y"])
            if self.shutdown_requested:
                return
            if result == NavigationResult.CANCELED:
                await self._finish_return_failure("Home navigation canceled")
                return
            if result == NavigationResult.SUCCEEDED:
                if self.event_tail is not None:
                    await self.event_tail
                await self.adapter.send_event(
                    "patrol_end", {"patrol_id": self.patrol_id, "result": end_result}
                )
                self.event_tail = None
                self._clear_patrol(RobotState.IDLE)
                logger.info("Patrol ended: %s", end_result)
                return
        await self._finish_return_failure("Navigation to home failed twice")

    async def _finish_return_failure(self, detail: str) -> None:
        self.state = RobotState.ERROR
        await self._report_error("return_failed", detail, action="stopped")
        self._clear_patrol(RobotState.ERROR)

    async def _visit_point(self, point: Waypoint) -> NavigationResult:
        """Visit one waypoint, resuming the same waypoint after a collection."""
        while not self.stop_requested:
            result, target = await self._move_until_target(point)
            if self.stop_requested:
                return result
            if target is None and result == NavigationResult.SUCCEEDED:
                # A new observation may have arrived at the same time as the goal result.
                target = self._select_target(point)
            if target is None:
                return result
            await self._approach_and_pick(target, point)
            logger.info("waypoint_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
        return NavigationResult.CANCELED

    async def _cancel_move(
        self, move_task: asyncio.Task[NavigationResult], reason: str
    ) -> NavigationResult:
        """Request Nav2 cancellation, then wait for its terminal action result."""
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if not move_task.done():
            logger.info("move_cancel_requested patrol_id=%s reason=%s", self.patrol_id, reason)
            await self.navigator.cancel()
        return await asyncio.wait_for(asyncio.shield(move_task), timeout=10.0)

    async def _move_until_target(
        self, point: Waypoint, *, allow_collection: bool = True
    ) -> tuple[NavigationResult, MapTrack | None]:
        """Own one movement and wait for observation, stop, or movement completion."""
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if self.stop_requested:
            return NavigationResult.CANCELED, None
        move_task = asyncio.create_task(
            self.navigator.go_to(point["x"], point["y"]),
            name=f"move:{self.patrol_id}:{point['seq']}",
        )
        stop_task = asyncio.create_task(self.stop_event.wait(), name="stop_wait")
        try:
            while True:
                tracks_task = (
                    asyncio.create_task(self.tracks_updated.wait(), name="tracks_wait")
                    if allow_collection else None
                )
                try:
                    waiters: set[asyncio.Task] = {move_task, stop_task}
                    if tracks_task is not None:
                        waiters.add(tracks_task)
                    done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    if self.stop_requested:
                        return await self._cancel_move(move_task, "patrol_stop"), None
                    if move_task in done:
                        return move_task.result(), None
                    self.tracks_updated.clear()
                    target = self._select_target(point)
                    if target is None:
                        continue
                    result = await self._cancel_move(move_task, "collection")
                    if result == NavigationResult.CANCELED and not self.stop_requested:
                        return result, target
                    return result, None
                finally:
                    if tracks_task is not None:
                        tracks_task.cancel()
                        await asyncio.gather(tracks_task, return_exceptions=True)
        finally:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
            if not move_task.done():
                try:
                    await self._cancel_move(move_task, "owner_cleanup")
                except Exception:
                    logger.exception("navigation_stop_unconfirmed; verify physical stop")
                    move_task.cancel()
                    await asyncio.gather(move_task, return_exceptions=True)
                    raise
            else:
                await asyncio.gather(move_task, return_exceptions=True)

    def _collection_cost(self, target: MapTrack, point: Waypoint, pose: Pose) -> float:
        """Euclidean detour estimate, not measured travel or collision-free path."""
        here = (pose["x"], pose["y"])
        trash = (target["x"], target["y"])
        goal = (point["x"], point["y"])
        return max(0.0, math.dist(here, trash) + math.dist(trash, goal) - math.dist(here, goal))

    def _select_target(self, point: Waypoint) -> MapTrack | None:
        """Select only a fresh, unhandled candidate within the provisional budget."""
        inputs = self.inputs
        if (self.stop_requested or self.pick_executor is None
            or not self.pick_executor.ready() or inputs is None
            or not inputs.ready() or inputs.position is None or inputs.jpeg is None
            or time.monotonic() - inputs.jpeg_received_at > 5
            or time.monotonic() - inputs.tracks_received_at > 5
            or self.collection_attempts >= self.max_collection_attempts):
            return None
        pose = inputs.position
        candidates: list[tuple[float, float, MapTrack]] = []
        for track in self.latest_tracks:
            if (not track["observed"] or not inputs.is_track_fresh(track["last_seen"])
                or track["track_id"] in self.handled_tracks
                or track["material"] not in ("plastic", "can", "glass", "general")
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))):
                continue
            distance = math.dist((pose["x"], pose["y"]), (track["x"], track["y"]))
            cost = self._collection_cost(track, point, pose)
            if distance <= self.max_target_distance_m and self.detour_used_m + cost <= self.max_detour_m:
                candidates.append((cost, distance, track))
        if not candidates:
            return None
        cost, distance, track = min(candidates, key=lambda item: (item[0], item[1], item[2]["track_id"]))
        logger.info("target_selected patrol_id=%s seq=%s track_id=%s distance=%.3f detour=%.3f",
                    self.patrol_id, point["seq"], track["track_id"], distance, cost)
        return track

    async def _approach_and_pick(self, target: MapTrack, point: Waypoint) -> None:
        """Revalidate the target, approach provisionally, and reuse the pick workflow.

        Physical picking is disabled until approach clearance and actuator contracts
        have been verified. A Nav2 terminal result alone is not proof of safe grasping.
        """
        inputs = self.inputs
        if (self.stop_requested or inputs is None or self.pick_executor is None
            or not self.pick_executor.ready() or not inputs.ready() or inputs.position is None):
            return
        track_id = target["track_id"]
        current = next((t for t in self.latest_tracks if t["track_id"] == track_id), None)
        self.handled_tracks.add(track_id)
        self.collection_attempts += 1
        if (current is None or not current["observed"]
            or not inputs.is_track_fresh(current["last_seen"])
            or current["material"] != target["material"]
            or not 0.5 <= current["confidence"] <= 1.0
            or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))):
            logger.info("target_lost track_id=%s", track_id)
            return
        pose = inputs.position
        cost = self._collection_cost(current, point, pose)
        distance = math.dist((pose["x"], pose["y"]), (current["x"], current["y"]))
        if distance > self.max_target_distance_m or self.detour_used_m + cost > self.max_detour_m:
            return
        self.detour_used_m += cost
        self.active_track_id = track_id
        try:
            if distance > 0.25:
                # Provisional stand-off only; validate footprint and arm reach before enabling pick.
                scale = (distance - 0.20) / distance
                approach: Waypoint = {
                    "seq": point["seq"],
                    "x": pose["x"] + (current["x"] - pose["x"]) * scale,
                    "y": pose["y"] + (current["y"] - pose["y"]) * scale,
                }
                logger.info("approach_started patrol_id=%s track_id=%s goal=(%.3f,%.3f)",
                            self.patrol_id, track_id, approach["x"], approach["y"])
                result, _ = await self._move_until_target(approach, allow_collection=False)
                if result == NavigationResult.CANCELED and not self.stop_requested:
                    raise RuntimeError("Approach unexpectedly canceled")
                if result != NavigationResult.SUCCEEDED or self.stop_requested:
                    logger.warning("approach_ended track_id=%s result=%s", track_id, result.value)
                    return
            confirmed = await self._confirm_track(current)
            if confirmed is None or self.stop_requested:
                logger.info("target_confirmation_failed track_id=%s", track_id)
                return
            await self.handle_detection(confirmed)
        finally:
            self.active_track_id = None

    async def _pick_nearby(self) -> None:
        """Choose one recent, confident track when physical picking is enabled."""
        if (
            self.pick_executor is None
            or not self.pick_executor.ready()
            or self.inputs is None
        ):
            return
        if self.stop_requested or not self.inputs.ready():
            return
        if self.inputs.jpeg is None or self.inputs.position is None:
            return
        if time.monotonic() - self.inputs.jpeg_received_at > 5:
            return
        if time.monotonic() - self.inputs.tracks_received_at > 5:
            return
        pose = self.inputs.position
        for track in self.latest_tracks:
            if not track["observed"] or not self.inputs.is_track_fresh(track["last_seen"]):
                continue
            if track["track_id"] in self.handled_tracks:
                continue
            if track["material"] not in ("plastic", "can", "glass", "general"):
                continue
            if not math.isfinite(track["confidence"]) or not 0.5 <= track["confidence"] <= 1.0:
                continue
            if not all(math.isfinite(track[key]) for key in ("x", "y", "z")):
                continue
            if math.dist((track["x"], track["y"]), (pose["x"], pose["y"])) > 0.25:
                continue
            self.active_track_id = track["track_id"]
            try:
                confirmed = await self._confirm_track(track)
                if confirmed is None:
                    return
                self.handled_tracks.add(track["track_id"])
                await self.handle_detection(confirmed)
            finally:
                self.active_track_id = None
            break

    async def _confirm_track(self, initial: MapTrack) -> MapTrack | None:
        """Require two newer observations of the same target while stopped.

        This is only a perception gate, not proof that physical grasping is safe.
        """
        if self.inputs is None:
            return None
        seen = (initial["last_seen"]["sec"], initial["last_seen"]["nanosec"])
        count = 0
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not self.stop_requested:
            if self.inputs.ready() and self.inputs.position is not None:
                pose = self.inputs.position
                for track in self.latest_tracks:
                    if track["track_id"] != initial["track_id"] or not track["observed"]:
                        continue
                    if track["material"] != initial["material"] or not 0.5 <= track["confidence"] <= 1.0:
                        continue
                    if not self.inputs.is_track_fresh(track["last_seen"]):
                        continue
                    if not all(math.isfinite(track[k]) for k in ("x", "y", "z")):
                        continue
                    if math.dist((track["x"], track["y"]), (pose["x"], pose["y"])) > 0.25:
                        continue
                    stamp = (track["last_seen"]["sec"], track["last_seen"]["nanosec"])
                    if stamp > seen:
                        seen = stamp
                        count += 1
                        if count >= 2:
                            return track
            await asyncio.sleep(0.05)
        return None

    async def handle_detection(self, detection: MapTrack) -> None:
        """Store a detection before asking the pick action to collect it."""
        if self.inputs is None or self.pick_executor is None or self.inputs.jpeg is None:
            return
        detection_id = str(uuid4())
        logger.info("detection_started patrol_id=%s track_id=%s detection_id=%s", self.patrol_id, detection["track_id"], detection_id)
        await self.adapter.send_event(
            "detection",
            {
                "detection_id": detection_id,
                "patrol_id": self.patrol_id,
                "material": detection["material"],
                "confidence": detection["confidence"],
                "position": {"x": detection["x"], "y": detection["y"]},
                "image": base64.b64encode(self.inputs.jpeg).decode("ascii"),
            },
        )
        self.state = RobotState.PICKING
        logger.info("pick_started patrol_id=%s track_id=%s detection_id=%s", self.patrol_id, detection["track_id"], detection_id)
        try:
            # Re-check after the network ACK, which may have taken seconds.
            current = next((track for track in self.latest_tracks
                            if track["track_id"] == detection["track_id"]), None)
            if (self.stop_requested or current is None or not current["observed"]
                or not self.inputs.is_track_fresh(current["last_seen"])
                or not self.inputs.ready() or self.inputs.position is None
                or not self.pick_executor.ready()
                or current["material"] != detection["material"]
                or not 0.5 <= current["confidence"] <= 1.0
                or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
                or math.dist((current["x"], current["y"]),
                             (self.inputs.position["x"], self.inputs.position["y"])) > 0.25):
                success, reason = False, "target_not_ready"
            else:
                success, reason = await self.pick_executor.pick(current)
            result = {
                "detection_id": detection_id,
                "patrol_id": self.patrol_id,
                "result": "collected" if success else "failed",
            }
            if not success:
                result["reason"] = (reason or "pick_failed")[:1000]
            await self.adapter.send_event("pick_result", result)
            logger.info("pick_finished patrol_id=%s track_id=%s detection_id=%s success=%s reason=%s", self.patrol_id, detection["track_id"], detection_id, success, reason)
        finally:
            self.state = RobotState.PATROLLING

    async def _report_error(
        self, code: str, detail: str, action: str = "returning"
    ) -> None:
        """Send a server error with the latest measured map position."""
        if self.inputs is None or self.inputs.position is None:
            raise RuntimeError("Cannot report error without a measured pose")
        pose = self.inputs.position
        await self.adapter.send_event(
            "error",
            {
                "code": code,
                "patrol_id": self.patrol_id,
                "action": action,
                "position": {"x": pose["x"], "y": pose["y"]},
                "detail": detail,
            },
        )
