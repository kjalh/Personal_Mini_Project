"""JubJub v2 patrol and 4-stage trash collection manager.

4-stage collection pipeline:
  1. Discover (_select_target): pick closest stable 3D track in odom frame.
  2. Approach (_approach_target): stop patrol, move to 22 cm standoff if > 30 cm.
  3. Confirm  (_confirm_for_pick): tilt camera 12 deg down, confirm in odom frame
              within 3.5 s, with 1 short re-approach if still > 30 cm (no 30-33 cm deadzone).
  4. Pick     (handle_detection): grasp via odom->base_footprint IK, check visual
              absence, deposit, or a stationary then diagonal retry if still visible.
"""

import asyncio
import base64
import logging
import math
import os
import time
from collections import deque
from enum import Enum
from pathlib import Path
from uuid import uuid4

from .collection_geometry import PICK_HELD_MAX_PULSE, PICK_DISTANCE_M
from .patrol_policy import PatrolPolicy
from .robot_ports import BinSorterPort, InputsPort, NavigatorPort, PickPort
from .robot_types import (
    LIDAR_FAULTS,
    PAUSABLE_MOTION_FAULTS,
    EndResult,
    ImageCandidate,
    JsonObject,
    MapTrack,
    NavigationResult,
    Pose,
    Stamp,
    Waypoint,
    XY,
)
from .server_adapter import ServerAdapter

logger = logging.getLogger(__name__)

_REAL_ASYNCIO_SLEEP = asyncio.sleep

STOPPED_APPROACH_RESULTS = frozenset({
    "drop_approach_budget_exhausted", "drop_approach_target_changed",
    "drop_approach_progress_unconfirmed", "marker_views_disagree", "drop_approach_unconfirmed",
})

DROP_CHECK_TEXT = {
    "confirmed": "상자 안에 들어간 것을 확인했어요",
    "missed": "상자 밖에 떨어졌어요 · 확인 필요",
    "lost": "상자에 도착하기 전에 떨어뜨린 것 같아요 · 확인 필요",
    "unconfirmed": "투하 동작 완료 · 상자 안은 확인하지 못했어요",
}

VALID_MATERIALS = frozenset({"plastic", "can", "glass", "general"})

# Measured arm IK limit is 0.300 m (0.306 m fails). Approach targets 0.22 m so
# a 5 cm Nav2 arrival error still lands inside 0.27 m <= 0.30 m.
APPROACH_STANDOFF_M = 0.22
MAX_TARGET_DISTANCE_M = 1.5
MAX_DETOUR_M = 3.0

TRACK_STABLE_TOLERANCE_M = 0.12
CONFIRM_MATCH_TOLERANCE_M = 0.15
SIDE_RETRY_MATCH_M = 0.30  # post-contact displacement only, not arm reach
SIDE_RETRY_REAPPROACH_M = 0.45
CONFIRM_TIMEOUT_S = 3.5
CONFIRM_MIN_CONFIDENCE = 0.40
REOBSERVE_CANCEL_TIMEOUT_S = 2.5
CANCEL_RESULT_SOFT_WAIT_S = 10.0
CANCEL_RESULT_HARD_WAIT_S = 30.0
FLOOR_MAX_Z_M = 0.14
HELD_DISTANCE_M = 0.22
HELD_AREA_RATIO = 2.0
GRIPPER_OPEN_PULSE = 130
FAILED_TRACK_COOLDOWN_S = 15.0
PENDING_TRACK_TTL_S = 60.0
PENDING_TRACK_MAX_ITEMS = 5
POSE_RESET_WAIT_S = 3.0
POSE_RESET_DIST_M = 0.5
HOME_EXCLUSION_RADIUS_M = 0.90
MAX_TARGET_BBOX_AREA_RATIO = 0.50
# Camera-plane estimates, not physical dimensions. Broad floor objects and
# elevated, wide objects included shoes in patrols 305/306. Allow slim bottles.
MAX_PROJECTED_AREA_M2 = 0.028
ELEVATED_TARGET_Z_M = 0.105
ELEVATED_SHORT_EDGE_M = 0.11
HOME_SORT_YAW_RAD = math.pi  # map -X (origin left) facing ArUco sorting mat


class RobotState(str, Enum):
    """Local states; two active phases map to the server's working state."""

    IDLE = "idle"
    PATROLLING = "patrolling"
    PICKING = "picking"
    RETURNING = "returning"
    PAUSED = "paused"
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
        *,
        bin_sorter: BinSorterPort | None = None,
        policy: PatrolPolicy | None = None,
        enable_2d_candidate: bool | None = None,
        enable_depth_refinement: bool | None = None,
        direct_drop: bool | None = None,
    ) -> None:
        self.adapter = adapter
        self.policy = policy if policy is not None else PatrolPolicy.from_env()
        self.navigator = navigator
        self.pick_executor = pick_executor
        self.inputs = inputs
        self.bin_sorter = bin_sorter

        # Optional legacy paths (default OFF to avoid 5s synchronous ONNX stalls).
        self.enable_2d_candidate = (
            os.environ.get("JUBJUB_ENABLE_2D_CANDIDATE") == "1"
            if enable_2d_candidate is None
            else enable_2d_candidate
        )
        self.enable_depth_refinement = (
            os.environ.get("JUBJUB_ENABLE_DEPTH_REFINEMENT") == "1"
            if enable_depth_refinement is None
            else enable_depth_refinement
        )
        # Direct-drop mode (no side baskets, front-mounted ArUco drop boxes): carry 1 item home in gripper.
        self.direct_drop = (
            os.environ.get("JUBJUB_DIRECT_DROP") == "1"
            if direct_drop is None
            else direct_drop
        )
        self._held_material: str | None = None

        # Patrol state
        self.state = RobotState.IDLE
        self.patrol_id: int | None = None
        self.home: XY | None = None
        self.points: list[Waypoint] = []
        self.last_motion_pose: Pose | None = None
        self.stop_reason = "patrol_stop"
        self.pause_reason: str | None = None
        self.pause_deadline = 0.0
        self.paused_from: RobotState | None = None
        self.pause_action: str | None = None  # None | "pause" | "return" | "reset"
        self.pose_reset_wait_s = POSE_RESET_WAIT_S
        self.pose_reset_dist_m = POSE_RESET_DIST_M
        self.shutdown_requested = False

        # Async coordination
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        # Remains clear through cancellation, terminal result AND the odometry check.
        self._motion_idle = asyncio.Event()
        self._motion_idle.set()
        self._travel_pose_required = False
        self._stowed_awaiting_travel = False
        self._return_pending = False
        self._front_candidate = None
        self._arm_fault = False
        self.user_pause_event = asyncio.Event()
        self.user_resume_event = asyncio.Event()
        self.user_resume_event.set()
        self.perception_updated = asyncio.Event()
        self.patrol_task: asyncio.Task[None] | None = None
        self.event_tail: asyncio.Task[None] | None = None

        # Perception buffers
        self.latest_tracks: list[MapTrack] = []
        self.previous_track_frames: deque[list[MapTrack]] = deque(maxlen=8)
        self.image_size: tuple[int, int] | None = None
        self.camera_focal_px: tuple[float, float] | None = None
        self.latest_candidates: list[ImageCandidate] = []
        self.stable_candidates: list[ImageCandidate] = []
        self.last_image_attempt: ImageCandidate | None = None
        self.candidate_revision = 0

        # Collection state & tuning
        # Opt-in demo route: navigate to each point, stop and observe there.
        mode_file = Path.home() / ".config/jubjub/waypoint_collection.enabled"
        self.waypoint_collection = os.environ.get(
            "JUBJUB_WAYPOINT_COLLECTION", "1" if mode_file.is_file() else "0") == "1"
        self.waypoint_observe_s = 1.5
        self.unconfirmed_deposits: list[str] = []
        self.handled_tracks: set[int] = set()
        self.track_cooldowns: dict[int, float] = {}
        self.pending_tracks: dict[int, tuple[MapTrack, float]] = {}
        self.active_track_id: int | None = None
        self._approach_reference: MapTrack | None = None
        self.max_target_distance_m = MAX_TARGET_DISTANCE_M
        self.pick_distance_m = PICK_DISTANCE_M
        self.approach_standoff_m = APPROACH_STANDOFF_M
        self.max_detour_m = MAX_DETOUR_M
        self.home_exclusion_radius_m = HOME_EXCLUSION_RADIUS_M
        self.home_sort_yaw: float | None = float(
            os.environ.get("JUBJUB_HOME_SORT_YAW", str(HOME_SORT_YAW_RAD))
        )
        self.confirm_timeout_s = CONFIRM_TIMEOUT_S
        self.cooldown_s = FAILED_TRACK_COOLDOWN_S
        self.detour_used_m = 0.0
        self.phase = "idle"
        self.phase_detail = "대기 중"

    # =========================================================================
    # Coordinate helpers (prefer odom to eliminate AMCL map-jump regressions)
    # =========================================================================

    @staticmethod
    def _has_odom_xy(track: MapTrack) -> bool:
        return (
            "odom_x" in track
            and "odom_y" in track
            and math.isfinite(track["odom_x"])
            and math.isfinite(track["odom_y"])
        )

    @staticmethod
    def _track_z(track: MapTrack) -> float:
        if "odom_z" in track and math.isfinite(track["odom_z"]):
            return track["odom_z"]
        return track["z"]

    def _robot_local_xy(self, track: MapTrack) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """Return (robot_xy, track_xy) in odom frame if available, else map frame."""
        if self.inputs is None:
            return None
        odom_pose = getattr(self.inputs, "odom_position", None)
        if self._has_odom_xy(track) and odom_pose is not None:
            return (odom_pose["x"], odom_pose["y"]), (track["odom_x"], track["odom_y"])
        pose = self.inputs.position
        if pose is None:
            return None
        return (pose["x"], pose["y"]), (track["x"], track["y"])

    def _distance_to(self, track: MapTrack) -> float | None:
        pair = self._robot_local_xy(track)
        if pair is None:
            return None
        return math.dist(pair[0], pair[1])

    @classmethod
    def _track_shift(cls, a: MapTrack, b: MapTrack) -> float:
        """Distance between two observations of a target, preferring odom frame."""
        if cls._has_odom_xy(a) and cls._has_odom_xy(b):
            return math.hypot(a["odom_x"] - b["odom_x"], a["odom_y"] - b["odom_y"])
        return math.hypot(a["x"] - b["x"], a["y"] - b["y"])

    # =========================================================================
    # Cooldown & handled-track bookkeeping
    # =========================================================================

    def _mark_cooldown(self, *track_ids: int) -> None:
        until = time.monotonic() + self.cooldown_s
        for tid in track_ids:
            self.track_cooldowns[tid] = until

    def _is_in_cooldown(self, track_id: int) -> bool:
        until = self.track_cooldowns.get(track_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            self.track_cooldowns.pop(track_id, None)
            return False
        return True

    # =========================================================================
    # Control flags, safety monitor & perception updates
    # =========================================================================

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    @property
    def navigation_inhibited(self) -> bool:
        """Read on the command loop just before every Nav2 send, including later legs."""
        return (self.shutdown_requested or self.pause_action == "reset"
                or self.user_pause_event.is_set() or self.pause_event.is_set()
                or (self.stop_requested and self.state != RobotState.RETURNING))

    def request_stop(self, reason: str = "patrol_stop") -> None:
        if self.stop_requested:
            return
        self.stop_reason = reason
        self.stop_event.set()
        logger.info("stop_requested patrol_id=%s state=%s reason=%s", self.patrol_id, self.state.value, reason)

    def request_pause(self, reason: str) -> None:
        if not self.pause_event.is_set():
            self.pause_deadline = time.monotonic() + self.policy.recovery_timeout_s
        if self.pause_reason != reason:
            logger.warning("motion_paused patrol_id=%s reason=%s", self.patrol_id, reason)
        self.pause_reason = reason
        self.pause_event.set()

    def check_motion(self, reason: str | None, *, driving: bool) -> None:
        pose = getattr(self.inputs, "position", None)
        if pose is not None:
            self.last_motion_pose = pose
        if driving and (reason in PAUSABLE_MOTION_FAULTS or reason == "low_battery"):
            self.request_pause(reason)
        if (
            self.home is None
            or self.stop_requested
            or self.state not in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING)
            or reason == "pose_or_battery_unavailable"
        ):
            return
        voltage = getattr(self.inputs, "battery_voltage", None)
        if voltage is None or pose is None:
            return
        start, home = (pose["x"], pose["y"]), (self.home["x"], self.home["y"])
        distance = self.navigator.home_distance(start, home) if self.navigator is not None else math.dist(start, home)
        required = self.policy.required_home_voltage(distance)
        if reason == "low_battery" or voltage <= required:
            detail = f"Battery {voltage:.3f} V, home {distance:.2f} m requires {required:.3f} V"
            logger.warning("battery_return patrol_id=%s %s", self.patrol_id, detail)
            self.request_stop("low_battery")
            self.queue_error("low_battery", detail)

    def request_shutdown(self) -> None:
        self.shutdown_requested = True
        self.pause_action = "reset"
        self.request_stop()
        self.pause_event.set()
        self.user_pause_event.clear()
        self.user_resume_event.set()

    def update_tracks(self, tracks: list[MapTrack]) -> None:
        self.previous_track_frames.append(self.latest_tracks)
        self.latest_tracks = tracks
        self.perception_updated.set()
        # #333: a second object can leave view before the approach ends.
        # Only observe here. Do not cancel or redirect the active goal.
        ref = self._approach_reference
        if (ref is not None and tracks and not self.shutdown_requested and not self.stop_requested
                and not self.pause_event.is_set() and not self.user_pause_event.is_set()
                and self.pause_action is None and self.inputs is not None and self.inputs.motion_ready()):
            self._cache_visible_neighbors(ref)

    def update_candidates(self, candidates: list[ImageCandidate]) -> None:
        previous = self.latest_candidates
        if self.last_image_attempt is not None:
            match = next((c for c in candidates if self._same_image_candidate(self.last_image_attempt, c)), None)
            if match is not None:
                self.last_image_attempt = match
        self.stable_candidates = [
            c
            for c in candidates
            if self._box_in_view(c["bbox"])
            and any(
                self._box_in_view(p["bbox"])
                and p["stamp"] != c["stamp"]
                and self._same_image_candidate(p, c)
                for p in previous
            )
        ]
        self.latest_candidates = candidates
        self.candidate_revision += 1
        self.perception_updated.set()

    @staticmethod
    def _stamp_ns(stamp: Stamp) -> int:
        return stamp["sec"] * 1_000_000_000 + stamp["nanosec"]

    def _same_image_candidate(self, prior: ImageCandidate, current: ImageCandidate) -> bool:
        age = self._stamp_ns(current["stamp"]) - self._stamp_ns(prior["stamp"])
        return (
            0 <= age <= 2_000_000_000
            and prior["class_id"] == current["class_id"]
            and self._box_overlap(prior["bbox"], current["bbox"]) >= 0.5
        )

    def _box_in_view(self, box: list[int]) -> bool:
        if self.image_size is None or len(box) != 4:
            return False
        width, height = self.image_size
        return 0 < box[0] < box[2] < width - 1 and 0 < box[1] < box[3] < height - 1

    def _observed_again(self, track: MapTrack) -> bool:
        if not self._box_in_view(track["bbox"]):
            return False
        now = self._stamp_ns(track["last_seen"])
        return any(
            prior["track_id"] == track["track_id"]
            and prior["observed"]
            and prior["material"] == track["material"]
            and 0 < now - self._stamp_ns(prior["last_seen"]) <= 2_000_000_000
            and self._box_in_view(prior["bbox"])
            and self._track_shift(prior, track) <= TRACK_STABLE_TOLERANCE_M
            and not self._is_excluded_target(prior)
            for frame in reversed(self.previous_track_frames)
            for prior in frame
        )

    @staticmethod
    def _box_overlap(a: list[int], b: list[int]) -> float:
        width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
        height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
        intersection = width * height
        area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
        area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
        return intersection / max(1, area_a + area_b - intersection)

    @classmethod
    def _box_near(cls, a: list[int], b: list[int]) -> bool:
        if cls._box_overlap(a, b) >= 0.25:
            return True
        center_a = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
        center_b = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        return math.dist(center_a, center_b) <= 1.5 * max(b[2] - b[0], b[3] - b[1])

    # =========================================================================
    # Server protocol helpers (unchanged contract)
    # =========================================================================

    def queue_event(self, kind: str, data: JsonObject) -> None:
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
        self.queue_event(
            "error",
            {
                "code": code,
                "patrol_id": self.patrol_id,
                "action": "returning",
                "position": {"x": pose["x"], "y": pose["y"]},
                "detail": detail,
            },
        )

    def status_data(self, position: Pose | None, battery_voltage: float) -> JsonObject:
        data = {
            "state": to_server_state(self.state),
            "patrol_id": self.patrol_id,
            "position": position,
            "battery_voltage": battery_voltage,
        }
        if os.environ.get("ROBOT_STATUS_SERVO_READY") == "1":
            data["servo_ready"] = bool(self.pick_executor and self.pick_executor.ready())
        return data

    def set_phase(self, phase: str, detail: str = "") -> None:
        self.phase = phase
        self.phase_detail = detail

    def debug_status(self) -> JsonObject:
        phase = self.phase
        detail = self.phase_detail
        if self.pause_event.is_set():
            if self.pause_reason in LIDAR_FAULTS:
                phase = "lidar_recovering"
                detail = f"라이다 복구 대기 중 ({self.pause_reason})"
            else:
                phase = "paused"
                detail = f"안전 일시정지 ({self.pause_reason or 'waiting'})"
        elif self.user_pause_event.is_set() or self.state == RobotState.PAUSED:
            pending = not self._motion_idle.is_set()
            phase = "stopping" if pending else "paused"
            detail = "중단 처리 중 · 실제 정지 확인 필요" if pending else "사용자 일시정지 중"
        elif self.state == RobotState.ERROR:
            phase = "error"
            detail = detail or "로봇 오류 정지"

        inputs = self.inputs
        battery = getattr(inputs, "battery_voltage", None)
        block_reason = inputs.motion_block_reason() if inputs is not None else None
        lidar_healthy = (
            None
            if inputs is None
            else bool(getattr(inputs, "lidar_healthy", True))
            and block_reason not in LIDAR_FAULTS
        )
        servo_ready = None if self.pick_executor is None else bool(self.pick_executor.ready())
        return {
            "robot_state": to_server_state(self.state),
            "phase": phase,
            "phase_detail": detail[:200],
            "telemetry": {
                "battery_voltage": round(float(battery), 3) if battery is not None else None,
                "lidar_healthy": lidar_healthy,
                "servo_ready": servo_ready,
                "motion_block_reason": block_reason,
            },
        }

    def reconcile_finished_patrol(self) -> bool:
        if (
            self.state != RobotState.ERROR
            or self.patrol_id is None
            or (self.navigator is not None and self.navigator.moving)
        ):
            return False
        logger.warning("Server already finished failed patrol_id=%s", self.patrol_id)
        self._clear_patrol(RobotState.ERROR)
        return True

    def _clear_patrol(self, state: RobotState) -> None:
        self._front_candidate = None
        self._held_material = None
        self._return_pending = self._stowed_awaiting_travel = False
        self.state = state
        self.set_phase("error" if state == RobotState.ERROR else "idle", "오류 정지" if state == RobotState.ERROR else "대기 중")
        self.patrol_id = None
        self.home = None
        self.points = []
        self.last_motion_pose = None
        self.active_track_id = None
        self.pause_reason = None
        self.paused_from = None
        self.pause_action = None
        self.pause_event.clear()
        self.user_pause_event.clear()
        self.user_resume_event.set()
        if self.inputs is not None:
            self.inputs.latest_plan = None
            reset_trail = getattr(self.inputs, "reset_trail", None)
            if callable(reset_trail):
                reset_trail(None)

    async def _motion_operation(self, operation):
        """Single patrol owner. Keep operator releases out of an unfinished movement."""
        self._motion_idle.clear()
        try:
            return await operation
        finally:
            self._motion_idle.set()

    def _require_travel_pose(self) -> None:
        if self._arm_fault or self._travel_pose_required:
            raise RuntimeError("arm_travel_unconfirmed")

    async def command_loop(self) -> None:
        while True:
            command = await self.adapter.server_commands.get()
            try:
                await self.handle_command(command)
            except Exception:
                logger.exception("Command failed; continuing to receive commands")

    async def handle_command(self, command: JsonObject) -> None:
        cmd_type = command["type"]
        if (cmd_type in ("patrol_resume", "patrol_return", "pose_reset")
                and self.state == RobotState.PAUSED and not self._motion_idle.is_set()):
            # A quick tap after stop may arrive before its owner even wakes.
            # Never queue a delayed restart after the bounded command window.
            try:
                await asyncio.wait_for(self._motion_idle.wait(), timeout=1.)
            except asyncio.TimeoutError:
                await self.adapter.send_command_ack(command["message_id"], False, "motion_stop_pending")
                return
        if cmd_type == "pose_reset":
            await self.handle_pose_reset(command)
            return
        if cmd_type == "patrol_start":
            accepted, reason = await self.accept_start(command["data"])
        elif cmd_type == "patrol_stop":
            accepted, reason = await self.accept_stop(command["data"])
        elif cmd_type in ("patrol_resume", "patrol_return"):
            # Keep the pause latched during an in-flight send. No waiter may
            # start a new goal if the websocket disconnects during this ACK.
            accepted, reason = self._can_leave_pause(command["data"], returning=cmd_type == "patrol_return")
        else:
            accepted, reason = False, "unsupported_command"
        try:
            await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        except Exception:
            if accepted and cmd_type == "patrol_start":
                self._clear_patrol(RobotState.IDLE)
            # A failed pause ACK must never implicitly resume the patrol.
            raise
        if accepted and cmd_type in ("patrol_resume", "patrol_return"):
            action = self.accept_resume if cmd_type == "patrol_resume" else self.accept_return
            accepted, reason = await action(command["data"])
            if not accepted:
                logger.error("pause_release_blocked_after_ack reason=%s", reason)
        logger.info(
            "command_processed type=%s message_id=%s accepted=%s reason=%s",
            cmd_type,
            command["message_id"],
            accepted,
            reason,
        )
        if accepted and cmd_type == "patrol_start":
            self.patrol_task = asyncio.create_task(self.run_patrol(), name=f"patrol:{self.patrol_id}")
            self.patrol_task.add_done_callback(self._patrol_done)

    def _patrol_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(
                "Patrol task failed; client remains running",
                exc_info=(type(error), error, error.__traceback__),
            )
            self.state = RobotState.ERROR

    async def accept_start(self, data: JsonObject) -> tuple[bool, str | None]:
        if self.shutdown_requested:
            return False, "shutting_down"
        if (self.state != RobotState.IDLE or not self._motion_idle.is_set()
                or self.patrol_task is not None and not self.patrol_task.done()):
            return False, "already_working"
        if self._arm_fault:
            return False, "arm_inspection_required"
        if (self.unconfirmed_deposits or getattr(self.bin_sorter, "unverified_sides", None)
                or self._pending_release_sides() == {"left", "right"}):
            return False, "bin_inspection_required"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.motion_ready():
            return False, "map_pose_lidar_or_battery_not_ready"
        try:
            patrol_id = data["patrol_id"]
            home = data["home"]
            points = data["points"]
            if type(patrol_id) is not int or patrol_id <= 0 or not isinstance(points, list):
                raise ValueError
            for point in [home, *points]:
                if not all(math.isfinite(float(point[key])) for key in ("x", "y")):
                    raise ValueError
            if len({point["seq"] for point in points}) != len(points):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return False, "invalid_patrol_route"

        self.patrol_id = patrol_id
        self._front_candidate = None
        self._return_pending = self._stowed_awaiting_travel = False
        self.home = home
        self.points = sorted(points, key=lambda point: point["seq"])
        self.stop_reason = "patrol_stop"
        self.last_motion_pose = getattr(self.inputs, "position", None)
        self.stop_event.clear()
        self.pause_event.clear()
        self.pause_reason = None
        self.paused_from = None
        self.pause_action = None
        self.user_pause_event.clear()
        self.user_resume_event.set()
        self.handled_tracks.clear()
        self.track_cooldowns.clear()
        self.pending_tracks.clear()
        self.active_track_id = None
        self.detour_used_m = 0.0
        self.last_image_attempt = None
        self.previous_track_frames.clear()
        reset_trail = getattr(self.inputs, "reset_trail", None)
        if callable(reset_trail):
            reset_trail(patrol_id)
        self.state = RobotState.PATROLLING
        self.set_phase("patrolling", "순찰 시작")
        logger.info("Patrol accepted: %s waypoint_collection=%s", patrol_id, self.waypoint_collection)
        return True, None

    async def accept_stop(self, data: JsonObject) -> tuple[bool, str | None]:
        """Pause the active patrol in place (server transitions working/returning -> paused)."""
        if self.shutdown_requested:
            return False, "shutting_down"
        if (self.state == RobotState.PAUSED and self.patrol_id is not None
                and data.get("patrol_id") == self.patrol_id and self.user_pause_event.is_set()):
            return True, None  # Repeated request after a lost ACK.
        if self.state not in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING):
            return False, "not_working"
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        self._return_pending = False
        self.paused_from = (
            RobotState.RETURNING if self.state == RobotState.RETURNING else RobotState.PATROLLING
        )
        self.state = RobotState.PAUSED
        self.pause_action = "pause"
        self.user_resume_event.clear()
        self.user_pause_event.set()
        logger.info("patrol_paused patrol_id=%s from=%s", self.patrol_id, self.paused_from.value)
        return True, None

    def _can_leave_pause(self, data: JsonObject, *, returning: bool) -> tuple[bool, str | None]:
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.PAUSED or self.pause_action != "pause":
            return False, "not_paused"
        if not self._motion_idle.is_set():
            return False, "motion_stop_pending"
        if self._arm_fault or (returning and self._travel_pose_required
                               and not self._stowed_awaiting_travel):
            return False, "arm_inspection_required"
        if returning and self._travel_pose_required and (
                self.stop_requested or self.pause_event.is_set()
                or getattr(self.pick_executor, "arm_motion_unresolved", False) is True):
            return False, "arm_inspection_required"
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.ready():
            return False, "map_pose_lidar_or_battery_not_ready" if returning else "localization_failed"
        block = self.inputs.motion_block_reason()
        going_home = returning or self.paused_from == RobotState.RETURNING
        if block is not None and not (block == "low_battery" and going_home):
            return False, "map_pose_lidar_or_battery_not_ready"
        return True, None

    async def accept_resume(self, data: JsonObject) -> tuple[bool, str | None]:
        accepted, reason = self._can_leave_pause(data, returning=False)
        if not accepted:
            return False, reason
        self.state = self.paused_from or RobotState.PATROLLING
        self.paused_from = None
        self.pause_action = None
        self.user_pause_event.clear()
        self.user_resume_event.set()
        logger.info("patrol_resumed patrol_id=%s state=%s", self.patrol_id, self.state.value)
        return True, None

    async def accept_return(self, data: JsonObject) -> tuple[bool, str | None]:
        accepted, reason = self._can_leave_pause(data, returning=True)
        if not accepted:
            return False, reason
        if self._travel_pose_required:
            # Only the patrol coroutine may finish the pose change. Setting
            # stop_event here would interrupt that very operation.
            self._return_pending = True
            self.state = self.paused_from or RobotState.PATROLLING
            self.paused_from = None
            self.pause_action = None
            self.set_phase("returning", "수납 완료 · 주행 자세 복구 후 복귀")
            self.user_pause_event.clear()
            self.user_resume_event.set()
            logger.info("return_pending_after_deposit patrol_id=%s", self.patrol_id)
            return True, None
        self._start_manual_return()
        return True, None

    def _start_manual_return(self) -> None:
        self._require_travel_pose()
        self.state = RobotState.RETURNING
        self.set_phase("returning", "사용자 복귀 명령")
        self.paused_from = None
        self.pause_action = "return"
        self.stop_reason = "patrol_stop"
        self.stop_event.set()
        self.user_pause_event.clear()
        self.user_resume_event.set()
        logger.info("patrol_return_requested patrol_id=%s", self.patrol_id)

    async def handle_pose_reset(self, command: JsonObject) -> None:
        """Publish /initialpose, wait for AMCL convergence, ACK first, then clear to IDLE."""
        data = command["data"]
        accepted = False
        reason: str | None = None
        if self.shutdown_requested:
            reason = "shutting_down"
        elif (self.state in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING)
              or not self._motion_idle.is_set()):
            reason = "moving"
        else:
            try:
                pos = data["position"]
                vals = []
                for k in ("x", "y", "yaw"):
                    v = pos[k]
                    if isinstance(v, bool):
                        raise ValueError
                    fv = float(v)
                    if not math.isfinite(fv):
                        raise ValueError
                    vals.append(fv)
                x, y, yaw = vals
            except (KeyError, TypeError, ValueError):
                reason = "invalid_pose"
            else:
                if self.navigator is not None and getattr(self.navigator, "moving", False):
                    await self.navigator.cancel()
                    wait_end = time.monotonic() + 1.0
                    while getattr(self.navigator, "moving", False) and time.monotonic() < wait_end:
                        await asyncio.sleep(0.05)
                    if getattr(self.navigator, "moving", False):
                        reason = "moving"
                set_initial_pose = getattr(self.inputs, "set_initial_pose", None) if self.inputs is not None else None
                if reason is None and not callable(set_initial_pose):
                    reason = "pose_reset_unavailable"
                if reason is None and self.inputs is not None and callable(set_initial_pose):
                    set_initial_pose(x, y, yaw)
                    await asyncio.sleep(min(0.2, self.pose_reset_wait_s))
                    deadline = time.monotonic() + self.pose_reset_wait_s
                    converged = False
                    while time.monotonic() < deadline:
                        if self.shutdown_requested:
                            reason = "shutting_down"
                            break
                        self.inputs.ready()
                        cur = self.inputs.position
                        if cur is not None and math.dist((cur["x"], cur["y"]), (x, y)) <= self.pose_reset_dist_m:
                            converged = True
                            break
                        await asyncio.sleep(0.1)
                    if reason is None:
                        if not converged:
                            reason = "localization_failed"
                        else:
                            if self.patrol_task is not None and not self.patrol_task.done():
                                self.pause_action = "reset"
                                self.user_pause_event.clear()
                                self.user_resume_event.set()
                                self.pause_event.set()
                                try:
                                    await asyncio.wait_for(asyncio.shield(self.patrol_task), 2.0)
                                except asyncio.TimeoutError:
                                    reason = "previous_patrol_pending"
                                    self.state = RobotState.ERROR
                                    logger.error("pose_reset_blocked previous_patrol_pending")
                            accepted = reason is None
        await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        logger.info(
            "command_processed type=pose_reset message_id=%s accepted=%s reason=%s",
            command["message_id"],
            accepted,
            reason,
        )
        if accepted:
            self._clear_patrol(RobotState.IDLE)

    # =========================================================================
    # Patrol loop & Nav2 movement wrappers
    # =========================================================================

    async def run_patrol(self) -> None:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        skipped = 0
        logger.info("patrol_started patrol_id=%s points=%s", self.patrol_id, len(self.points))
        try:
            logger.info("collection_mode waypoint_only=%s", self.waypoint_collection)
            if self.pick_executor is not None:
                await self._prepare_view(False)
            if self.inputs is not None and self.home is not None and self.patrol_id is not None:
                route = self.navigator.plan([(p["x"], p["y"]) for p in [*self.points, self.home]])
                self.inputs.latest_plan = (self.patrol_id, route)

            for point in self.points:
                if self.user_pause_event.is_set():
                    await self.user_resume_event.wait()
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if self.stop_requested:
                    break
                logger.info(
                    "waypoint_started patrol_id=%s seq=%s goal=(%s,%s)",
                    self.patrol_id,
                    point["seq"],
                    point["x"],
                    point["y"],
                )
                self.set_phase("patrolling", f"경유점 #{point['seq']} 이동 중")
                result = await self._visit_point(point)
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if self.direct_drop and self._held_material is not None:
                    if result == NavigationResult.SUCCEEDED:
                        self.queue_event(
                            "point_arrived",
                            {"patrol_id": self.patrol_id, "seq": point["seq"], "result": "arrived"},
                        )
                    logger.info(
                        "direct_drop_returning_home patrol_id=%s material=%s",
                        self.patrol_id,
                        self._held_material,
                    )
                    break
                if result == NavigationResult.FAILED and not self.stop_requested and not self.waypoint_collection:
                    logger.warning("waypoint_retry patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                    result = await self._visit_point(point)
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if self.stop_requested:
                    break
                if result == NavigationResult.CANCELED:
                    raise RuntimeError("Unexpected navigation cancellation")
                if result == NavigationResult.SUCCEEDED:
                    self.queue_event(
                        "point_arrived",
                        {"patrol_id": self.patrol_id, "seq": point["seq"], "result": "arrived"},
                    )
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

            if self.shutdown_requested or self.pause_action == "reset":
                return
            if self.stop_requested:
                await self.return_home("aborted" if self.stop_reason == "low_battery" else "stopped")
            elif self.points and skipped == len(self.points):
                # A skipped waypoint does not invalidate items already in the baskets.
                logger.warning("all_waypoints_skipped patrol_id=%s", self.patrol_id)
                await self.return_home("stopped")
            else:
                await self.return_home("completed")
        except Exception as error:
            logger.exception("Patrol stopped patrol_id=%s", self.patrol_id)
            if not self.shutdown_requested and self.pause_action != "reset" and self.state != RobotState.ERROR:
                code = "return_failed" if self.state == RobotState.RETURNING else "device_failure"
                await self._finish_stopped(code, str(error) or type(error).__name__)

    async def _approach_drop(self, dx: float, dy: float, turn: float = 0.) -> bool:
        """Translate once with Nav2. Require physical progress and a fresh stop before rescanning."""
        inputs = self.inputs
        step = math.hypot(dx, dy)
        self._require_travel_pose()
        reverse = dx < 0
        if not math.isfinite(turn) or abs(turn)>math.radians(30) or (reverse and turn):
            return False
        if reverse and (dy != 0 or not .05 <= step <= .10):
            return False
        forward_min = .07 if dy == 0 else .08
        if ((not reverse and not forward_min <= step <= .20) or self.stop_requested or self.navigation_inhibited
                or self.stop_reason == "low_battery" or self.pause_action is not None
                or inputs is None or self.navigator is None or not inputs.motion_ready()
                or not await inputs.wait_stopped()):
            return False
        pose = inputs.position
        before = getattr(inputs, "odom_position", None)
        cost = getattr(inputs, "global_costmap", None)
        if (pose is None or before is None
                or not callable(getattr(self.navigator, "approach_allowed", None))):
            return False
        before = before.copy()
        yaw = pose["yaw"]
        if not all(math.isfinite(p[k]) for p in (pose, before) for k in ("x", "y", "yaw")):
            return False
        vx, vy = dx*math.cos(yaw) - dy*math.sin(yaw), dx*math.sin(yaw) + dy*math.cos(yaw)
        path = [(pose["x"] + k*vx/10, pose["y"] + k*vy/10) for k in range(1, 11)]
        if cost is None or not inputs.is_fresh(cost.header.stamp):
            raw_check = getattr(inputs, "raw_drop_path_clear", None)
            if not callable(raw_check) or not raw_check(path):
                logger.warning("drop_approach_blocked stale_or_blocked_costmap")
                return False
        for x, y in path:
            goal = {"seq": -1, "x": x, "y": y}
            if not self._approach_allowed(goal, -1):
                return False
        self.set_phase("sorting_bins", "배출판 접근 후 위치 재측정")
        if reverse and not self.navigator.drop_reverse_clear(step):
            logger.warning("drop_reverse_blocked distance=%.3f", step)
            return False
        result = await self._align_for_sort(goal, shift_start=before, shift_yaw=math.remainder(yaw+turn,2*math.pi),
                                            reverse_m=step if reverse else 0.)
        if (result != NavigationResult.SUCCEEDED or not await inputs.wait_stopped()
                or self.stop_requested or self.navigation_inhibited or self.pause_action is not None
                or self.stop_reason == "low_battery" or not inputs.motion_ready()):
            return False
        after = inputs.odom_position
        if after is None:
            return False
        # Map and odometry can have different yaw origins.
        ax, ay = after["x"] - before["x"], after["y"] - before["y"]
        c, s = math.cos(before["yaw"]), math.sin(before["yaw"])
        error = math.hypot(ax*c + ay*s - dx, ay*c - ax*s - dy)
        angle = math.remainder(after["yaw"] - before["yaw"] - turn, 2*math.pi)
        logger.info("drop_approach_result step=%.3f error=%.3f yaw_error=%.3f", math.hypot(ax, ay), error, angle)
        if reverse:
            return (ax*c + ay*s <= -.04 and error <= .035 and abs(angle) <= math.radians(6))
        if not (.04 <= math.hypot(ax, ay) <= .25 and abs(angle) <= math.radians(15)):
            return False
        if error > .085:
            # A successful stop permits only a fresh observation, never a blind drop.
            progress = ((ax*c + ay*s)*dx + (ay*c - ax*s)*dy) / step
            if progress <= 0:
                return False
            logger.info("drop_approach_rescan error=%.3f progress=%.3f", error, progress)
        return True

    async def _align_for_sort(self, home: Waypoint, *, shift_start=None, shift_yaw=None, reverse_m=0.) -> NavigationResult:
        """Home alignment is a navigation goal too. Respect pauses while awaiting it."""
        if self.navigator is None or self.inputs is None:
            raise RuntimeError("home_alignment_unavailable")

        started = time.monotonic()

        def interrupted():
            if shift_start is not None:
                odom = self.inputs.odom_position
                if reverse_m and odom is not None:
                    dx = odom["x"] - shift_start["x"]
                    dy = odom["y"] - shift_start["y"]
                    angle = shift_start["yaw"]
                    progress = -dx*math.cos(angle) - dy*math.sin(angle)
                    if (not -.01 <= progress <= reverse_m+.035
                            or abs(dx*math.sin(angle)-dy*math.cos(angle)) > .025
                            or abs(math.remainder(odom["yaw"]-angle, 2*math.pi)) > math.radians(6)
                            or not self.navigator.drop_reverse_clear(max(0.,reverse_m-progress))):
                        return True
                if (self.stop_requested or self.navigation_inhibited or odom is None
                        or time.monotonic() - started > 12.
                        or not math.hypot(odom["x"] - shift_start["x"], odom["y"] - shift_start["y"]) <= .25):
                    return True
            return (self.shutdown_requested or self.pause_action is not None
                    or self.pause_event.is_set() or self.stop_reason == "low_battery"
                    or not self.inputs.motion_ready())

        if interrupted():
            raise RuntimeError("home_sort_interrupted")
        # Returning can terminate at a substitute point if the original
        # home cell is blocked. Do not drive back into it just to rotate.
        if not self._approach_allowed(home, -1):
            raise RuntimeError("home_alignment_blocked")
        async def dispatch():
            # A pause may have been accepted since the parent scheduled this goal.
            if interrupted():
                raise RuntimeError("home_sort_interrupted")
            if reverse_m:
                return await self.navigator.back_up_for_drop(reverse_m)
            yaw = self.home_sort_yaw if shift_start is None else shift_yaw
            return await self.navigator.go_to(home["x"], home["y"], yaw=yaw)

        task = asyncio.create_task(dispatch())
        try:
            while not task.done():
                if interrupted():
                    raise RuntimeError("home_sort_interrupted")
                await asyncio.wait({task}, timeout=.05)
            return task.result()
        finally:
            if not task.done():
                try:
                    await self._cancel_move(task, "home_alignment")
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    def _basket_counts(self):
        bins = getattr(self.bin_sorter, "bins", None)
        if isinstance(bins, dict):
            return tuple(len(bins.get(side, ())) for side in ("left", "right"))
        return (0, 0)

    def _pending_release_sides(self):
        pending = getattr(self.bin_sorter, "pending_releases", None)
        return pending if isinstance(pending, set) else set()

    def _sort_report(self, before, ran, failure, *, approach_stopped=False):
        """Only a verified bin removal counts. Never downgrade motion/unknown faults."""
        pending = self._pending_release_sides()
        if (self.shutdown_requested or self.stop_reason == "low_battery" or self._arm_fault
                or self.unconfirmed_deposits or getattr(self.bin_sorter, "unverified_sides", None)
                or getattr(self.bin_sorter, "dry_run", False) or not (pending or (ran and any(before)))):
            return None
        after = self._basket_counts()
        dropped = tuple(a-b for a,b in zip(before, after))
        if failure:
            # These results occur outside a loaded arm move. Only report a partial
            # finish when the sorter has restored travel pose and the base is ready.
            if (ran and failure in STOPPED_APPROACH_RESULTS
                    and any(after) and min(dropped) >= 0 and not self.navigation_inhibited
                    and self.pause_action is None and self.inputs is not None and self.inputs.motion_ready()
                    and not self._travel_pose_required and not getattr(self.bin_sorter, "_motion_fault", False)
                    and not getattr(self.bin_sorter, "_drop_active", False)
                    and approach_stopped):
                logger.warning("sort_incomplete_after_stop cause=%s remaining=%s", failure, after)
                return "sort_partial", (f"순찰 #{self.patrol_id} · 배출 미완료 · 왼쪽 {after[0]}개 "
                                        f"오른쪽 {after[1]}개 남음" + (" · 수납 확인 필요" if pending else ""))
            observations = {f"{side}:{kind}" for side in ("left", "right")
                            for kind in ("marker_unconfirmed", "grasp_unconfirmed", "drop_too_close", "drop_clearance", "drop_pose_unconfirmed")}
            reasons = set(failure.split(","))
            if not ran or not reasons <= observations or min(dropped) < 0:
                return None
            if not any(dropped):
                # No item left the basket. Only a completed scan or empty sweep
                # can end normally here. An unavailable IK service is still a fault.
                issues = {"marker_unconfirmed": "마커 미확인", "grasp_unconfirmed": "집기 미확인",
                          "drop_too_close": "배출 거리 부족", "drop_clearance": "배출 자세 미확보"}
                remaining = []
                for side, label, count in zip(("left", "right"), ("왼쪽", "오른쪽"), after):
                    for kind, message in issues.items():
                        if count and f"{side}:{kind}" in reasons:
                            remaining.append(f"{label} {count}개 {message}")
                if (len(remaining) != len(reasons) or self.navigation_inhibited
                        or self.pause_action is not None or self.inputs is None
                        or not self.inputs.motion_ready()
                        or getattr(self.bin_sorter, "_motion_fault", False)):
                    return None
                detail = f"순찰 #{self.patrol_id} · 배출 미완료 · " + " · ".join(remaining)
                logger.warning("home_bin_incomplete %s cause=%s", detail, failure)
                return "sort_partial", detail
            if not any(after) and not pending:
                return None
        unchecked = [name for side, name, n in zip(("left","right"), ("왼쪽","오른쪽"), after)
                     if side in pending or n]
        detail = f"순찰 #{self.patrol_id} · 왼쪽 {dropped[0]}개 · 오른쪽 {dropped[1]}개 배출 동작 완료"
        if unchecked:
            detail += " · " + "/".join(unchecked) + " 확인 필요"
            logger.warning("home_bin_partial %s cause=%s", detail, failure)
        return ("sort_partial" if unchecked else "sort_verified", detail)

    async def return_home(self, end_result: EndResult) -> None:
        # The marker is easiest to read from afar, before the held item covers it.
        watching = self.direct_drop and self._held_material is not None and self.bin_sorter is not None
        if watching:
            self.bin_sorter.start_marker_watch(self._held_material)
        try:
            await self._return_home(end_result)
        finally:
            if watching:
                self.bin_sorter.stop_marker_watch()

    async def _return_home(self, end_result: EndResult) -> None:
        if self.shutdown_requested or self.pause_action == "reset":
            return
        self._require_travel_pose()
        if self.state != RobotState.PAUSED:
            self.state = RobotState.RETURNING
        self.set_phase("returning", "홈 복귀 중" if end_result == "completed" else f"복귀 중 ({end_result})")
        allow_return_collection = end_result == "completed" and not self.stop_requested and not self.waypoint_collection
        logger.info(
            "return_started patrol_id=%s result=%s collection_allowed=%s",
            self.patrol_id,
            end_result,
            allow_return_collection,
        )
        if self.home is None or self.navigator is None:
            raise RuntimeError("No home point")
        home: Waypoint = {"seq": -1, "x": self.home["x"], "y": self.home["y"]}
        manual_return = False
        failures = 0
        while failures < 2 and not self.shutdown_requested and self.pause_action != "reset":
            result, target = await self._move_until_target(
                home,
                allow_collection=(allow_return_collection and not self.stop_requested
                                  and (end_result == "completed" or manual_return)),
                returning=True,
            )
            if self.shutdown_requested or self.pause_action == "reset":
                return
            if self.pause_action == "return":
                # The explicit return ends waypoint traversal. Consume that stop
                # once, before the home leg, so later stops still interrupt picks.
                manual_return = (self.state == RobotState.RETURNING
                                 and self.stop_reason == "patrol_stop" and self.stop_requested
                                 and not self.navigation_inhibited and not self._arm_fault)
                if manual_return:
                    self.stop_event.clear()
                    allow_return_collection = not self.waypoint_collection
                    logger.info("manual_return_home patrol_id=%s collection_allowed=%s",
                                self.patrol_id, allow_return_collection)
                self.pause_action = None
                end_result = "stopped"
                continue
            if target is not None:
                if not self.stop_requested and not self.user_pause_event.is_set():
                    await self._approach_and_pick(target, home)
                    await self._collect_pending_targets(home)
                    logger.info("return_resumed patrol_id=%s", self.patrol_id)
                continue
            if result == NavigationResult.CANCELED:
                await self._finish_stopped("return_failed", "Home navigation canceled")
                return
            if result == NavigationResult.SUCCEEDED:
                if self.stop_requested:
                    end_result = "aborted" if self.stop_reason == "low_battery" else "stopped"
                sort_failure = None
                before = self._basket_counts()
                sort_ran = False
                approach_stopped = False
                if (
                    end_result in ("completed", "stopped")
                    and self.stop_reason != "low_battery"
                    and not self.shutdown_requested
                    and self.bin_sorter is not None
                    and (
                        self._held_material is not None
                        if self.direct_drop
                        else self.bin_sorter.has_items()
                        and (not self._pending_release_sides() or self.bin_sorter.sortable_sides())
                    )
                ):
                    self.set_phase("sorting_bins", "홈 도착 · ArUco 방향 정렬 및 분리배출 중")
                    try:
                        lidar = (getattr(self.inputs, "lidar_block_reason", self.inputs.motion_block_reason)
                                 if self.inputs is not None else lambda: None)
                        if lidar() in LIDAR_FAULTS:
                            if not await self.inputs.wait_stopped():
                                raise RuntimeError("home_stop_unconfirmed")
                            self._require_travel_pose()
                            wait_sort = getattr(self.bin_sorter, "wait_sort_ready", None)
                            if not callable(wait_sort) or not await wait_sort():
                                raise RuntimeError("home_lidar_recovery_unconfirmed")
                        if self.home_sort_yaw is not None and self.navigator is not None:
                            align_res = await self._motion_operation(self._align_for_sort(home))
                            logger.info(
                                "home_bin_sort_align patrol_id=%s yaw=%.3f result=%s",
                                self.patrol_id,
                                self.home_sort_yaw,
                                align_res.value,
                            )
                            if (align_res == NavigationResult.FAILED and not self.stop_requested
                                    and not self.navigation_inhibited and self.pause_action is None
                                    and self.inputs is not None and await self.inputs.wait_stopped()
                                    and self.inputs.motion_ready()):
                                # Retry only a terminal failure, never an outstanding goal.
                                await asyncio.sleep(.25)
                                if not self.stop_requested and not self.navigation_inhibited:
                                    self._require_travel_pose()
                                    align_res = await self._motion_operation(self._align_for_sort(home))
                            if align_res != NavigationResult.SUCCEEDED:
                                raise RuntimeError("home_alignment_failed")
                        if self.inputs is None or not await self.inputs.wait_stopped():
                            raise RuntimeError("home_stop_unconfirmed")
                        if (self.shutdown_requested or self.stop_reason == "low_battery"
                                or self.pause_action is not None):
                            raise RuntimeError("home_sort_interrupted")
                        if not self.inputs.motion_ready():
                            wait_sort = getattr(self.bin_sorter, "wait_sort_ready", None)
                            if (lidar() not in LIDAR_FAULTS
                                    or not callable(wait_sort) or not await wait_sort()
                                    or not self.inputs.motion_ready()):
                                raise RuntimeError("home_sort_interrupted")
                        if self.direct_drop:
                            direct_fn = getattr(self.bin_sorter, "direct_drop_front", None)
                            if not callable(direct_fn):
                                raise RuntimeError("direct_drop_front_unavailable")
                            use_approach = (not self.stop_requested
                                            and (end_result in ("completed", "stopped") or manual_return))
                            operation = direct_fn(
                                self._held_material,
                                reposition=self._approach_drop if use_approach else None,
                            )
                        else:
                            assisted = getattr(self.bin_sorter, "empty_with_approach", None)
                            use_approach = (callable(assisted) and not self.stop_requested
                                            and (end_result in ("completed", "stopped") or manual_return))
                            operation = (assisted(self._approach_drop) if use_approach
                                         else self.bin_sorter.empty_at_home())
                        sort_ok, sort_reason = await self._motion_operation(operation)
                        sort_ran = True
                        if sort_ok and self.direct_drop:
                            self._held_material = None
                        if getattr(self.bin_sorter, "_motion_fault", False) is True:
                            self._arm_fault = True
                        logger.info(
                            "home_bin_sort_finished patrol_id=%s ok=%s reason=%s",
                            self.patrol_id,
                            sort_ok,
                            sort_reason,
                        )
                        if not sort_ok:
                            sort_failure = sort_reason or "sort_unconfirmed"
                            if sort_failure in STOPPED_APPROACH_RESULTS and not self._arm_fault:
                                approach_stopped = bool(await self.inputs.wait_stopped())
                    except Exception as error:
                        if getattr(self.bin_sorter, "_motion_fault", False) is True or str(error) == "travel_pose_unconfirmed":
                            self._arm_fault = True
                        sort_failure = str(error) or type(error).__name__
                        logger.exception("home_bin_sort_failed patrol_id=%s", self.patrol_id)
                report = self._sort_report(before, sort_ran, sort_failure, approach_stopped=approach_stopped)
                check = getattr(self.bin_sorter, "last_drop_check", None)
                if report and report[0] == "sort_verified" and self.direct_drop and check in DROP_CHECK_TEXT:
                    # An unseen item is reported for inspection, not as a failed patrol.
                    if check == "missed":
                        end_result = "stopped"
                    report = ("sort_verified" if check == "confirmed" else "sort_partial",
                              f"순찰 #{self.patrol_id} · {DROP_CHECK_TEXT[check]}")
                elif report and report[0] == "sort_partial":
                    end_result = "stopped"
                if end_result in ("completed", "stopped") and (sort_failure or self.unconfirmed_deposits) and not report:
                    # A stopped error closes the task as aborted on the server. Never send
                    # a second, conflicting patrol_end or claim an unverified drop.
                    detail = f"home_bin_incomplete sort={sort_failure} check={self.unconfirmed_deposits}"
                    logger.error("%s patrol_id=%s", detail, self.patrol_id)
                    await self._finish_stopped("device_failure", detail)
                    return
                if self.event_tail is not None:
                    await self.event_tail
                await self.adapter.send_event("patrol_end", {"patrol_id": self.patrol_id, "result": end_result})
                self.event_tail = None
                self._clear_patrol(RobotState.IDLE)
                if report:
                    self.set_phase(*report)
                logger.info("Patrol ended: %s", end_result)
                return
            failures += 1
        if self.shutdown_requested or self.pause_action == "reset":
            return
        await self._finish_stopped("return_failed", "Navigation to home failed twice")

    async def _finish_stopped(self, code: str, detail: str) -> None:
        self.state = RobotState.ERROR
        if self.event_tail is not None:
            try:
                await self.event_tail
            except Exception:
                logger.exception("Earlier patrol event failed before terminal error")
        await self._report_error(code, detail, action="stopped")
        self._clear_patrol(RobotState.ERROR)

    async def _visit_point(self, point: Waypoint) -> NavigationResult:
        while not self.stop_requested and self.pause_action != "reset":
            result, target = await self._move_until_target(point)
            if self.stop_requested or self.pause_action == "reset":
                return result
            if target is None and result == NavigationResult.SUCCEEDED:
                if self.waypoint_collection:
                    if self.inputs is None or not await self.inputs.wait_stopped():
                        raise RuntimeError("navigation_stop_unconfirmed")
                    self.set_phase("observing", "순찰점 정지 후 수거 대상 확인")
                    self._begin_observation()
                    deadline = time.monotonic() + self.waypoint_observe_s
                    while time.monotonic() < deadline:
                        if self.stop_requested or self.shutdown_requested or self.pause_action == "reset":
                            return NavigationResult.CANCELED
                        if self.pause_event.is_set() or self.user_pause_event.is_set():
                            break
                        await asyncio.sleep(.05)
                    if self.stop_requested or self.shutdown_requested or self.pause_action == "reset":
                        return NavigationResult.CANCELED
                    if self.user_pause_event.is_set() or self.pause_event.is_set():
                        continue
                    if not self.inputs.motion_ready():
                        raise RuntimeError("waypoint_motion_not_ready")
                target = self._select_target(point)
                if target is None and self.enable_2d_candidate:
                    target = self._select_image_candidate()
            if target is None:
                return result
            await self._approach_and_pick(target, point)
            if self.direct_drop and self._held_material is not None:
                self.pending_tracks.clear()
                return result
            if self.waypoint_collection:
                # This route already reached its patrol point. Limit it to one object
                # (including its bounded retries), not a chain of neighbor detours.
                self.pending_tracks.clear()
                if self.user_pause_event.is_set():
                    await self.user_resume_event.wait()
                if self.stop_requested or self.shutdown_requested or self.pause_action == "reset":
                    return NavigationResult.CANCELED
                return NavigationResult.SUCCEEDED
            await self._collect_pending_targets(point)
            if self.user_pause_event.is_set():
                await self.user_resume_event.wait()
            if self.stop_requested or self.pause_action == "reset":
                return NavigationResult.CANCELED
            logger.info("waypoint_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
        return NavigationResult.CANCELED

    async def _cancel_move(self, move_task: asyncio.Task[NavigationResult], reason: str) -> NavigationResult:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        started = time.monotonic()
        # One bounded result window belongs to this move owner, including cleanup.
        # A repeated cancel must not renew the deadline or submit another goal.
        deadline = getattr(move_task, "_jubjub_cancel_deadline", None)
        if getattr(move_task, "_jubjub_cancel_expired", False) is True and not move_task.done():
            raise RuntimeError("navigation_terminal_result_timeout")
        if deadline is None:
            deadline = started + CANCEL_RESULT_HARD_WAIT_S
            move_task._jubjub_cancel_deadline = deadline
        def warn_pending():
            monitor = getattr(self.inputs, "stop_monitor", None)
            commanded = monitor is not None and monitor.last_drive_command >= started
            logger.error("navigation_cancel_delayed reason=%s drive_after_request=%s", reason, commanded)
            self.set_phase("stopping", "주행 취소 지연 · 차체 정지 확인 필요")

        timer = asyncio.get_running_loop().call_later(2., warn_pending)
        try:
            if not move_task.done():
                if deadline <= started:
                    raise RuntimeError("navigation_terminal_result_timeout")
                if getattr(move_task, "_jubjub_cancel_requested", False) is not True:
                    logger.info("move_cancel_requested patrol_id=%s reason=%s", self.patrol_id, reason)
                    await self.navigator.cancel()
                    move_task._jubjub_cancel_requested = True
            try:
                result = await asyncio.wait_for(
                    asyncio.shield(move_task), timeout=min(CANCEL_RESULT_SOFT_WAIT_S, max(.01, deadline-started)))
            except asyncio.TimeoutError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                # A terminal status alone is not a result or physical-stop proof.
                # Only retain the existing owner longer after fresh stationary odometry.
                if self.inputs is None:
                    raise RuntimeError("navigation_stop_unconfirmed")
                try:
                    stopped = await asyncio.wait_for(self.inputs.wait_stopped(), timeout=min(3., remaining))
                except asyncio.TimeoutError as error:
                    raise RuntimeError("navigation_stop_unconfirmed") from error
                if not stopped:
                    raise RuntimeError("navigation_stop_unconfirmed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                logger.warning("navigation_result_grace reason=%s elapsed_s=%.3f remaining_s=%.3f owner_retained=True",
                               reason, time.monotonic()-started, remaining)
                self.set_phase("stopping", "차체 정지 확인 · 주행 결과 응답 대기")
                result = await asyncio.wait_for(asyncio.shield(move_task), timeout=remaining)
        except asyncio.TimeoutError as error:
            move_task._jubjub_cancel_expired = True
            raise RuntimeError("navigation_terminal_result_timeout") from error
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        if self.inputs is None or not await self.inputs.wait_stopped():
            raise RuntimeError("navigation_stop_unconfirmed")
        logger.info("navigation_stop_verified reason=%s result=%s terminal_s=%.3f stopped_s=%.3f",
                    reason, result.value, elapsed, time.monotonic() - started)
        self._collection_reobserve_required = reason == "collection" and elapsed >= 2.0
        if self._collection_reobserve_required:
            logger.warning("collection_cancel_reobserve terminal_s=%.3f result=%s", elapsed, result.value)
        return result

    async def _move_until_target(
        self,
        point: Waypoint,
        *,
        allow_collection: bool = True,
        yaw: float | None = None,
        returning: bool = False,
        tracked: MapTrack | None = None,
    ) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        while not self.shutdown_requested and self.pause_action != "reset" and (returning or not self.stop_requested):
            if self.user_pause_event.is_set():
                logger.info("patrol_waiting_user_resume patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                await self.user_resume_event.wait()
            if self.shutdown_requested or self.pause_action == "reset":
                return NavigationResult.CANCELED, None
            if self.pause_action == "return":
                if returning:
                    return NavigationResult.PAUSED, None
                return NavigationResult.CANCELED, None
            inputs = self.inputs
            reason = inputs.motion_block_reason() if inputs is not None and not inputs.motion_ready() else None
            if reason is None and (returning or self.patrol_id is not None):
                if inputs is None:
                    reason = "pose_or_battery_unavailable"
                elif self.navigator is None or not self.navigator.ready():
                    reason = "navigation_not_ready"
            self.check_motion(reason, driving=True)
            if not returning and self.stop_requested:
                return NavigationResult.CANCELED, None
            if reason is not None and not self.pause_event.is_set():
                raise RuntimeError(f"Motion blocked: {reason}")
            if self.pause_event.is_set():
                remaining = self.pause_deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"{self.pause_reason} exceeded {self.policy.recovery_timeout_s:g}s recovery wait"
                    )
                if reason is not None:
                    await asyncio.sleep(min(0.1, remaining))
                    continue
                self.pause_reason = None
                self.pause_event.clear()
                logger.info("motion_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                if tracked is not None:
                    fresh = await self._observe_target(tracked, timeout=REOBSERVE_CANCEL_TIMEOUT_S, required_count=1)
                    if fresh is None:
                        return NavigationResult.FAILED, None
                    if yaw is None:
                        dist = self._distance_to(fresh)
                        pose = self.inputs.position
                        if dist is None or pose is None:
                            return NavigationResult.FAILED, None
                        if dist <= self.pick_distance_m:
                            return NavigationResult.SUCCEEDED, None
                        point = self._approach_point(point["seq"], pose, fresh)
                    else:
                        point = {
                            **point,
                            "x": point["x"] + fresh["x"] - tracked["x"],
                            "y": point["y"] + fresh["y"] - tracked["y"],
                        }
                        yaw = math.atan2(fresh["y"] - point["y"], fresh["x"] - point["x"])
                    tracked = fresh
            # Refresh the occupancy check after arm stow, pauses and relocalization.
            if tracked is not None and not self._approach_allowed(point, tracked["track_id"]):
                return NavigationResult.FAILED, None
            self._approach_reference = tracked
            try:
                result, candidate = await self._move_once(point, allow_collection, yaw, returning)
            finally:
                self._approach_reference = None
            if self.user_pause_event.is_set():
                # Terminal success can arrive in the same turn as a stop. Do not
                # report arrival, select a target or begin sorting while paused.
                await self.user_resume_event.wait()
                if self.shutdown_requested or self.pause_action == "reset":
                    return NavigationResult.CANCELED, None
                if self.pause_action == "return":
                    return (NavigationResult.PAUSED if returning else NavigationResult.CANCELED), None
                if candidate is not None:
                    continue  # stale target after an operator pause
            if result != NavigationResult.PAUSED:
                return result, candidate
        return NavigationResult.CANCELED, None

    async def _move_once(
        self,
        point: Waypoint,
        allow_collection: bool,
        yaw: float | None,
        returning: bool,
    ) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if self.shutdown_requested or self.pause_action == "reset" or (self.stop_requested and not returning):
            return NavigationResult.CANCELED, None
        self._require_travel_pose()
        return await self._motion_operation(self._own_move(point, allow_collection, yaw, returning))

    async def _wait_for_convergence(self, anchor):
        # No map pose publication. Only allow a stable, independently recovered TF.
        from .navigation_geometry import predict_pose, pose_error
        node = self.inputs
        after = node.get_clock().now().nanoseconds
        deadline = time.monotonic()+3.
        since = None
        while time.monotonic() < deadline and not self.navigation_inhibited:
            await asyncio.sleep(.08)
            sample = node.paired_pose()
            if (sample is None or sample[0] <= after or sample[0]-anchor[0] > 8_000_000_000
                    or node.navigation_snapshot(after) is None or self.navigation_inhibited):
                since = None
                continue
            d, a = pose_error(predict_pose(anchor, sample[2]), sample[1])
            if d > .12 or a > math.radians(8):
                since = None
            elif since is None:
                since = sample[0]
            elif sample[0]-since >= 250_000_000:
                return await node.wait_stopped() and not self.navigation_inhibited and node.motion_ready()
        return False

    async def _own_move(self, point, allow_collection, yaw, returning):
        async def dispatch():
            if self.shutdown_requested or self.pause_action == "reset" or (self.stop_requested and not returning):
                return NavigationResult.CANCELED
            if self.user_pause_event.is_set() or self.pause_event.is_set():
                return NavigationResult.PAUSED
            if allow_collection or returning:
                return await self.navigator.go_patrol(point["x"], point["y"])
            return await self.navigator.go_to(point["x"], point["y"], yaw)

        from .navigation_geometry import jump_anchor
        sample_pose = getattr(self.inputs, "paired_pose", None)
        monitor = callable(sample_pose) and (allow_collection or returning)
        history = deque(maxlen=128)
        check_at = 0.
        move_task = asyncio.create_task(dispatch(), name=f"move:{self.patrol_id}:{point['seq']}")
        controls = [
            asyncio.create_task(self.pause_event.wait(), name="pause_wait"),
            asyncio.create_task(self.user_pause_event.wait(), name="user_pause_wait"),
        ]
        if not returning:
            controls.append(asyncio.create_task(self.stop_event.wait(), name="stop_wait"))
        try:
            while True:
                tracks_task = (
                    asyncio.create_task(self.perception_updated.wait(), name="perception_wait")
                    if allow_collection and not self.waypoint_collection
                    else None
                )
                try:
                    waiters: set[asyncio.Task] = {move_task, *controls}
                    if tracks_task is not None:
                        waiters.add(tracks_task)
                    done, _ = await asyncio.wait(waiters, timeout=.1 if monitor else None, return_when=asyncio.FIRST_COMPLETED)
                    if self.shutdown_requested or self.pause_action == "reset" or (self.stop_requested and not returning):
                        return await self._cancel_move(move_task, self.stop_reason), None
                    if self.user_pause_event.is_set():
                        final = await self._cancel_move(move_task, "patrol_stop_pause")
                        if final != NavigationResult.SUCCEEDED:
                            return NavigationResult.PAUSED, None
                        return final, None
                    if self.pause_event.is_set():
                        final = await self._cancel_move(move_task, self.pause_reason or "pause")
                        if final != NavigationResult.SUCCEEDED:
                            return NavigationResult.PAUSED, None
                        return final, None
                    if monitor and (time.monotonic() >= check_at or move_task in done):
                        check_at = time.monotonic()+.08
                        sample = sample_pose()
                        anchor = jump_anchor(history, sample) if sample is not None else None
                        if anchor is not None:
                            logger.warning("pose_jump_detected anchor=%s sample=%s", anchor, sample)
                            await self._cancel_move(move_task, "pose_jump")
                            if self.navigation_inhibited:
                                return NavigationResult.PAUSED, None
                            if getattr(self, "_corridor_recovery_id", None) == self.patrol_id:
                                raise RuntimeError("corridor_jump_repeated")
                            self._corridor_recovery_id = self.patrol_id
                            self.set_phase("stopping", "위치 오차 감지 · 정차 후 재확인")
                            if not await self._wait_for_convergence(anchor):
                                if self.navigation_inhibited:
                                    return NavigationResult.PAUSED, None
                                raise RuntimeError("corridor_localization_unconfirmed")
                            self.pending_tracks.clear()
                            self._begin_observation()
                            self.set_phase("returning" if returning else "patrolling", "위치 안정화 · 경로 재계산")
                            return NavigationResult.PAUSED, None
                    if not done:
                        continue
                    if move_task in done:
                        if (
                            move_task.result() == NavigationResult.FAILED
                            and self.inputs is not None
                            and not self.inputs.motion_ready()
                        ):
                            reason = self.inputs.motion_block_reason()
                            if reason in PAUSABLE_MOTION_FAULTS:
                                self.request_pause(reason)
                                return NavigationResult.PAUSED, None
                        return move_task.result(), None
                    self.perception_updated.clear()
                    # Until Nav2 replies we cannot cancel a specific goal for
                    # collection. Wait for another frame, never queue the old
                    # target. Stop/pause/shutdown above still take priority.
                    if getattr(self.navigator, "awaiting_acceptance", False) is True:
                        continue
                    target = self._select_target(point)
                    if target is None and self.enable_2d_candidate:
                        target = self._select_image_candidate()
                    if target is None:
                        continue
                    result = await self._cancel_move(move_task, "collection")
                    if self.user_pause_event.is_set() or self.pause_event.is_set():
                        return NavigationResult.PAUSED, None
                    if (result == NavigationResult.CANCELED and not self.stop_requested
                            and self.pause_action is None and not self.shutdown_requested):
                        if getattr(self, "_collection_reobserve_required", False):
                            # #366: late terminal cancellation still ended at a verified
                            # physical stop. Discard every pre-stop camera observation.
                            self._begin_observation()
                            if self.inputs is None or not self.inputs.motion_ready():
                                return NavigationResult.PAUSED, None
                            self.set_phase("confirming", "주행 정지 확인 완료 · 쓰레기 위치 재확인")
                            if "stamp" in target:
                                # Image-only candidates have no stable world reference.
                                # Resume scanning instead of reusing an old image box.
                                fresh = None
                            else:
                                fresh = await self._observe_target(target, timeout=self.confirm_timeout_s,
                                                                   required_count=2)
                            if (self.stop_requested or self.shutdown_requested
                                    or self.pause_action == "reset"):
                                return NavigationResult.CANCELED, None
                            if (self.pause_action is not None or self.user_pause_event.is_set()
                                    or self.pause_event.is_set() or not self.inputs.motion_ready()):
                                return NavigationResult.PAUSED, None
                            if fresh is None or self._is_excluded_target(fresh):
                                logger.info("collection_cancel_target_lost track=%s resume_patrol=True",
                                            target.get("track_id"))
                                return NavigationResult.PAUSED, None
                            logger.info("collection_cancel_target_reconfirmed old=%s fresh=%s",
                                        target.get("track_id"), fresh["track_id"])
                            return result, fresh
                        return result, target
                    return result, None
                finally:
                    if tracks_task is not None:
                        tracks_task.cancel()
                        await asyncio.gather(tracks_task, return_exceptions=True)
        finally:
            for task in controls:
                task.cancel()
            await asyncio.gather(*controls, return_exceptions=True)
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

    # =========================================================================
    # STAGE 1: Discover (_select_target)
    # =========================================================================

    def _collection_cost(self, target: MapTrack, point: Waypoint, pose: Pose, *, revisit: bool = False) -> float:
        """Charge only the detour to the base's standoff, never the arm's reach."""
        distance = self._distance_to(target)
        if not revisit and distance is not None and distance <= self.pick_distance_m:
            return 0.0
        here = (pose["x"], pose["y"])
        approach = self._approach_point(point["seq"], pose, target)
        via = (approach["x"], approach["y"])
        goal = (point["x"], point["y"])
        return max(0.0, math.dist(here, via) + math.dist(via, goal) - math.dist(here, goal))

    def _charge_approach(self, track_id: int, cost: float, before: Pose, succeeded: bool) -> None:
        # A rejected plan may have failed without moving. Cap failed attempts by
        # the out-and-back displacement, retaining the estimate if pose is lost.
        after = self.inputs.position if self.inputs is not None else None
        if not succeeded and after is not None:
            cost = min(cost, 2 * math.hypot(after["x"] - before["x"], after["y"] - before["y"]))
        self.detour_used_m += cost
        logger.info("approach_budget track_id=%s charged=%.3f used=%.3f limit=%.3f",
                    track_id, cost, self.detour_used_m, self.max_detour_m)

    def _can_store(self, material: str) -> bool:
        if self.direct_drop:
            return self._held_material is None and material in ("plastic", "can", "general", "glass")
        can_store = getattr(self.bin_sorter, "can_store", None)
        return not callable(can_store) or can_store(material) is not False

    def _is_excluded_target(self, track: MapTrack) -> bool:
        """Check each sighting before selection, revisit and close confirmation."""
        if not self._can_store(track["material"]) or track.get("near_marker_box"):
            return True
        if not 0.0 <= self._track_z(track) <= FLOOR_MAX_Z_M:
            return True
        if self.home is not None and self.home_exclusion_radius_m > 0:
            home_dist = math.hypot(track["x"] - self.home["x"], track["y"] - self.home["y"])
            if home_dist <= self.home_exclusion_radius_m:
                return True
        bbox = track.get("bbox")
        if bbox is not None and self.image_size is not None:
            if not self._box_in_view(bbox):
                return True
            img_w, img_h = self.image_size
            if img_w > 0 and img_h > 0:
                w = max(0, bbox[2] - bbox[0])
                h = max(0, bbox[3] - bbox[1])
                if w * h / (img_w * img_h) >= MAX_TARGET_BBOX_AREA_RATIO:
                    return True
                depth = track.get("depth_m", 0.0)
                if self.camera_focal_px and math.isfinite(depth) and depth > 0:
                    fx, fy = self.camera_focal_px
                    width_m, height_m = w * depth / fx, h * depth / fy
                    if width_m * height_m >= MAX_PROJECTED_AREA_M2 or (
                        self._track_z(track) >= ELEVATED_TARGET_Z_M
                        and min(width_m, height_m) >= ELEVATED_SHORT_EDGE_M
                    ):
                        return True
        return False

    def _select_target(self, point: Waypoint) -> MapTrack | None:
        """Select the CLOSEST stable 3D floor track within reach and detour budget."""
        inputs = self.inputs
        if (
            self.stop_requested
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or inputs is None
            or not inputs.ready()
            or inputs.position is None
            or inputs.jpeg is None
            or time.monotonic() - inputs.jpeg_received_at > 5
            or time.monotonic() - inputs.tracks_received_at > 5
        ):
            return None
        pose = inputs.position
        candidates: list[tuple[float, float, MapTrack]] = []
        for track in self.latest_tracks:
            tid = track["track_id"]
            if (
                not track["observed"]
                or not inputs.is_track_fresh(track["last_seen"])
                or tid in self.handled_tracks
                or self._is_in_cooldown(tid)
                or not self._observed_again(track)
                or track["material"] not in VALID_MATERIALS
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))
                or self._is_excluded_target(track)
            ):
                continue
            distance = self._distance_to(track)
            if distance is None:
                continue
            cost = self._collection_cost(track, point, pose)
            if distance <= self.max_target_distance_m and self.detour_used_m + cost <= self.max_detour_m:
                candidates.append((distance, cost, track))
        if not candidates:
            return None
        distance, cost, track = min(candidates, key=lambda item: (item[0], item[1], item[2]["track_id"]))
        self.pending_tracks.pop(track["track_id"], None)
        others = [item[2] for item in candidates if item[2]["track_id"] != track["track_id"]]
        if others:
            self._remember_pending_tracks(others)
        logger.info(
            "target_selected stage=1 patrol_id=%s seq=%s track_id=%s material=%s distance=%.3f detour=%.3f",
            self.patrol_id,
            point["seq"],
            track["track_id"],
            track["material"],
            distance,
            cost,
        )
        return track

    def _remember_pending_tracks(self, tracks: list[MapTrack]) -> None:
        """Cache unselected stable tracks seen alongside the active target."""
        now = time.monotonic()
        for tid in list(self.pending_tracks):
            _, saved_at = self.pending_tracks[tid]
            if tid in self.handled_tracks or now - saved_at > PENDING_TRACK_TTL_S:
                self.pending_tracks.pop(tid, None)
        for track in tracks:
            tid = track["track_id"]
            if tid not in self.handled_tracks:
                self.pending_tracks[tid] = (dict(track), now)
        while len(self.pending_tracks) > PENDING_TRACK_MAX_ITEMS:
            oldest_tid = min(self.pending_tracks, key=lambda k: self.pending_tracks[k][1])
            self.pending_tracks.pop(oldest_tid, None)

    def _cache_visible_neighbors(self, active: MapTrack) -> None:
        """Cache other stable floor tracks visible during Stage 2/3 approach & confirmation."""
        inputs = self.inputs
        if inputs is None or not inputs.ready() or inputs.position is None:
            return
        neighbors: list[MapTrack] = []
        for track in self.latest_tracks:
            tid = track["track_id"]
            if (
                tid == active["track_id"]
                or not track["observed"]
                or not inputs.is_track_fresh(track["last_seen"])
                or tid in self.handled_tracks
                or self._is_in_cooldown(tid)
                or not self._observed_again(track)
                or track["material"] not in VALID_MATERIALS
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))
                or self._is_excluded_target(track)
            ):
                continue
            if self._track_shift(track, active) <= CONFIRM_MATCH_TOLERANCE_M:
                continue
            dist = self._distance_to(track)
            if dist is not None and dist <= self.max_target_distance_m:
                neighbors.append(track)
        if neighbors:
            new_ids = [t["track_id"] for t in neighbors if t["track_id"] not in self.pending_tracks]
            self._remember_pending_tracks(neighbors)
            if not new_ids:
                return
            logger.info(
                "pending_neighbors_cached active_track=%s cached=%s",
                active["track_id"],
                [t["track_id"] for t in neighbors],
            )

    def _pop_pending_target(self, point: Waypoint) -> MapTrack | None:
        """Pop the closest valid remembered track within TTL, distance, and detour budget."""
        preferred, self._front_candidate = self._front_candidate, None
        inputs = self.inputs
        if (
            self.stop_requested
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or inputs is None
            or not inputs.ready()
            or inputs.position is None
            or not self.pending_tracks
        ):
            return None
        now = time.monotonic()
        pose = inputs.position
        valid: list[tuple[float, float, int, MapTrack]] = []
        for tid, (track, saved_at) in list(self.pending_tracks.items()):
            if tid in self.handled_tracks or now - saved_at > PENDING_TRACK_TTL_S:
                self.pending_tracks.pop(tid, None)
                continue
            if self._is_in_cooldown(tid) or self._is_excluded_target(track):
                continue
            dist = self._distance_to(track)
            if dist is None or dist > self.max_target_distance_m:
                continue
            cost = self._collection_cost(track, point, pose, revisit=True)
            if self.detour_used_m + cost <= self.max_detour_m:
                valid.append((dist, cost, tid, track))
        if not valid:
            return None
        dist, cost, tid, track = min(valid, key=lambda item: (item[2]!=preferred, item[0], item[1], item[2]))
        self.pending_tracks.pop(tid, None)
        logger.info(
            "pending_target_selected patrol_id=%s seq=%s track_id=%s material=%s distance=%.3f detour=%.3f",
            self.patrol_id,
            point["seq"],
            tid,
            track["material"],
            dist,
            cost,
        )
        return track

    async def _collect_pending_targets(self, point: Waypoint) -> None:
        """Revisit recently remembered tracks that fell out of FOV while picking another target."""
        for _ in range(PENDING_TRACK_MAX_ITEMS):
            if self.stop_requested or self.user_pause_event.is_set() or self.pause_action is not None:
                return
            if point.get("seq") != -1 and all(self._basket_counts()):
                return
            # Recheck before resuming Nav2. A neighbor can exit the view as soon as we turn.
            live = self._select_target(point)
            if live is not None:
                await self._approach_and_pick(live, point)
                if live["track_id"] not in self.handled_tracks:
                    self._mark_cooldown(live["track_id"])
                continue
            cached = self._pop_pending_target(point)
            if cached is None:
                return
            await self._approach_cached_and_pick(cached, point)

    async def _confirm_canceled_approach(self):
        """An ended optional approach can be skipped only after physical stop."""
        if (self.inputs is None or not await self.inputs.wait_stopped()
                or not self.inputs.motion_ready() or self._arm_fault):
            raise RuntimeError("navigation_stop_unconfirmed")
        logger.warning("optional_approach_canceled stationary=True")

    async def _approach_cached_and_pick(self, cached: MapTrack, point: Waypoint) -> None:
        """Approach a remembered coordinate facing it, visually re-confirm, then pick."""
        inputs = self.inputs
        if (
            self.stop_requested
            or inputs is None
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or not inputs.ready()
            or inputs.position is None
        ):
            return
        pose = inputs.position.copy()
        cost = self._collection_cost(cached, point, pose, revisit=True)
        if self.detour_used_m + cost > self.max_detour_m:
            return
        self.active_track_id = cached["track_id"]
        try:
            goal = self._approach_point(point["seq"], pose, cached)
            if not self._approach_allowed(goal, cached["track_id"]):
                self._mark_cooldown(cached["track_id"])
                return
            tx, ty = self._target_in_map(pose, cached)
            yaw = math.atan2(ty - goal["y"], tx - goal["x"])
            dist = self._distance_to(cached) or 0.0
            logger.info(
                "pending_approach_started patrol_id=%s track_id=%s dist=%.3f goal=(%.3f,%.3f) yaw=%.3f",
                self.patrol_id,
                cached["track_id"],
                dist,
                goal["x"],
                goal["y"],
                yaw,
            )
            result, _ = await self._move_until_target(
                goal, allow_collection=False, yaw=yaw, tracked=cached
            )
            self._charge_approach(cached["track_id"], cost, pose, result == NavigationResult.SUCCEEDED)
            if result == NavigationResult.CANCELED and not self.stop_requested and self.pause_action != "reset":
                await self._confirm_canceled_approach()
            if result != NavigationResult.SUCCEEDED or self.stop_requested or self.pause_action == "reset":
                logger.warning("pending_approach_ended track_id=%s result=%s", cached["track_id"], result.value)
                self._mark_cooldown(cached["track_id"])
                return

            confirmed = await self._confirm_for_pick(cached, point["seq"])
            if confirmed is None or self.stop_requested:
                # Target was not physically seen at remembered coordinates -> mark handled, never blind-pick.
                logger.info("pending_target_absent_on_revisit track_id=%s", cached["track_id"])
                self.handled_tracks.add(cached["track_id"])
                return
            await self.handle_detection(confirmed)
        finally:
            self.active_track_id = None
            if not self.stop_requested:
                await self._prepare_view(False)

    def _select_image_candidate(self) -> ImageCandidate | None:
        inputs = self.inputs
        if (
            not self.enable_2d_candidate
            or self.stop_requested
            or inputs is None
            or not inputs.ready()
            or self.pick_executor is None
            or not self.pick_executor.ready()
        ):
            return None
        candidates = [
            c
            for c in self.stable_candidates
            if not c["has_depth"]
            and c["confidence"] >= 0.6
            and c["class_name"] in VALID_MATERIALS
            and self._can_store(c["class_name"])
            and inputs.is_track_fresh(c["stamp"])
        ]
        if len(candidates) != 1:
            return None
        if self.last_image_attempt is not None and self._same_image_candidate(self.last_image_attempt, candidates[0]):
            return None
        return candidates[0]

    # =========================================================================
    # STAGE 2: Approach (_approach_target) & STAGE 3: Confirm (_confirm_for_pick)
    # =========================================================================

    def _target_in_map(self, pose: Pose, target: MapTrack) -> tuple[float, float]:
        """Project the local object vector through the current localization."""
        odom = getattr(self.inputs, "odom_position", None)
        if not self._has_odom_xy(target) or not isinstance(odom, dict):
            return target["x"], target["y"]
        dx, dy = target["odom_x"] - odom["x"], target["odom_y"] - odom["y"]
        angle = pose["yaw"] - odom["yaw"]
        c, s = math.cos(angle), math.sin(angle)
        return pose["x"] + dx * c - dy * s, pose["y"] + dx * s + dy * c

    def _approach_point(self, seq: int, pose: Pose, target: MapTrack) -> Waypoint:
        tx, ty = self._target_in_map(pose, target)
        dx, dy = tx - pose["x"], ty - pose["y"]
        dist = math.hypot(dx, dy)
        if dist <= self.approach_standoff_m:
            return {"seq": seq, "x": pose["x"], "y": pose["y"]}
        scale = 1.0 - self.approach_standoff_m / dist
        return {"seq": seq, "x": pose["x"] + dx * scale, "y": pose["y"] + dy * scale}

    async def refine_target(self, track: MapTrack) -> MapTrack | None:
        """Optional depth-model fallback (disabled by default to avoid 5s YOLO stall)."""
        inputs = self.inputs
        if inputs is None or not inputs.is_track_fresh(track["last_seen"]):
            return None
        if not self.enable_depth_refinement or track["depth_sample_ratio"] >= 0.65:
            return track
        candidate = inputs.candidate_for_track(track)
        refined = await inputs.refine_candidate(candidate) if candidate is not None else None
        if refined is None:
            return track
        if (not all(math.isfinite(refined[k]) for k in ("x", "y", "z", "depth_m"))
                or not 0 <= refined["z"] <= FLOOR_MAX_Z_M or refined["depth_m"] <= 0
                or math.dist((track["x"], track["y"]), (refined["x"], refined["y"])) > 0.15):
            logger.warning("depth_refinement_conflict track_id=%s", track["track_id"])
            return None
        logger.info(
            "depth_refined track_id=%s ratio=%.2f sensor=%.3f corrected=%.3f",
            track["track_id"],
            track["depth_sample_ratio"],
            track["depth_m"],
            refined["depth_m"],
        )
        # Map-only depth correction must not reuse the uncorrected odom point.
        result = track.copy()
        for key in ("odom_x", "odom_y", "odom_z", "odom_axis"):
            result.pop(key, None)
        result.update({k: refined[k] for k in ("x", "y", "z", "depth_m")})
        return result

    async def _approach_and_pick(self, target: MapTrack | ImageCandidate, point: Waypoint) -> None:
        """Run the 4-stage pipeline: Approach -> Confirm (odom) -> Pick -> Restore."""
        inputs = self.inputs
        if (
            self.stop_requested
            or inputs is None
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or not inputs.ready()
            or inputs.position is None
        ):
            return

        if "stamp" in target:
            # Legacy 2D image candidate path (only active if JUBJUB_ENABLE_2D_CANDIDATE=1)
            self.last_image_attempt = target
            current = await inputs.refine_candidate(target)
            if current is None:
                logger.info("stage2_skip reason=2d_refinement_failed")
                return
        else:
            current = next((t for t in self.latest_tracks if t["track_id"] == target["track_id"]), None)
            if (
                (current is None or not current["observed"] or not inputs.is_track_fresh(current["last_seen"])
                 or self._track_shift(current, target) > CONFIRM_MATCH_TOLERANCE_M)
                and inputs.motion_ready()
                and not self.stop_requested
            ):
                logger.info("stage2_reobserving_after_stop track_id=%s", target["track_id"])
                current = await self._observe_target(target, timeout=REOBSERVE_CANCEL_TIMEOUT_S, required_count=1)
            if current is None and not self.stop_requested:
                current = await self._refine_missing_track(target)
            if current is None:
                logger.info("stage2_skip reason=target_lost_after_stop track_id=%s", target["track_id"])
                self._cache_visible_neighbors(target)
                self._mark_cooldown(target["track_id"])
                return

        # #329: a single distorted plastic box crossed the size/height
        # boundary at the instant the chassis stopped. Require two NEW valid
        # frames, with the same material, before reviving that target.
        if ("stamp" not in target and target["material"] == current["material"] == "plastic"
                and current["observed"] and inputs.motion_ready() and not self.navigation_inhibited
                and self._is_excluded_target(current)):
            logger.info("plastic_stop_recheck track_id=%s", current["track_id"])
            fresh = await self._observe_target(target, timeout=1.5, required_count=2)
            if (fresh is None or not inputs.motion_ready() or self.navigation_inhibited
                    or fresh["track_id"] in self.handled_tracks or self._is_in_cooldown(fresh["track_id"])):
                self._mark_cooldown(target["track_id"])
                logger.info("plastic_stop_recheck_failed track_id=%s", current["track_id"])
                return
            current = fresh
            logger.info("plastic_stop_recovered track_id=%s", current["track_id"])

        if (
            not current["observed"]
            or not inputs.is_track_fresh(current["last_seen"])
            or current["material"] not in VALID_MATERIALS
            or not 0.5 <= current["confidence"] <= 1.0
            or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
            or self._is_excluded_target(current)
            or ("stamp" not in target and self._track_shift(current, target) > CONFIRM_MATCH_TOLERANCE_M)
        ):
            logger.info("stage2_skip reason=invalid_track track_id=%s", current["track_id"])
            self._mark_cooldown(current["track_id"])
            return

        pose = inputs.position
        distance = self._distance_to(current)
        if pose is None or distance is None:
            return
        cost = self._collection_cost(current, point, pose)
        if distance > self.max_target_distance_m or self.detour_used_m + cost > self.max_detour_m:
            logger.info(
                "stage2_skip reason=budget_exceeded track_id=%s dist=%.3f detour=%.3f",
                current["track_id"],
                distance,
                cost,
            )
            self._mark_cooldown(current["track_id"])
            return

        before = pose.copy()
        self.active_track_id = current["track_id"]
        try:
            # Stage 2: Approach to 22 cm standoff if farther than 30 cm
            if distance > self.pick_distance_m:
                ok = await self._approach_target(current, point["seq"], label="approach", budget_point=point)
                self._charge_approach(current["track_id"], cost, before, ok)
                if not ok:
                    self._mark_cooldown(current["track_id"])
                    return

            if self.stop_requested:
                return
            self._cache_visible_neighbors(current)

            # Stage 3: Tilt camera 12 deg down, confirm in odom frame (+ 1 short re-approach if > 30 cm)
            confirmed = await self._confirm_for_pick(current, point["seq"])
            if confirmed is None or self.stop_requested:
                self._mark_cooldown(current["track_id"])
                return
            self._cache_visible_neighbors(confirmed)

            # Stage 4: Pick, verify visual absence, deposit (or 1 diagonal side retry)
            await self.handle_detection(confirmed)
            if confirmed["track_id"] in self.handled_tracks:
                # A reacquired object may have changed IDs at stop and at close-up.
                self.handled_tracks.add(current["track_id"])
                if "stamp" not in target:
                    self.handled_tracks.add(target["track_id"])
        finally:
            self.active_track_id = None
            if not self.stop_requested:
                await self._prepare_view(False)

    def _approach_allowed(self, goal: Waypoint, track_id: int) -> bool:
        check = getattr(self.navigator, "approach_allowed", None)
        if check is not None and not check(goal["x"], goal["y"]):
            logger.info("approach_skip reason=blocked_goal track_id=%s goal=(%.3f,%.3f)",
                        track_id, goal["x"], goal["y"])
            return False
        return True

    async def _approach_target(self, target: MapTrack, seq: int, *, label: str, budget_point=None) -> bool:
        inputs = self.inputs
        if inputs is None or inputs.position is None or not inputs.motion_ready():
            logger.info("%s_skip reason=motion_not_ready track_id=%s", label, target["track_id"])
            return False
        goal = self._approach_point(seq, inputs.position, target)
        yaw,extra = None,0.
        before = inputs.position.copy()
        allowed = self._approach_allowed(goal, target["track_id"])
        preferred = getattr(self.navigator, "preferred_pick_start", None)
        if not allowed or (callable(preferred) and not preferred(goal)):
            nominal = goal
            options = getattr(self.navigator, "approach_options", None)
            pose = inputs.position
            if not callable(options) or pose is None:
                return False
            target_xy = self._target_in_map(pose, target)
            nominal_xy = goal["x"],goal["y"]
            nominal_cost = self._collection_cost(target,budget_point,pose) if budget_point is not None else 0.
            alternatives = options((pose["x"], pose["y"]), target_xy, self.approach_standoff_m)
            goal = next(({"seq": seq, "x": x, "y": y} for x,y in alternatives
                         if self.detour_used_m+nominal_cost+2*math.dist((x,y),nominal_xy) <= self.max_detour_m
                         and self._approach_allowed({"seq": seq, "x": x, "y": y}, target["track_id"])), None)
            if goal is None and allowed:
                goal = nominal
            if goal is None or self.stop_requested or self.navigation_inhibited or not inputs.motion_ready():
                return False
            logger.info("approach_alternative track_id=%s goal=(%.3f,%.3f)", target["track_id"], goal["x"], goal["y"])
            extra = 2*math.dist((goal["x"],goal["y"]),nominal_xy)
            yaw = math.atan2(target_xy[1]-goal["y"], target_xy[0]-goal["x"])
        dist = self._distance_to(target) or 0.0
        logger.info(
            "%s_started patrol_id=%s track_id=%s dist=%.3f goal=(%.3f,%.3f)",
            label,
            self.patrol_id,
            target["track_id"],
            dist,
            goal["x"],
            goal["y"],
        )
        self.set_phase("approaching", f"쓰레기 접근 중 (track={target['track_id']})")
        result, _ = await self._move_until_target(goal, allow_collection=False, tracked=target, yaw=yaw)
        if extra:
            self._charge_approach(target["track_id"],extra,before,result==NavigationResult.SUCCEEDED)
        if result == NavigationResult.CANCELED and not self.stop_requested:
            await self._confirm_canceled_approach()
        if result != NavigationResult.SUCCEEDED or self.stop_requested:
            logger.warning("approach_ended stage=%s track_id=%s result=%s", label, target["track_id"], result.value)
            return False
        return True

    async def _refine_missing_track(self, reference: MapTrack, *, side_retry: bool = False) -> MapTrack | None:
        """Recover a lost 3D track from repeated, projected RGB candidates after stopping."""
        inputs = self.inputs
        associate = getattr(inputs, "candidate_matches_reference", None)
        if not callable(associate) or self.navigation_inhibited or not inputs.motion_ready():
            return None
        self._begin_observation()
        tolerance = SIDE_RETRY_MATCH_M if side_retry else CONFIRM_MATCH_TOLERANCE_M
        deadline = time.monotonic() + 8.
        revision = self.candidate_revision
        previous = None
        refined_previous = None
        refinements = 0
        while time.monotonic() < deadline:
            if self.navigation_inhibited or self.stop_requested or not inputs.motion_ready():
                return None
            if revision != self.candidate_revision:
                revision = self.candidate_revision
                nearby = [c for c in self.latest_candidates
                          if c["class_id"] == reference["class_id"] and c["confidence"] >= .5
                          and c.get("has_depth") is False and inputs.is_track_fresh(c["stamp"])
                          and self._box_in_view(c["bbox"])
                          and (associate(c, reference, tolerance_m=.15) if side_retry
                               else associate(c, reference))]
                if len(nearby) != 1:
                    previous = None
                else:
                    candidate = nearby[0]
                    stable = (previous is not None and self._same_image_candidate(previous, candidate)
                              and self._stamp_ns(candidate["stamp"]) > self._stamp_ns(previous["stamp"]))
                    previous = candidate
                    if stable:
                        refinements += 1
                        try:
                            value = await asyncio.wait_for(inputs.refine_candidate(candidate),
                                                           max(.01, deadline-time.monotonic()))
                        except (asyncio.TimeoutError, ValueError):
                            return None
                        if (self.navigation_inhibited or self.stop_requested or not inputs.motion_ready()
                                or value is None or not inputs.is_track_fresh(candidate["stamp"])):
                            return None
                        # Compare in odometry when both observations provide it.
                        # Never pair newly calibrated map coordinates with old odom.
                        if (not all(math.isfinite(value.get(k, math.nan)) for k in ("x", "y", "z", "depth_m"))
                                or value["depth_m"] <= 0
                                or (self._has_odom_xy(reference) and not all(math.isfinite(value.get(k, math.nan))
                                    for k in ("odom_x", "odom_y", "odom_z")))
                                or self._track_shift(value, reference) > tolerance):
                            return None
                        result = {**reference, **value, "track_id": reference["track_id"],
                                  "class_id": reference["class_id"], "material": reference["material"],
                                  "class_name": reference["class_name"], "bbox": candidate["bbox"],
                                  "confidence": candidate["confidence"], "last_seen": candidate["stamp"],
                                  "observed": True}
                        if (not 0 <= self._track_z(result) <= FLOOR_MAX_Z_M
                                or self._is_excluded_target(result)):
                            return None
                        if refined_previous is not None:
                            if (self._track_shift(refined_previous, result) > .06
                                    or abs(refined_previous["depth_m"]-result["depth_m"]) > .05):
                                return None
                            logger.info("missing_track_refined track_id=%s distance=%.3f camera_depth=%.3f",
                                        result["track_id"], self._distance_to(result) or 0., result["depth_m"])
                            return result
                        refined_previous = result
                        # Require another post-response frame and calibration.
                        previous = None
                        if refinements >= 2:
                            return None
            if self.candidate_revision != revision:
                continue
            await self._wait_perception(deadline)
        return None

    def _distinct_front_candidate(self, target):
        """Remember a unique, independently tracked neighbour, never substitute it for the target."""
        matches = []
        for track in self.latest_tracks:
            tid = track["track_id"]
            pending = self.pending_tracks.get(tid)
            if (tid == target["track_id"] or pending is None
                    or track["material"] != target["material"] or not track["observed"]
                    or not self.inputs.is_track_fresh(track["last_seen"])
                    or not .5 <= track["confidence"] <= 1.
                    or not self._observed_again(track) or self._is_excluded_target(track)
                    or self._track_shift(track,pending[0]) > .06
                    or self._track_shift(track,target) <= CONFIRM_MATCH_TOLERANCE_M):
                continue
            matches.append(tid)
        return matches[0] if len(matches)==1 else None

    async def _confirm_for_pick(self, target: MapTrack, seq: int) -> MapTrack | None:
        """Use fresh travel observations for approach only, never for direct pickup."""
        self.set_phase("confirming", f"정지 재확인 중 (track={target['track_id']})")
        adaptive = (callable(getattr(self.inputs, "begin_observation", None))
                    and callable(getattr(self.pick_executor, "prepare_mid_view", None)))
        self._front_candidate = None
        neighbor = None
        if adaptive and not self._travel_pose_required:
            if self.navigation_inhibited or not await self.inputs.wait_stopped():
                return None
            neighbor = self._distinct_front_candidate(target)
            self._begin_observation()
            far = await self._observe_target(target, timeout=.8, required_count=2,
                min_confidence=CONFIRM_MIN_CONFIDENCE, allow_material_change=True)
            if self.navigation_inhibited or self.stop_requested:
                return None
            distance = self._distance_to(far) if far is not None else None
            if distance is not None and distance > self.pick_distance_m:
                logger.info("travel_reapproach track=%s distance=%.3f",far["track_id"],distance)
                return await self._correct_pick_distance(far, seq, distance, already_travel=True)
        await self._prepare_view(True)
        observed = await self._observe_target(
            target,
            timeout=self.confirm_timeout_s,
            required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE,
            allow_material_change=True,
        )
        if (adaptive and observed is None and not self.navigation_inhibited
                and not self.stop_requested and not self.latest_candidates):
            await self._prepare_view(True, intermediate=True)
            observed = await self._observe_target(target, timeout=1.5, required_count=2,
                min_confidence=CONFIRM_MIN_CONFIDENCE, allow_material_change=True)
            logger.info("mid_view_recheck track=%s matched=%s",target["track_id"],observed is not None)
        if observed is None and not self.stop_requested:
            observed = await self._refine_missing_track(target)
        if observed is None or self.stop_requested:
            if neighbor is not None and not self.navigation_inhibited and not self.stop_requested:
                self._front_candidate = neighbor
                logger.info("revisit_distinct_front_candidate lost=%s next=%s",target["track_id"],neighbor)
            logger.info("target_confirmation_failed stage=3 reason=timeout track_id=%s", target["track_id"])
            return None

        dist = self._distance_to(observed)
        if dist is None:
            return None
        if dist <= self.pick_distance_m:
            logger.info(
                "stage3_confirm_ok track_id=%s dist=%.3f reapproached=False",
                observed["track_id"],
                dist,
            )
            return observed

        return await self._correct_pick_distance(observed, seq, dist)

    async def _correct_pick_distance(self, observed: MapTrack, seq: int, dist: float,
                                     *, side_retry: bool = False, already_travel: bool = False) -> MapTrack | None:
        """One guarded correction followed by two new observations at normal tolerance."""
        if self.stop_requested or self.user_pause_event.is_set():
            return None
        if dist > self.max_target_distance_m or self.inputs is None or self.inputs.position is None:
            logger.info(
                "target_confirmation_failed stage=3 reason=too_far_to_reapproach track_id=%s dist=%.3f",
                observed["track_id"],
                dist,
            )
            return None

        travel = max(0.0, dist - self.approach_standoff_m)
        if self.detour_used_m + travel > self.max_detour_m:
            logger.info(
                "target_confirmation_failed stage=3 reason=detour_budget_exhausted track_id=%s dist=%.3f "
                "needed=%.3f remaining=%.3f",
                observed["track_id"],
                dist,
                travel,
                self.max_detour_m - self.detour_used_m,
            )
            return None

        logger.info(
            "approach_correction_started stage=3 track_id=%s dist=%.3f standoff=%.2f",
            observed["track_id"],
            dist,
            self.approach_standoff_m,
        )
        before = self.inputs.position.copy()
        if not already_travel or self._travel_pose_required:
            await self._prepare_view(False)
        ok = await self._approach_target(observed, seq, label="approach_correction")
        self._charge_approach(observed["track_id"], travel, before, ok)
        if not ok or self.stop_requested:
            return None

        await self._prepare_view(True)
        final = await self._observe_target(
            observed,
            timeout=self.confirm_timeout_s,
            required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE,
            allow_material_change=not side_retry,
        )
        if final is None and not self.stop_requested:
            final = await self._refine_missing_track(observed)
        if final is None or self.stop_requested:
            logger.info("target_confirmation_failed stage=3 reason=reobserve_timeout track_id=%s", observed["track_id"])
            return None

        final_dist = self._distance_to(final)
        if final_dist is None or final_dist > self.pick_distance_m:
            logger.info(
                "target_confirmation_failed stage=3 reason=still_too_far track_id=%s before=%.3f after=%s",
                final["track_id"],
                dist,
                f"{final_dist:.3f}" if final_dist is not None else "None",
            )
            return None

        logger.info(
            "stage3_confirm_ok track_id=%s before=%.3f after=%.3f reapproached=True",
            final["track_id"],
            dist,
            final_dist,
        )
        return final

    async def _observe_target(
        self,
        reference: MapTrack,
        *,
        timeout: float = CONFIRM_TIMEOUT_S,
        required_count: int = 2,
        min_confidence: float = 0.5,
        allow_material_change: bool = False,
        side_retry: bool = False,
        stationary_retry: bool = False,
    ) -> MapTrack | None:
        """Wait for fresh observations of the same object in odom frame.

        Matches same track_id first; if tracker reassigned the ID, accepts a
        nearby track within CONFIRM_MATCH_TOLERANCE_M in odom frame.
        After contact, allow a single unambiguous displaced candidate. When
        allow_material_change is enabled (Stage 3), permits material flips under
        close-up glare and keeps the material from the higher-confidence sighting.
        """
        if self.inputs is None:
            return None
        close_pair = allow_material_change and required_count == 2 and not (side_retry or stationary_retry)
        last_stamp = self._stamp_ns(reference["last_seen"])
        for track in self.latest_tracks:
            if close_pair or track["track_id"] == reference["track_id"]:
                last_stamp = max(last_stamp, self._stamp_ns(track["last_seen"]))

        matched_id: int | None = None
        previous_match = None
        previous_unique = False
        count = 0
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline and not self.stop_requested:
            if self.user_pause_event.is_set():
                return None
            if self.inputs.ready():
                valid: list[MapTrack] = []
                displaced: list[MapTrack] = []
                for track in self.latest_tracks:
                    if not track["observed"] or not self.inputs.is_track_fresh(track["last_seen"]):
                        continue
                    if not min_confidence <= track["confidence"] <= 1.0:
                        continue
                    if allow_material_change:
                        if track["material"] not in VALID_MATERIALS:
                            continue
                    elif track["material"] != reference["material"]:
                        continue
                    if not all(math.isfinite(track[k]) for k in ("x", "y", "z")):
                        continue
                    if self._is_excluded_target(track):
                        continue
                    if self._stamp_ns(track["last_seen"]) <= last_stamp:
                        continue
                    shift = self._track_shift(track, reference)
                    if shift <= CONFIRM_MATCH_TOLERANCE_M:
                        valid.append(track)
                    elif (side_retry and shift <= SIDE_RETRY_MATCH_M + 1e-9
                          and self._has_odom_xy(reference) and self._has_odom_xy(track)
                          and track["material"] == reference["material"]
                          and track["track_id"] not in self.handled_tracks):
                        displaced.append(track)

                if not valid and len(displaced) == 1:
                    valid = displaced

                # Same ID still needs a consistent odom position (shoe -> desk leg in patrol 305).
                chosen = next((t for t in valid if t["track_id"] == reference["track_id"]), None)
                if chosen is None and valid:
                    if not close_pair:
                        chosen = min(valid, key=lambda t: self._track_shift(t, reference))
                    elif (len(valid) == 1 and self._track_shift(valid[0], reference) <= .06
                          and valid[0]["track_id"] not in self.handled_tracks):
                        chosen = valid[0]
                    else:
                        previous_match = None
                        count = 0

                if chosen is not None:
                    stamp = self._stamp_ns(chosen["last_seen"])
                    consistent = chosen["track_id"] == matched_id
                    if close_pair:
                        # Only bridge a changed ID across two unique, overlapping close views.
                        if previous_match is None or not self.inputs.is_track_fresh(previous_match["last_seen"]):
                            consistent = False
                        elif (not consistent or chosen["track_id"] != reference["track_id"]
                              or chosen["material"] != previous_match["material"]):
                            consistent = (
                                previous_unique and len(valid) == 1
                                and stamp - last_stamp <= 2_000_000_000
                                and all(len(t.get("bbox") or ()) == 4 for t in (previous_match, chosen))
                                and (consistent or (self._has_odom_xy(reference)
                                                    and self._has_odom_xy(previous_match)
                                                    and self._has_odom_xy(chosen)))
                                and self._track_shift(previous_match, reference) <= .06
                                and self._track_shift(chosen, reference) <= .06
                                and self._track_shift(previous_match, chosen) <= .03
                                and self._box_overlap(previous_match["bbox"], chosen["bbox"]) >= .5
                            )
                        if consistent and previous_match["material"] != reference["material"]:
                            chosen = {**chosen, "material_changed": True}
                    elif stationary_retry:
                        # #331: the same brown object alternated between three IDs
                        # at almost identical odometry coordinates after release.
                        consistent = (len(valid) == 1 and previous_match is not None
                                      and self._track_shift(previous_match, chosen) <= .03
                                      and (consistent or (self._has_odom_xy(previous_match)
                                                          and self._has_odom_xy(chosen)
                                                          and self._track_shift(chosen, reference) <= .06)))
                    count = count + 1 if consistent else 1
                    matched_id = chosen["track_id"]
                    previous_unique = len(valid) == 1
                    previous_match = chosen if previous_unique or close_pair else None
                    last_stamp = stamp
                    if count >= required_count:
                        if allow_material_change and chosen["material"] != reference["material"]:
                            kept = (
                                reference["material"]
                                if reference["confidence"] > chosen["confidence"]
                                else chosen["material"]
                            )
                            logger.info(
                                "stage3_material_resolved track_id=%s ref=%s(%.2f) obs=%s(%.2f) kept=%s",
                                chosen["track_id"],
                                reference["material"],
                                reference["confidence"],
                                chosen["material"],
                                chosen["confidence"],
                                kept,
                            )
                            chosen = {**chosen, "material": kept, "material_changed": True}
                        elif reference.get("material_changed"):
                            chosen = {**chosen, "material_changed": True}
                        return chosen
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.perception_updated.clear()
            try:
                await asyncio.wait_for(self.perception_updated.wait(), timeout=min(0.05, remaining))
            except asyncio.TimeoutError:
                pass

        logger.info(
            "target_confirmation_timeout track_id=%s count=%s/%s latest=%s",
            reference["track_id"],
            count,
            required_count,
            [
                (
                    t["track_id"],
                    t["material"],
                    round(t["confidence"], 2),
                    round(self._distance_to(t) or -1.0, 3),
                )
                for t in self.latest_tracks[:5]
            ],
        )
        return None

    # =========================================================================
    # STAGE 4: Pick, visual check, deposit & diagonal side retry (maintained)
    # =========================================================================

    async def _side_retry_target(self, target: MapTrack) -> MapTrack | None:
        """Move diagonally 14 cm once, face the target, then observe in odom frame."""
        inputs = self.inputs
        if (
            inputs is None
            or self.navigator is None
            or not inputs.motion_ready()
            or inputs.position is None
            or self.pick_executor is None
            or self.stop_requested
        ):
            return None
        if not await self.pick_executor.verify_servos():
            logger.info("pick_side_retry_skip track_id=%s reason=servo_feedback", target["track_id"])
            return None
        if inputs.position is None or not inputs.motion_ready() or self.stop_requested:
            return None
        pose = inputs.position.copy()
        odom = getattr(inputs, "odom_position", None)
        origin = odom.copy() if odom is not None else None
        forward = (math.cos(pose["yaw"]), math.sin(pose["yaw"]))
        left = (-forward[1], forward[0])
        tx, ty = self._target_in_map(pose, target)
        relative = tx - pose["x"], ty - pose["y"]
        target_side = relative[0] * left[0] + relative[1] * left[1]
        candidates = []
        for side in ((-1, 1) if target_side >= 0 else (1, -1)):
            # Keep the original lateral step. Avoid advancing if that would leave
            # too little clearance at the 20 cm lower limit.
            for advance in (.04, .02, .0):
                candidate = (
                    pose["x"] + advance * forward[0] + side * .14 * left[0],
                    pose["y"] + advance * forward[1] + side * .14 * left[1],
                )
                distance = math.dist(candidate, (tx, ty))
                if not .20 <= distance <= self.pick_distance_m:
                    continue
                if self.detour_used_m + math.dist(candidate, (pose["x"], pose["y"])) > self.max_detour_m:
                    continue
                candidates.append((abs(distance - .25), candidate))
        goal = next((pt for _, pt in sorted(candidates, key=lambda pair: pair[0])
                     if self._approach_allowed({"seq": -1, "x": pt[0], "y": pt[1]}, target["track_id"])), None)
        if goal is None:
            logger.info("pick_side_retry_skip track_id=%s reason=%s", target["track_id"],
                        "blocked_goal" if candidates else "reach_or_budget")
            return None
        yaw = math.atan2(ty - goal[1], tx - goal[0])
        self.set_phase("side_retry", f"대각선 재시도 중 (track={target['track_id']})")
        logger.info("pick_side_retry_goal track_id=%s goal=(%.3f,%.3f) yaw=%.3f target=(%.3f,%.3f)",
                    target["track_id"], *goal, yaw, tx, ty)
        await self._prepare_view(False)
        result, _ = await self._move_until_target(
            {"seq": -1, "x": goal[0], "y": goal[1]}, allow_collection=False, yaw=yaw, tracked=target)
        ready = inputs.ready() and inputs.motion_ready()
        actual = inputs.position
        current_odom = getattr(inputs, "odom_position", None)
        local = origin is not None and current_odom is not None
        before, after = (origin, current_odom) if local else (pose, actual)
        moved = math.hypot(after["x"]-before["x"], after["y"]-before["y"]) if after else 0.
        self.detour_used_m += moved
        turn = math.remainder(yaw - pose["yaw"], 2*math.pi)
        error = math.remainder(after["yaw"] - before["yaw"] - turn, 2*math.pi) if after else math.inf
        reason = None
        if result != NavigationResult.SUCCEEDED:
            reason = "navigation"
        elif not ready or actual is None or self.stop_requested or self.user_pause_event.is_set():
            reason = "motion_not_ready"
        elif not math.isfinite(moved) or moved < .05:
            reason = "no_displacement"
        elif not math.isfinite(error) or abs(error) > math.radians(20):
            reason = "yaw"
        if reason:
            logger.info("pick_side_retry_not_ready track_id=%s result=%s moved=%.3f reason=%s yaw_error_deg=%.1f",
                        target["track_id"], result.value, moved, reason, math.degrees(error))
            return None
        # prepare_view waits for a stationary base. A stale map distance must not
        # suppress this observation. The fresh local distance still gates the arm.
        await self._prepare_view(True)
        observed = await self._observe_target(
            target, timeout=self.confirm_timeout_s, required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE, allow_material_change=True, side_retry=True)
        refined_for_retry = False
        if observed is None and not self.stop_requested and not self.navigation_inhibited:
            logger.info("pick_retry_depth_started track_id=%s stage=side", target["track_id"])
            observed = await self._refine_missing_track(target, side_retry=True)
            refined_for_retry = observed is not None
            logger.info("pick_retry_depth_finished track_id=%s stage=side recovered=%s",
                        target["track_id"], refined_for_retry)
        dist = self._distance_to(observed) if observed is not None else None
        if observed is not None and dist is not None:
            shift = self._track_shift(observed, target)
            logger.info("pick_side_retry_match ref=%s observed=%s shift_m=%.3f limit_m=%.3f dist=%.3f",
                        target["track_id"], observed["track_id"], shift, SIDE_RETRY_MATCH_M, dist)
            if ((refined_for_retry or CONFIRM_MATCH_TOLERANCE_M < shift)
                    and shift <= SIDE_RETRY_MATCH_M + 1e-9
                    and self.pick_distance_m < dist <= SIDE_RETRY_REAPPROACH_M
                    and observed["material"] == target["material"] and inputs.motion_ready()
                    and not self.stop_requested and not self.user_pause_event.is_set()):
                observed = await self._correct_pick_distance(observed, -1, dist, side_retry=True)
                dist = self._distance_to(observed) if observed is not None else None
        reason = None
        if observed is None or dist is None:
            reason = "no_observation"
        elif not .20 <= dist <= self.pick_distance_m:
            reason = "fresh_distance"
        elif not inputs.motion_ready() or self.stop_requested or self.user_pause_event.is_set():
            reason = "motion_not_ready"
        logger.info("pick_side_retry_check track_id=%s frame=%s moved=%.3f yaw_error_deg=%.1f "
                    "distance_m=%s reason=%s", target["track_id"], "odom" if local else "map",
                    moved, math.degrees(error), dist, reason or "ready")
        if reason:
            return None
        return observed

    @staticmethod
    def _box_area(box: list[int]) -> int:
        return max(0, box[2] - box[0]) * max(0, box[3] - box[1])

    def _in_gripper_zone(self, box: list[int]) -> bool:
        """True when a box sits in the center gripper band (excluding left/right bins)."""
        if self.image_size is None:
            return True
        width, _ = self.image_size
        cx = (box[0] + box[2]) / 2.0
        return width * 0.25 <= cx <= width * 0.75

    def _looks_held_bbox(self, candidate_box: list[int], target_box: list[int]) -> bool:
        """True when a post-pick box looks enlarged/close-up in front of the center gripper."""
        if not self._in_gripper_zone(candidate_box):
            return False
        if self.image_size is not None and candidate_box[3] >= self.image_size[1] - 12:
            return True
        target_area = max(1, self._box_area(target_box))
        return self._box_area(candidate_box) >= target_area * HELD_AREA_RATIO

    async def _open_gripper_safe(self) -> bool:
        """Release the gripper when a pick does not proceed to deposit."""
        move_gripper = getattr(self.pick_executor, "move_gripper", None)
        if move_gripper is None or self.stop_requested or self.user_pause_event.is_set():
            return False
        try:
            actual = await move_gripper(GRIPPER_OPEN_PULSE)
            logger.info("gripper_release_after_failed_pick actual=%s", actual)
            return 105 <= actual <= 155
        except Exception as error:
            logger.warning("gripper_release_failed: %s", error)
            return False

    async def _wait_perception(self, deadline: float, step: float = 0.05) -> None:
        """Wake immediately on new perception frames; preserve fake-sleep unit test clocks."""
        if asyncio.sleep is not _REAL_ASYNCIO_SLEEP:
            await asyncio.sleep(step)
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        self.perception_updated.clear()
        try:
            await asyncio.wait_for(self.perception_updated.wait(), timeout=min(step, remaining))
        except asyncio.TimeoutError:
            pass

    def _begin_observation(self) -> None:
        # Hardware uses ROS capture time. Offline replay inputs can omit the clock.
        reset = getattr(self.inputs, "begin_observation", None)
        if callable(reset):
            reset()
        self.previous_track_frames.clear()
        self.latest_tracks = []
        self.stable_candidates = []
        self.latest_candidates = []

    def _thin_carried(self, target, visual):
        picker = self.pick_executor
        if (target["material"] != "plastic" or visual != "held"
                or getattr(picker, "thin_transfer", False) is not True or not self.image_size):
            return False
        start = getattr(picker, "carry_start_ns", 0)
        if not start:
            return False
        seen = set()
        for frame in getattr(picker, "carry_images", ()):
            for c in frame:
                if (c["class_id"] != target["class_id"] or not .70 <= c["confidence"] <= 1.
                        or not self._looks_held_bbox(c["bbox"], target["bbox"])
                        or self._box_area(c["bbox"]) < 1.4 * self._box_area(target["bbox"])
                        or (c.get("has_depth") and not 0 < c.get("depth_m", 0.) < HELD_DISTANCE_M)):
                    continue
                stamp = c["stamp"]["sec"] * 10**9 + c["stamp"]["nanosec"]
                if start < stamp < start + 4_000_000_000:
                    seen.add(stamp)
        return (len(seen) >= 3 and max(seen)-min(seen) >= 700_000_000
                and max(seen)-start >= 1_600_000_000)

    def _floor_box_match(self, box, target):
        original = target["bbox"]
        ratio = self._box_area(box) / max(1, self._box_area(original))
        return (self._box_in_view(box) and self._box_in_view(original)
                and .60 <= ratio <= 1.60 and self._box_overlap(box, original) >= .50
                and box[3] < self.image_size[1]-12)

    def _floor_clear_of_wall(self, target):
        from .patrol_goal import Grid
        msg = getattr(self.inputs, "map_grid", None)
        if msg is None:
            return False
        try:
            cache = getattr(self.inputs, "_grid_cache", None)
            entry = cache.get("map_grid") if cache is not None else None
            if entry is not None and entry[0] is msg:
                grid = entry[1]
            else:
                grid = Grid(msg)
                if cache is not None:
                    cache["map_grid"] = (msg, grid)
            x, y = target["x"], target["y"]
            return all(0 <= grid.sample(x+dx,y+dy) <= 64
                       for dx in (-.06,0.,.06) for dy in (-.06,0.,.06))
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            return False

    async def _marginal_visual(self, target):
        """Use only detections captured during the fresh post-lift floor check."""
        if not self.image_size or not callable(getattr(self.inputs, "begin_observation", None)):
            return "unknown"
        votes = []
        last = getattr(self.inputs, "observation_after_ns", 0)
        for frame in tuple(getattr(self.inputs, "candidate_frames", ())):
            if not frame or not frame[0].get("stamp"):
                continue
            stamp = self._stamp_ns(frame[0]["stamp"])
            if stamp <= last:
                continue
            last = stamp
            held = floor = False
            for obj in frame:
                if not obj["confidence"] >= .55:
                    continue
                box = obj["bbox"]
                depth = obj.get("depth_m",0.) if obj.get("has_depth") else None
                near = depth is not None and 0 < depth < HELD_DISTANCE_M
                if (self._in_gripper_zone(box) and self._box_near(box, target["bbox"])
                        and (near or (depth is None and self._looks_held_bbox(box,target["bbox"])
                                     and box[3] >= self.image_size[1]-12
                                     and self._box_area(box) >= 1.6*self._box_area(target["bbox"])))):
                    held = True
                elif (obj["class_id"] == target["class_id"] and self._floor_box_match(box,target)
                      and (depth is None or .24 <= depth <= .60)):
                    floor = True
            votes.append("conflict" if held and floor else "held" if held else "floor" if floor else "other")
        if "conflict" in votes or ("held" in votes and "floor" in votes):
            return "unknown"
        if votes.count("held") >= 2:
            return "held"
        if votes.count("floor") >= 3 and self._floor_clear_of_wall(target):
            return "floor"
        return "unknown"

    async def _returned_to_floor(self, target):
        """Only fresh, repeated 3-D observations after the arm has returned count."""
        if self.inputs is None or not callable(getattr(self.inputs, "begin_observation", None)):
            return None
        self._begin_observation()
        if not self._has_odom_xy(target):
            return None
        last = previous = None
        deadline = time.monotonic()+1.6
        while time.monotonic() < deadline:
            if self.stop_requested or self.shutdown_requested or self.user_pause_event.is_set():
                return None
            frame = self.latest_tracks
            if frame is not last:
                last = frame
                matches = [t for t in frame if t["observed"] and self._has_odom_xy(t)
                           and self.inputs.is_track_fresh(t["last_seen"])
                           and t["material"] == target["material"] and .65 <= t["confidence"] <= 1.
                           and .24 <= t.get("depth_m", 0.) <= .60
                           and not self._is_excluded_target(t) and self._track_shift(t, target) <= .12
                           and (getattr(self.pick_executor,"MARGINAL_STOW",False) is not True
                                or self._floor_box_match(t["bbox"],target))]
                if len(matches) > 1:
                    return None
                if matches:
                    t = matches[0]
                    if previous and (previous["track_id"] == t["track_id"]
                                     and previous["last_seen"] != t["last_seen"]
                                     and self._track_shift(t, previous) < .035):
                        return t["track_id"]
                    previous = t
                else:
                    previous = None
            if self.latest_tracks is not last:
                continue
            await self._wait_perception(deadline)
        return None

    def _close_grip_candidate(self, candidate: ImageCandidate, target: MapTrack) -> bool:
        """Use a large, low, centered box plus contact to bridge a close-up label change."""
        pulse = getattr(self.pick_executor, "pick_contact", None)
        if not (isinstance(pulse, (int, float)) and 155 < pulse <= PICK_HELD_MAX_PULSE
                and self.image_size and candidate["confidence"] >= .55):
            return False
        box, original = candidate["bbox"], target["bbox"]
        w, h = self.image_size
        return (w > 0 and h > 0 and self._in_gripper_zone(box)
                and self._box_near(box, original) and box[3] >= h - 12
                and 0 < self._box_area(original) * HELD_AREA_RATIO <= self._box_area(box)
                and self._box_area(box) < .75 * w * h
                and ((candidate.get("has_depth") is True
                      and 0 < candidate.get("depth_m", 0.) < HELD_DISTANCE_M)
                     or (candidate.get("has_depth") is False
                         and candidate.get("depth_sample_ratio", 1.) < .05)))

    async def _stationary_retry_target(self, target: MapTrack) -> MapTrack | None:
        """Only reacquire after jaw release. Do not reuse the original grasp coordinates."""
        if (self.navigation_inhibited or self.stop_requested or self._arm_fault
                or not self.inputs.motion_ready() or not self.inputs.ready()
                or not self.pick_executor.ready()):
            return None
        self._begin_observation()
        fresh = await self._observe_target(target, timeout=1.15, required_count=2,
                                           allow_material_change=True, min_confidence=.45, stationary_retry=True)
        if fresh is None and not self.stop_requested and not self.navigation_inhibited:
            logger.info("pick_retry_depth_started track_id=%s stage=stationary", target["track_id"])
            fresh = await self._refine_missing_track(target)
            logger.info("pick_retry_depth_finished track_id=%s stage=stationary recovered=%s",
                        target["track_id"], fresh is not None)
        if (fresh is None or self.navigation_inhibited or self.stop_requested
                or not self.inputs.motion_ready() or not self.inputs.ready()
                or not self.inputs.is_track_fresh(fresh["last_seen"])
                or (fresh["material"] != target["material"] and self._track_shift(fresh, target) > .06)
                or fresh["track_id"] in self.handled_tracks
                or self._track_shift(fresh, target) > .10
                or self._is_excluded_target(fresh)):
            return None
        distance = self._distance_to(fresh)
        if distance is None or not .18 <= distance <= self.pick_distance_m:
            return None
        logger.info("pick_stationary_retry_match track_id=%s distance=%.3f", fresh["track_id"], distance)
        # Keep the original collection event and basket consistent on retry.
        return {**fresh, "material": target["material"]}

    async def _pick_visual_status(self, target: MapTrack) -> str:
        """Distinguish absent, held-in-gripper (<0.22m), and remaining floor target."""
        revision = self.candidate_revision
        absent = 0
        present_frames = 0
        held_frames = 0
        recent_floor: deque[bool] = deque(maxlen=5)
        floor_labels: deque[bool] = deque(maxlen=5)
        last_floor = None
        last_capture = -1
        contact = getattr(self.pick_executor, "pick_contact", None)
        fast_floor = (self.image_size and isinstance(contact, (float, int))
                      and 155 < contact <= PICK_HELD_MAX_PULSE)
        self._pick_depth_conflict = False
        self._conditional_carry = False
        self._pick_conflict_candidate = None
        strong_depth_conflict = False
        extended = False
        refinements_left = 1
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not self.stop_requested:
            if self.user_pause_event.is_set():
                return "unknown"
            if self.candidate_revision != revision:
                revision = self.candidate_revision
                frame = self.latest_candidates
                if frame and frame[0].get("stamp"):
                    capture = self._stamp_ns(frame[0]["stamp"])
                    if capture <= last_capture:
                        await asyncio.sleep(.05)
                        continue
                    last_capture = capture
                # #331: a lifted plastic container was classified as general on
                # every frame. Associate only a unique, corroborated close-up.
                nearby = [c for c in frame if c["confidence"] >= CONFIRM_MIN_CONFIDENCE
                          and (self._box_near(c["bbox"], target["bbox"])
                               or self._looks_held_bbox(c["bbox"], target["bbox"]))]
                close = (nearby[0] if len(nearby) == 1 and not strong_depth_conflict
                         and self._close_grip_candidate(nearby[0], target) else None)
                matches = [
                    c
                    for c in frame
                    if (c["class_id"] == target["class_id"] or c is close)
                    and c["confidence"] >= 0.5
                    and (
                        self._box_near(c["bbox"], target["bbox"])
                        or self._looks_held_bbox(c["bbox"], target["bbox"])
                    )
                ]
                # A label change or confidence dip at the same location is
                # ambiguous. It proves neither lift nor an empty patch of floor.
                uncertain = any(
                    c is not close and c["confidence"] >= CONFIRM_MIN_CONFIDENCE
                    and (c["class_id"] != target["class_id"] or c["confidence"] < .5)
                    and self._box_near(c["bbox"], target["bbox"])
                    for c in frame
                )
                present = False
                held = False
                refine_again = False
                for candidate in matches:
                    has_depth = candidate.get("has_depth")
                    depth_m = candidate.get("depth_m", 0.0)
                    if has_depth is True and depth_m > 0.0:
                        if depth_m < HELD_DISTANCE_M and self._in_gripper_zone(candidate["bbox"]):
                            held = True
                        elif depth_m >= HELD_DISTANCE_M and self._box_near(candidate["bbox"], target["bbox"]):
                            present = True
                    elif has_depth is False:
                        refined = None
                        if refinements_left and self.inputs is not None:
                            refinements_left -= 1
                            try:
                                refined = await asyncio.wait_for(
                                    self.inputs.refine_candidate(candidate), max(.01, deadline - time.monotonic()))
                            except asyncio.TimeoutError:
                                return "unknown"
                            if self.navigation_inhibited or self.stop_requested:
                                return "unknown"
                        if refined is not None and math.isfinite(refined["depth_m"]) and refined["depth_m"] > 0.0:
                            logger.info(
                                "pick_visual_refined track_id=%s depth_m=%.3f",
                                target["track_id"],
                                refined["depth_m"],
                            )
                            if refined["depth_m"] < HELD_DISTANCE_M and self._in_gripper_zone(candidate["bbox"]):
                                held = True
                                refine_again = held_frames == 0 and candidate is not close
                            if refined["depth_m"] >= HELD_DISTANCE_M and self._box_near(candidate["bbox"], target["bbox"]):
                                if candidate is close:
                                    strong_depth_conflict = True
                                    uncertain = True
                                else:
                                    present = True
                        elif (
                            self._looks_held_bbox(candidate["bbox"], target["bbox"])
                            and candidate.get("depth_sample_ratio", 0.0) < 0.05
                        ):
                            held = True
                        elif self._box_near(candidate["bbox"], target["bbox"]):
                            present = True
                    else:
                        if self._box_near(candidate["bbox"], target["bbox"]):
                            present = True

                if close is not None and held and not uncertain and not present:
                    if not extended:
                        # #330: leave time for one more fresh frame after slow depth inference.
                        deadline = max(deadline, time.monotonic() + 1.8)
                        extended = True
                    if close["class_id"] != target["class_id"]:
                        logger.info("pick_close_relabel track_id=%s original=%s seen=%s area_ratio=%.2f",
                                    target["track_id"], target["material"], close.get("class_name"),
                                    self._box_area(close["bbox"]) / max(1, self._box_area(target["bbox"])))
                if strong_depth_conflict:
                    # Keep the contradiction explicit. A second observation is
                    # needed before either releasing or carrying this object.
                    self._pick_depth_conflict = True
                    self._pick_conflict_candidate = dict(candidate)
                    return "unknown"
                if refine_again and not present and not uncertain:
                    refinements_left = 1
                # Only shorten the floor decision on measured depth. A label
                # flip alone is never evidence that the object was removed.
                floor = [c for c in nearby if c["confidence"] >= .5 and c.get("has_depth")
                         and HELD_DISTANCE_M <= c.get("depth_m", 0.) <= .50
                         and self._box_overlap(c["bbox"], target["bbox"]) >= .40]
                if (fast_floor and not held and len(floor) == 1 and len(nearby) == 1
                        and not strong_depth_conflict and floor[0].get("stamp")):
                    if last_floor and (abs(last_floor["depth_m"] - floor[0]["depth_m"]) > .04
                                       or self._box_overlap(last_floor["bbox"], floor[0]["bbox"]) < .60):
                        floor_labels.clear()
                    last_floor = floor[0]
                    floor_labels.append(floor[0]["class_id"] == target["class_id"])
                else:
                    floor_labels.clear()
                if ((len(floor_labels) >= 3 and all(floor_labels))
                        or (len(floor_labels) == 5 and any(floor_labels))):
                    logger.info("pick_floor_confirmed track_id=%s frames=%s", target["track_id"], len(floor_labels))
                    return "present"
                # Require a full window free of gripper evidence for the fallback.
                if held:
                    recent_floor.clear()
                else:
                    recent_floor.append(present)

                if (uncertain and not present) or (held and present):
                    absent = present_frames = held_frames = 0
                elif held:
                    held_frames += 1
                    absent = 0
                    present_frames = 0
                elif present:
                    present_frames += 1
                    absent = 0
                    held_frames = 0
                else:
                    absent += 1
                    present_frames = 0
                    held_frames = 0

                logger.info(
                    "pick_visual_check track_id=%s present=%s held=%s present_frames=%s held_frames=%s absent_frames=%s",
                    target["track_id"],
                    present,
                    held,
                    present_frames,
                    held_frames,
                    absent,
                )
                if held_frames >= 2:
                    return "held"
                if absent >= 2:
                    return "absent"
            await asyncio.sleep(0.05)
        if self.stop_requested:
            return "unknown"
        if present_frames >= 2:
            return "present"
        # A single confidence dip just before timeout can break a long streak.
        if present_frames == 1 and len(recent_floor) == 5 and sum(recent_floor) >= 4:
            logger.info("pick_visual_floor_consensus track_id=%s present=4/5", target["track_id"])
            return "present"
        return "unknown"

    async def _contact_and_image_carry(self, target: MapTrack) -> bool:
        """A single model conflict can yield to stable jaw contact and two close images."""
        def reject(reason):
            logger.info("pick_conflict_contact_rejected track=%s reason=%s", target["track_id"], reason)
            return False
        first = getattr(self, "_pick_conflict_candidate", None)
        if (target.get("material") != "plastic" or first is None or self.navigation_inhibited or self.stop_requested
                or self.shutdown_requested or not self.inputs.motion_ready()):
            return reject("not_ready")
        contact = getattr(self.pick_executor, "pick_contact", None)
        if not isinstance(contact, (int, float)) or not 155 < contact <= PICK_HELD_MAX_PULSE:
            return reject("initial_contact")
        for observation in (1, 2):
            verified = await self.pick_executor.verify_servos()
            logger.info("pick_conflict_contact_feedback track=%s sample=%s verified=%s positions=%s contact=%s",
                        target["track_id"], observation, verified,
                        getattr(self.pick_executor, "last_servo_positions", {}), contact)
            if not verified:
                return reject("servo_feedback")
            pulse = getattr(self.pick_executor, "last_servo_positions", {}).get(10)
            if (pulse is None or not 155 < pulse <= PICK_HELD_MAX_PULSE
                    or self.navigation_inhibited
                    or self.stop_requested or not self.inputs.motion_ready()):
                return reject("contact_outside_hold_range_or_interrupted")
            if observation == 1:
                await asyncio.sleep(.15)
        frame = [c for c in self.latest_candidates if c["confidence"] >= CONFIRM_MIN_CONFIDENCE]
        if len(frame) != 1:
            logger.info("pick_conflict_contact_candidates track=%s count=%s", target["track_id"], len(frame))
            return reject("candidate_count")
        current = frame[0]
        if (current.get("class_name") not in VALID_MATERIALS
                or first.get("class_name") not in VALID_MATERIALS
                or not self._close_grip_candidate(first, target)
                or not self._close_grip_candidate(current, target)
                or not self.inputs.is_track_fresh(first["stamp"])
                or not self.inputs.is_track_fresh(current["stamp"])):
            return reject("image_geometry_or_freshness")
        elapsed = (self._stamp_ns(current["stamp"]) - self._stamp_ns(first["stamp"])) / 1e9
        if not .15 <= elapsed <= 2.5 or self._box_overlap(first["bbox"], current["bbox"]) < .60:
            logger.info("pick_conflict_contact_image_pair track=%s elapsed=%.3f overlap=%.3f",
                        target["track_id"], elapsed, self._box_overlap(first["bbox"], current["bbox"]))
            return reject("image_pair")
        # A real measured floor distance is stronger than a bounding-box cue.
        if any(c.get("has_depth") and c.get("depth_m", 0.) >= HELD_DISTANCE_M for c in (first,current)):
            return reject("measured_floor_depth")
        logger.info("pick_conflict_contact_carry track=%s contact=%s image_dt=%.3f",
                    target["track_id"], contact, elapsed)
        self._conditional_carry = True
        return True

    async def _recheck_conflicted_carry(self, target: MapTrack) -> str:
        """Hold the arm while remeasuring two new, consistent close observations."""
        if not await self.pick_executor.verify_servos():
            return "unknown"
        pulse = getattr(self.pick_executor, "last_servo_positions", {}).get(10)
        if pulse is None or not 155 < pulse <= PICK_HELD_MAX_PULSE:
            return "unknown"
        self._begin_observation()
        revision = self.candidate_revision
        deadline = time.monotonic() + 4.5
        prior = None
        last_stamp = -1
        near_count = 0
        far_count = 0
        measurements = 0
        self.set_phase("picking", "거리 판정 충돌 · 집게 유지 후 재확인")
        while time.monotonic() < deadline and measurements < 3:
            if (self.stop_requested or self.shutdown_requested or self.user_pause_event.is_set()
                    or self.navigation_inhibited or not self.inputs.motion_ready()):
                return "unknown"
            if self.candidate_revision != revision:
                revision = self.candidate_revision
                nearby = [c for c in self.latest_candidates if c["confidence"] >= CONFIRM_MIN_CONFIDENCE
                          and (self._box_near(c["bbox"], target["bbox"])
                               or self._looks_held_bbox(c["bbox"], target["bbox"]))]
                if len(nearby) != 1 or not self._close_grip_candidate(nearby[0], target):
                    near_count = 0
                    prior = None
                    await self._wait_perception(deadline)
                    continue
                c = nearby[0]
                stamp = self._stamp_ns(c["stamp"])
                if stamp <= last_stamp:
                    await self._wait_perception(deadline)
                    continue
                last_stamp = stamp
                if prior is not None and self._box_overlap(prior["bbox"], c["bbox"]) < .60:
                    near_count = 0
                prior = c
                depth = c.get("depth_m", 0.) if c.get("has_depth") else 0.
                if not depth:
                    try:
                        refined = await asyncio.wait_for(self.inputs.refine_candidate(c),
                                                         max(.01, deadline-time.monotonic()))
                        depth = refined["depth_m"] if refined is not None else 0.
                    except asyncio.TimeoutError:
                        return "unknown"
                measurements += 1
                if (self.stop_requested or self.shutdown_requested or self.user_pause_event.is_set()
                        or self.navigation_inhibited or not self.inputs.motion_ready()):
                    return "unknown"
                near = math.isfinite(depth) and 0 < depth < HELD_DISTANCE_M
                near_count = near_count + 1 if near else 0
                far_count = far_count + 1 if math.isfinite(depth) and depth >= HELD_DISTANCE_M else 0
                logger.info("pick_conflict_remeasure track=%s depth=%.3f near=%s far=%s",
                            target["track_id"], depth, near_count, far_count)
                if near_count >= 2:
                    if not await self.pick_executor.verify_servos():
                        return "unknown"
                    fresh = self.pick_executor.last_servo_positions.get(10)
                    if (fresh is not None and 155 < fresh <= PICK_HELD_MAX_PULSE
                            and not self.stop_requested and not self.navigation_inhibited):
                        return "held"
                    return "unknown"
                if far_count >= 2:
                    return "unknown"
            if self.candidate_revision != revision:
                continue
            await self._wait_perception(deadline)
        return "unknown"

    def _clear_post_lift_grip(self):
        if self.pick_executor is not None:
            self.pick_executor.post_lift_grip_evidence = None
            self.pick_executor.post_lift_grip_owner = None

    async def _confirm_post_lift_grip(self, target, owner):
        """Two new measured bus replies after lift precede optional image/depth cues.

        Legacy non-hardware adapters without a feedback interface keep their old
        visual route. A hardware executor declaring this capability may not fall back.
        """
        self._clear_post_lift_grip()
        # A dynamic adapter may manufacture attributes on lookup (e.g. a mock).
        # Only use a declared/installed interface, not such a synthetic method.
        from inspect import getattr_static
        declared = getattr_static(self.pick_executor,"read_servo_positions",None)
        read = getattr(self.pick_executor,"read_servo_positions",None) if declared is not None else None
        if not callable(read):
            return (False,"carry_feedback_unconfirmed") if getattr(self.pick_executor,"POST_LIFT_GRIP_REQUIRED",False) is True else (None,None)
        values,starts,replies=[],[],[]
        recovery = None
        transient = None
        previous_near_closed = False
        for sample in range(1, 7):
            if sample > 4 and not recovery:
                break
            if (self.navigation_inhibited or self.stop_requested or self.shutdown_requested
                    or self._arm_fault or not self.inputs.motion_ready()):
                return False,"arm_interrupted"
            started = time.monotonic()
            try:
                feedback=await asyncio.wait_for(read((10,)),timeout=3.)
            except (Exception,asyncio.TimeoutError):
                feedback=None
            replied=time.monotonic()
            if (self.navigation_inhibited or self.stop_requested or self.shutdown_requested
                    or self._arm_fault or not self.inputs.motion_ready()):
                return False,"arm_interrupted"
            pulse=feedback.get(10) if isinstance(feedback,dict) else None
            if (pulse is None and transient == "carry_feedback_unconfirmed" and sample == 2
                    and getattr(self.pick_executor, "MARGINAL_STOW", False) is True
                    and replied-started <= 1. and await self.inputs.wait_stopped()):
                # Two fresh valid readings are still required after a short bus gap.
                await asyncio.sleep(.12)
                continue
            logger.info("pick_post_lift_grip track=%s sample=%s pulse=%s reply_s=%.3f",
                        target["track_id"],sample,pulse,replied-started)
            if replied-started > 1. or (replies and replied-replies[0] > 1.5):
                return False, "carry_feedback_unconfirmed"
            if pulse is not None and (type(pulse) not in (float, int) or not math.isfinite(pulse)):
                return False, "carry_feedback_unconfirmed"
            limit = 665 if recovery else PICK_HELD_MAX_PULSE
            if pulse is None or not 155 < pulse <= limit:
                issue = "carry_feedback_unconfirmed" if pulse is None else "carry_grip_lost"
                near_closed = pulse is not None and PICK_HELD_MAX_PULSE < pulse <= 665
                if transient or (pulse is not None and not near_closed):
                    # #671: 665/664/665 also warrants a visual check, not a loss verdict.
                    jitter = (transient == "carry_grip_lost" and len(values) == 1
                              and getattr(self.pick_executor, "MARGINAL_STOW", False) is True)
                    if near_closed and (previous_near_closed or jitter):
                        floor_id = await self._returned_to_floor(target)
                        contact = getattr(self.pick_executor, "pick_contact", None)
                        can_stow = (getattr(self.pick_executor, "MARGINAL_STOW", False) is True
                                    and type(contact) in (int,float) and 155 < contact <= 665
                                    and not getattr(self.pick_executor, "arm_motion_unresolved", False))
                        if not can_stow and floor_id is None:
                            return False, issue
                        view = await self._marginal_visual(target) if can_stow else "unknown"
                        if (self.navigation_inhibited or self.stop_requested or self.shutdown_requested
                                or self.user_pause_event.is_set() or self._arm_fault
                                or not self.inputs.motion_ready() or not self.pick_executor.ready()
                                or not await self.inputs.wait_stopped()):
                            return False, "arm_interrupted"
                        if self.navigation_inhibited or self.stop_requested or not self.inputs.motion_ready():
                            return False, "arm_interrupted"
                        if view == "floor" or (floor_id is not None and (not can_stow or
                                (view != "held" and self._floor_clear_of_wall(target)))):
                            logger.info("pick_miss_on_floor track=%s floor=%s", target["track_id"], floor_id)
                            return False, "miss_on_floor"
                        if can_stow:
                            logger.info("marginal_stow track=%s contact=%s visual=%s",target["track_id"],contact,view)
                            recovery = view
                            values.clear()
                            starts.clear()
                            replies.clear()
                            previous_near_closed = False
                            continue
                    return False, transient if pulse is None and transient else issue
                # #633: one marginal reading is not a loss verdict. Restart the
                # pair once while stationary. Never count the outlier as held.
                transient = issue
                previous_near_closed = near_closed
                values.clear()
                starts.clear()
                replies.clear()
                await asyncio.sleep(.12)
                continue
            previous_near_closed = False
            values.append(pulse);starts.append(started);replies.append(replied)
            if len(values) == 2:
                break
            await asyncio.sleep(.12)
        if len(values) != 2:
            return False, "carry_feedback_unconfirmed"
        self.pick_executor.post_lift_grip_owner=owner
        self.pick_executor.post_lift_grip_evidence=dict(verified=recovery is None, recovery=recovery, owner=owner,
            samples=tuple(values),request_started=tuple(starts),replied_at=tuple(replies))
        logger.info("pick_post_lift_grip_confirmed track=%s samples=%s recovery=%s",
                    target["track_id"],tuple(values),recovery)
        return True,None

    async def handle_detection(
        self,
        detection: MapTrack,
        image_candidate: ImageCandidate | None = None,
    ) -> None:
        """Report detection, pick using confirmed odom target, deposit, and report pick_result."""
        if (self.inputs is None or self.pick_executor is None or self.inputs.jpeg is None
                or self.user_pause_event.is_set() or self.stop_requested or self.shutdown_requested):
            return
        detection_id = str(uuid4())
        self._clear_post_lift_grip()
        logger.info(
            "pick_started stage=4 patrol_id=%s track_id=%s detection_id=%s",
            self.patrol_id,
            detection["track_id"],
            detection_id,
        )
        detection_event = {
            "detection_id": detection_id,
            "patrol_id": self.patrol_id,
            "material": detection["material"],
            "confidence": detection["confidence"],
            "position": {"x": detection["x"], "y": detection["y"]},
            "image": base64.b64encode(self.inputs.jpeg).decode("ascii"),
        }
        detection_saved = asyncio.create_task(
            self.adapter.send_event("detection", detection_event),
            name=f"detection:{detection_id}",
        )
        previous_state = self.state
        deposit_incomplete = False
        carry_unconfirmed = False
        paused_carry = False
        post_lift_pending = False
        if previous_state != RobotState.RETURNING:
            self.state = RobotState.PICKING
        self.set_phase("picking", f"수거 진행 중 ({detection['material']}, track={detection['track_id']})")
        try:
            current: MapTrack | None = detection
            if self.enable_depth_refinement and current is not None:
                current = await self.refine_target(current)

            dist = self._distance_to(current) if current is not None else None
            if (
                self.stop_requested
                or current is None
                or not current["observed"]
                or not self.inputs.is_track_fresh(current["last_seen"])
                or not self.inputs.ready()
                or not self.pick_executor.ready()
                or current["material"] != detection["material"]
                or not CONFIRM_MIN_CONFIDENCE <= current["confidence"] <= 1.0
                or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
                or dist is None
                or dist > self.pick_distance_m
            ):
                success, reason = False, "target_not_ready"
                self._mark_cooldown(detection["track_id"])
            else:
                success, reason = False, "pick_failed"
                attempted_ids = {detection["track_id"], current["track_id"]}
                attempt = 0
                corrected = False
                while attempt < 3:  # initial, stationary retry, then one side retry
                    if self._is_excluded_target(current):
                        logger.info("pick_skip reason=excluded_target track_id=%s", current["track_id"])
                        success, reason = False, "target_not_ready"
                        break
                    grasp = await self.inputs.grasp_point(current)
                    failure = getattr(self.inputs, "last_grasp_failure", None)
                    if grasp is None and isinstance(failure, str) and failure:
                        # Try one new, stationary view. Never issue arm motion at
                        # the detection centre after a rejected measurement.
                        if (not self.user_pause_event.is_set() and not self.stop_requested
                                and not self.shutdown_requested and self.inputs.ready()
                                and not failure.startswith(("grasp_service_", "grasp_geometry_nonfinite"))):
                            self._begin_observation()
                            fresh = await self._observe_target(current, timeout=1., required_count=2)
                            if (fresh is not None and self._track_shift(fresh, current) <= .06
                                    and fresh["material"] == current["material"]
                                    and (distance := self._distance_to(fresh)) is not None
                                    and distance <= self.pick_distance_m):
                                current = fresh
                                attempted_ids.add(fresh["track_id"])
                                grasp = await self.inputs.grasp_point(fresh)
                        if grasp is None:
                            logger.info("pick_skip reason=grasp_surface_rejected track_id=%s detail=%s",
                                        current["track_id"], getattr(self.inputs, "last_grasp_failure", failure))
                            success, reason = False, "grasp_surface_rejected"
                            break
                    if (self.user_pause_event.is_set() or self.stop_requested or self.shutdown_requested
                            or not self.inputs.ready() or not self.pick_executor.ready()
                            or not self.inputs.is_track_fresh(current["last_seen"])):
                        success, reason = False, "target_not_ready"
                        break
                    if (corrected or attempt == 1) and grasp is None:
                        success, reason = False, "grasp_surface_rejected"
                        break
                    pick_target = current
                    axis_angle = None
                    if grasp is not None:
                        position, axis_angle, width = grasp
                        # The target centre and measured grasp point are different
                        # points. Never pair new map coordinates with the old odom
                        # centre if a transform was unavailable for this depth frame.
                        pick_target = current.copy()
                        for key in ("odom_x", "odom_y", "odom_z", "odom_axis"):
                            pick_target.pop(key, None)
                        pick_target.update(position)
                        if self._has_odom_xy(current) and "odom_x" not in position:
                            logger.warning("grasp_map_only track_id=%s odom_surface_unavailable", current["track_id"])
                        logger.info(
                            "grasp_surface track_id=%s point=(%.3f,%.3f,%.3f) width_m=%.3f axis_map_deg=%.1f",
                            current["track_id"],
                            position["x"],
                            position["y"],
                            position["z"],
                            width,
                            math.degrees(axis_angle) % 180,
                        )
                    elif current.get("material_changed"):
                        # #306: glass -> can on a slipper. Never blind-pick the box
                        # centre when both classification and grasp geometry disagree.
                        logger.info("pick_skip reason=material_change_no_grasp_surface track_id=%s",
                                    current["track_id"])
                        success, reason = False, "material_change_no_grasp_surface"
                        break
                    else:
                        logger.info("grasp_surface_fallback track_id=%s target=track_center", current["track_id"])

                    # The body centre may be reachable while the measured
                    # section lies beyond the arm limit (#307).
                    final_dist = self._distance_to(pick_target)
                    if (final_dist is None or not math.isfinite(final_dist)
                            or not 0. <= self._track_z(pick_target) <= FLOOR_MAX_Z_M):
                        success, reason = False, "grasp_outside_reach"
                        break
                    if final_dist > self.pick_distance_m:
                        success, reason = False, "grasp_outside_reach"
                    else:
                        success, reason = await self._motion_operation(
                            self.pick_executor.pick(pick_target, grasp_axis_map=axis_angle))
                    if getattr(self.pick_executor, "arm_motion_unresolved", False) is True:
                        self._arm_fault = True
                        logger.error("arm_not_retracted track_id=%s reason=%s", current["track_id"], reason)
                        success, reason = False, "arm_position_unconfirmed"
                    if not success:
                        # IK and joint-limit failures here precede arm motion.
                        # Approach the object, never invent a reachable arm pose.
                        center = self._distance_to(current)
                        if (not corrected and attempt == 0
                                and reason in {"grasp_outside_reach", "target_unreachable", "joint_limit"}
                                and center is not None and self.approach_standoff_m + .03 <= center <= self.pick_distance_m
                                and final_dist <= self.pick_distance_m + .06
                                and self._track_shift(current, pick_target) <= .10
                                and not self.navigation_inhibited and not self._arm_fault
                                and self.navigator is not None and self.inputs.motion_ready()
                                and self.pick_executor.ready() and self.inputs.is_track_fresh(current["last_seen"])):
                            corrected = True
                            logger.info("pick_reapproach track_id=%s reason=%s center=%.3f grasp=%.3f",
                                        current["track_id"], reason, center, final_dist)
                            fresh = await self._correct_pick_distance(current, -1, center, side_retry=True)
                            if (fresh is None or self.navigation_inhibited or not self.inputs.motion_ready()
                                    or fresh["material"] != detection["material"]
                                    or (new_dist := self._distance_to(fresh)) is None
                                    or not .18 <= new_dist <= self.pick_distance_m
                                    or not self.inputs.is_track_fresh(fresh["last_seen"])
                                    or self._track_shift(fresh, current) > CONFIRM_MATCH_TOLERANCE_M
                                    or fresh["track_id"] in self.handled_tracks):
                                reason = "grasp_reapproach_unconfirmed"
                                break
                            current = fresh
                            attempted_ids.add(current["track_id"])
                            self.set_phase("picking", "재접근 후 집기 위치 재계산")
                            continue
                        logger.info("pick_skip reason=%s track_id=%s distance_m=%s",
                                    reason, current["track_id"], final_dist)
                        break
                    post_lift_pending = True
                    fresh_grip,grip_reason=await self._confirm_post_lift_grip(current,detection_id)
                    post_lift_pending = False
                    if fresh_grip is False and grip_reason == "miss_on_floor":
                        if (self.navigation_inhibited or self.stop_requested or self.shutdown_requested
                                or self.user_pause_event.is_set() or self._arm_fault
                                or not self.inputs.motion_ready()):
                            success, reason = False, "arm_interrupted"
                            carry_unconfirmed = True
                            break
                        visual_status = "present"
                    elif fresh_grip is False:
                        success,reason=False,grip_reason
                        paused_carry = self.user_pause_event.is_set() and grip_reason=="arm_interrupted"
                        carry_unconfirmed = not paused_carry
                        break
                    elif fresh_grip:
                        proof = getattr(self.pick_executor, "post_lift_grip_evidence", None)
                        visual_status = ("uncertain" if isinstance(proof, dict) and proof.get("recovery") == "unknown"
                                         else "held")
                        self._conditional_carry=True
                        self._pick_depth_conflict=False
                    else:
                        self._begin_observation()
                        visual_status = await self._pick_visual_status(current)
                    if self.user_pause_event.is_set() or self.stop_requested or self.shutdown_requested:
                        success, reason = False, "arm_interrupted"
                        break
                    if visual_status == "unknown" and getattr(self, "_pick_depth_conflict", False):
                        if await self._contact_and_image_carry(current):
                            visual_status = "held"
                        else:
                            visual_status = await self._recheck_conflicted_carry(current)
                        if (visual_status != "held" and getattr(self.pick_executor, "MARGINAL_STOW", False) is True
                                and not getattr(self.pick_executor, "arm_motion_unresolved", False)
                                and await self.inputs.wait_stopped()):
                            confirmed, issue = await self._confirm_post_lift_grip(current, detection_id)
                            if confirmed:
                                fresh_grip = True
                                self._conditional_carry = True
                                visual_status = "held"
                            elif issue == "miss_on_floor":
                                visual_status = "present"
                        if visual_status not in ("held", "present"):
                            # Unknown is not proof that the gripper is empty. Keep
                            # its command and report a held but unconfirmed load.
                            carry_unconfirmed = True
                            success, reason = False, "carry_depth_unconfirmed"
                            break
                    if self.user_pause_event.is_set() or self.stop_requested or self.shutdown_requested:
                        success, reason = False, "arm_interrupted"
                        break
                    if visual_status in ("absent", "held", "uncertain"):
                        logger.info("pick_transfer_decision track_id=%s status=%s", current["track_id"], visual_status)
                        if self.direct_drop:
                            self._clear_post_lift_grip()
                            self._held_material = current["material"]
                            self.handled_tracks.update(attempted_ids)
                            if self.bin_sorter is not None:
                                self.bin_sorter.record(current["material"])
                                self._stowed_awaiting_travel = self._travel_pose_required
                            success, reason = True, None
                            deposit_incomplete = False
                            logger.info(
                                "direct_drop_held material=%s track_id=%s status=%s",
                                self._held_material,
                                current["track_id"],
                                visual_status,
                            )
                            break
                        # Only grip_lost/unconfirmed are returned *after* the
                        # gripper opens over the bin and the arm retracts.
                        deposit_incomplete = True
                        conditional = getattr(self, "_conditional_carry", False)
                        self.pick_executor.require_release_check = conditional
                        try:
                            success, reason = await self._motion_operation(
                                self.pick_executor.deposit(current["material"]))
                        finally:
                            self.pick_executor.require_release_check = False
                            self._clear_post_lift_grip()
                        if conditional and success and not getattr(self.pick_executor, "release_verified", False):
                            success, reason = False, "deposit_grip_unconfirmed"
                        deposit_incomplete = not success and reason not in {
                            "deposit_grip_lost", "deposit_grip_unconfirmed"
                        }
                        if (not success and reason == "deposit_grip_lost"
                                and not self.stop_requested and not self.shutdown_requested
                                and not self.user_pause_event.is_set()):
                            floor_id = await self._returned_to_floor(current)
                            if floor_id is not None:
                                self._mark_cooldown(floor_id)
                                reason = "dropped_on_floor"
                                logger.warning("drop_on_floor target=%s floor=%s", current["track_id"], floor_id)
                            elif (not fresh_grip and not self.stop_requested and not self.shutdown_requested
                                  and not self.user_pause_event.is_set() and self._thin_carried(current, visual_status)):
                                success, reason = True, None
                                logger.info("thin_deposit_confirmed track=%s evidence=contact+carry+release_change",
                                            current["track_id"])
                        if success:
                            self.handled_tracks.update(attempted_ids)
                            if self.bin_sorter is not None:
                                self.bin_sorter.record(current["material"])
                                self._stowed_awaiting_travel = self._travel_pose_required
                        elif reason in {"deposit_grip_lost", "deposit_grip_unconfirmed"}:
                            # Do not sweep an unverified basket. Report it separately at home.
                            item = f"{current['material']}:{current['track_id']}:{reason}"
                            self.handled_tracks.update(attempted_ids)
                            pending = getattr(self.bin_sorter, "mark_release_uncertain", None)
                            # Both outcomes occur after opening and retraction. Isolate
                            # the uncertain basket and keep the other side available.
                            released = (getattr(self.pick_executor, "release_retracted", False) is True
                                        or (fresh_grip and reason == "deposit_grip_unconfirmed"
                                            and getattr(self.pick_executor, "release_image_uncertain", False) is True))
                            if released and callable(pending):
                                pending(current["material"])
                            else:
                                self.unconfirmed_deposits.append(item)
                                mark = getattr(self.bin_sorter, "mark_unverified", None)
                                if callable(mark):
                                    mark(current["material"])
                            logger.warning("deposit_needs_check item=%s visual=%s", item, visual_status)
                        break

                    logger.info("pick_visual_failed track_id=%s status=%s", current["track_id"], visual_status)
                    if not await self._open_gripper_safe():
                        success, reason = False, "gripper_release_unconfirmed"
                        break
                    success, reason = False, "visual_confirmation_failed"
                    if (attempt >= 2 or visual_status != "present" or self.stop_requested
                            or self.navigation_inhibited or self._arm_fault):
                        self.handled_tracks.update(attempted_ids)
                        break

                    retry = None
                    if attempt == 0:
                        retry = await self._stationary_retry_target(current)
                    if retry is not None:
                        attempt = 1
                        logger.info("pick_stationary_retry_started track_id=%s attempt=2", retry["track_id"])
                    else:
                        if self.stop_requested or self.navigation_inhibited or self._arm_fault:
                            break
                        attempt = 2
                        retry = await self._side_retry_target(current)
                    if retry is None or retry["material"] != detection["material"]:
                        if retry is not None:
                            logger.warning("pick_side_retry_skip track_id=%s reason=material_changed",
                                           retry["track_id"])
                            self._mark_cooldown(retry["track_id"])
                        self.handled_tracks.update(attempted_ids)
                        break
                    current = retry
                    attempted_ids.add(current["track_id"])
                    if attempt == 2:
                        logger.info("pick_side_retry_started track_id=%s", current["track_id"])

                if not success and not (attempted_ids & self.handled_tracks):
                    self._mark_cooldown(*attempted_ids)

            result: JsonObject = {
                "detection_id": detection_id,
                "patrol_id": self.patrol_id,
                "result": "collected" if success else "failed",
            }
            if not success:
                result["reason"] = (reason or "pick_failed")[:1000]
            logger.info("pick_result_ready detection_id=%s result=%s reason=%s", detection_id, result["result"], reason)
            block_motion = carry_unconfirmed or deposit_incomplete or not success and reason in {
                "arm_position_unconfirmed", "base_moved", "deposit_gripper_not_open",
                "command sent; final gripper position unknown", "arm_interrupted",
                "gripper_release_unconfirmed", "gripper_not_open",
            }
            if block_motion:
                # Never issue a travel pose in finally, even if server reporting fails.
                self._arm_fault = True
                self.request_stop(reason or "deposit_incomplete")
            await detection_saved
            await self.adapter.send_event("pick_result", result)
            logger.info(
                "pick_finished stage=4 patrol_id=%s track_id=%s detection_id=%s success=%s reason=%s",
                self.patrol_id,
                detection["track_id"],
                detection_id,
                success,
                reason,
            )
            if block_motion and not paused_carry:
                raise RuntimeError(reason or "deposit_incomplete")
        except asyncio.CancelledError:
            if post_lift_pending:
                self._arm_fault = True
                self.request_stop("carry_feedback_unconfirmed")
            detection_saved.cancel()
            raise
        finally:
            self._clear_post_lift_grip()
            if deposit_incomplete or getattr(self.pick_executor, "arm_motion_unresolved", False) is True:
                self._arm_fault = True
                self.request_stop("deposit_incomplete" if deposit_incomplete else "arm_position_unconfirmed")
            # A pause, return or reset may have arrived during the last await.
            if self.state == RobotState.PICKING:
                self.state = previous_state
            await asyncio.gather(detection_saved, return_exceptions=True)

    async def _report_error(self, code: str, detail: str, action: str = "returning") -> None:
        pose = getattr(self.inputs, "position", None)
        if pose is None:
            pose = self.last_motion_pose
            detail += " (last measured map pose)"
        if pose is None:
            raise RuntimeError("Cannot report error without a measured pose")
        await self.adapter.send_event(
            "error",
            {
                "code": code,
                "patrol_id": self.patrol_id,
                "action": action,
                "position": {"x": pose["x"], "y": pose["y"]},
                "detail": detail[:2000],
            },
        )

    async def _prepare_view(self, observing: bool, *, intermediate: bool = False) -> None:
        while self.user_pause_event.is_set() and not self.shutdown_requested:
            await self.user_resume_event.wait()
        if (not observing and not self._travel_pose_required and not self._arm_fault
                and getattr(self.pick_executor, "arm_motion_unresolved", False) is not True
                and self.pause_action == "return" and not self.shutdown_requested):
            # A return accepted during the pause already owns this travel pose.
            return
        if self.stop_requested or self.shutdown_requested or self.pause_action == "reset" or self._arm_fault:
            raise RuntimeError("camera_pose_interrupted")
        self._travel_pose_required = True
        if self.pick_executor is None:
            raise RuntimeError("camera_executor_missing")
        operation = (self.pick_executor.prepare_mid_view() if intermediate
                     else self.pick_executor.prepare_view(observing))
        if not await self._motion_operation(operation):
            raise RuntimeError("camera_observe_failed" if observing else "camera_travel_failed")
        self._travel_pose_required = observing
        if not observing:
            self._stowed_awaiting_travel = False
            if self._return_pending:
                self._return_pending = False
                if (self.navigation_inhibited or self.stop_requested or self.inputs is None
                        or not self.inputs.motion_ready() or not self._motion_idle.is_set()):
                    raise RuntimeError("return_restore_interrupted")
                self._start_manual_return()
