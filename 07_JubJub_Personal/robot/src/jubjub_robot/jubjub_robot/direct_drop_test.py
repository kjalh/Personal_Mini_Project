"""Stationary pick-and-direct-drop test reusing real RobotInputs, PickExecutor, and BinSorter.

No custom pick kinematics or gripper logic:
  1. Scan ArUco ID 0 (plastic/can) / ID 3 (general/glass) via BinSorter helpers.
  2. Pick from floor via real PickExecutor.prepare_view + RobotInputs.grasp_point + PickExecutor.pick
     (or hand-feed via PickExecutor.move_gripper with --drop-only).
  3. Skip PickExecutor.deposit() (no side baskets) and drop directly onto the ArUco point.

Usage:
  python3 -m jubjub_robot.direct_drop_test --scan-only
  python3 -m jubjub_robot.direct_drop_test --drop-only --material plastic --relaxed
  python3 -m jubjub_robot.direct_drop_test --relaxed
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import time
from typing import Any

from .bin_sorter import (
    BIN_OF,
    BOX_RELEASE,
    DROP_HEIGHT_Z_M,
    FRONT_BOX_IN_M,
    FRONT_DIRECT_REACH_M,
    FRONT_MIN_DROP_X_M,
    GRIPPER_CLOSE_PULSE,
    GRIPPER_OPEN_PULSE,
    MARKER_FOR_SIDE,
    MARKER_SIZE_M,
    MIN_DROP_Z_M,
    BinSorter,
    camera_floor_normal,
    clamp_to_arm_reach,
    detect_markers_drop_points_cam,
    drop_zone,
    marker_assessment,
    marker_guidance,
    pan_pulses,
)
from .collection_geometry import (
    PICK_DISTANCE_M,
    PICK_HELD_MAX_PULSE,
    SCAN_PULSES,
    TRAVEL_PULSES,
)
from .motion_stop import StopMonitor

logger = logging.getLogger(__name__)

UPRIGHT_MIN_Z_M = 0.03
UPRIGHT_MAX_Z_M = 0.55
VALID_MATERIALS = tuple(BIN_OF.keys())


def marker_id_for_material(material: str) -> int:
    side = BIN_OF.get(material)
    if side is None:
        raise ValueError(f"unsupported_material:{material}")
    return MARKER_FOR_SIDE[side]


def resolve_marker_points(
    samples: dict[int, list[tuple[float, float, float]]],
    target_ids: set[int],
    *,
    drop_z: float,
    relaxed: bool = False,
) -> tuple[dict[int, tuple[float, float, float]], dict[int, tuple[int, tuple | None, str | None]]]:
    """Resolve stable base_footprint drop points from multi-frame marker samples."""
    resolved: dict[int, tuple[float, float, float]] = {}
    checks: dict[int, tuple[int, tuple | None, str | None]] = {}
    safe_z = max(MIN_DROP_Z_M, float(drop_z))
    for mid in sorted(target_ids):
        pts = samples.get(mid, [])
        raw, point, reason = marker_assessment(pts)
        if relaxed and point is None and raw is not None and raw[0] > 0.0 and reason in ("geometry", "reach", "range"):
            clamped = clamp_to_arm_reach((raw[0], raw[1], safe_z), max_reach=FRONT_DIRECT_REACH_M, min_z=MIN_DROP_Z_M)
            if clamped[0] >= FRONT_MIN_DROP_X_M:
                point, reason = clamped, None
        if point is not None and point[0] < FRONT_MIN_DROP_X_M:
            point, reason = None, "too_close"
        checks[mid] = (len(pts), raw, reason)
        if point is not None:
            resolved[mid] = (point[0], point[1], safe_z)
    return resolved, checks


def format_marker_status(
    mid: int,
    count: int,
    raw: tuple[float, float, float] | None,
    reason: str | None,
    *,
    mode: str,
) -> str:
    label = "plastic/can" if mid == 0 else "general/glass"
    coord = (
        f"  [측정 xyz=({raw[0]*100:.1f}, {raw[1]*100:.1f}, {raw[2]*100:.1f})cm]"
        if raw is not None
        else ""
    )
    if reason == "too_close" and raw is not None:
        return (
            f"ID {mid} ({label}) 유효 관측 {count}회  보류  "
            f"x={raw[0]*100:.1f}cm < {FRONT_MIN_DROP_X_M*100:.0f}cm (차체에 너무 가까움){coord}"
        )
    msg = marker_guidance(mid, count, raw, reason)
    if reason == "geometry" and raw is not None:
        return (
            f"ID {mid} ({label}) {msg}{coord}  -> "
            "실제 마커 크기(--marker-size)를 맞추거나 --relaxed 옵션을 사용하세요."
        )
    if reason == "reach" and raw is not None:
        hint = (
            "마커를 가까이 두거나 --relaxed 옵션을 사용하세요."
            if mode == "floor"
            else "세로 마커는 앞 21cm를 투하점으로 쓰므로 약 45~48cm 앞에 세우거나 --relaxed를 사용하세요."
        )
        return f"ID {mid} ({label}) {msg}{coord}  -> {hint}"
    return f"ID {mid} ({label}) {msg}{coord}"


def select_best_track(
    tracks: list[dict[str, Any]],
    available_markers: set[int],
    *,
    base_distance_fn,
    forced_material: str | None = None,
    min_confidence: float = 0.4,
    exclude_fn=None,
) -> dict[str, Any] | None:
    """Pick the strongest observed, reachable track whose material matches a scanned marker."""
    best = None
    best_key = None
    for track in tracks:
        if not track.get("observed"):
            continue
        mat = track.get("material") or track.get("class_name")
        if mat not in BIN_OF or track.get("near_marker_box") or (exclude_fn is not None and exclude_fn(track)):
            continue
        if forced_material is not None and mat != forced_material:
            continue
        if marker_id_for_material(mat) not in available_markers:
            continue
        conf = float(track.get("confidence", 0.0))
        if conf < min_confidence:
            continue
        dist = base_distance_fn(track)
        if dist is None or not math.isfinite(dist) or dist > PICK_DISTANCE_M:
            continue
        key = (conf, -dist)
        if best_key is None or key > best_key:
            best_key = key
            best = track
    return best


class _AlwaysStoppedMonitor(StopMonitor):
    """Real StopMonitor subclass whose stationary checks pass during stationary CLI tests."""

    def stopped(self, *_args, **_kwargs) -> bool:
        return True

    def motion_observed(self, *_args, **_kwargs) -> bool:
        return False

    def stationary_anchor(self, *_args, **_kwargs):
        return (self.generation, (0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0))


class StationaryManagerStub:
    """Minimal TrackReceiver/manager state expected by RobotInputs, PickExecutor, and BinSorter."""

    def __init__(self) -> None:
        self.stop_requested = False
        self.shutdown_requested = False
        self.pause_action = None
        self.stop_reason = None
        self.pause_event = asyncio.Event()
        self.user_pause_event = asyncio.Event()
        self.latest_tracks: list[dict[str, Any]] = []
        self.previous_track_frames: list[Any] = []
        self.latest_candidates: list[dict[str, Any]] = []
        self.stable_candidates: list[dict[str, Any]] = []
        self.image_size = None
        self.camera_focal_px = None
        self.track_seq = 0
        self.candidate_seq = 0
        self.tracks_updated = asyncio.Event()

    def update_tracks(self, tracks: list[dict[str, Any]]) -> None:
        self.latest_tracks = tracks
        self.track_seq += 1
        self.tracks_updated.set()

    def update_candidates(self, candidates: list[dict[str, Any]]) -> None:
        self.latest_candidates = candidates
        self.candidate_seq += 1


def use_odom_without_map(tf_buffer, transform_error) -> None:
    """Let RobotInputs' map lookups use odom while AMCL is off, so its own code needs no override."""
    lookup = tf_buffer.lookup_transform

    def lookup_transform(target, source, *args, **kwargs):
        try:
            return lookup(target, source, *args, **kwargs)
        except transform_error:
            if "map" not in (target, source):
                raise
            frames = ("odom" if frame == "map" else frame for frame in (target, source))
            return lookup(*frames, *args, **kwargs)

    tf_buffer.lookup_transform = lookup_transform


def create_stationary_inputs(manager: StationaryManagerStub):
    """Create a RobotInputs subclass that reuses all real perception/grasp code while stationary."""
    from rclpy.time import Time
    from tf2_ros import TransformException
    from .robot_inputs import RobotInputs

    class StationaryRobotInputs(RobotInputs):
        def __init__(self, mgr: StationaryManagerStub) -> None:
            super().__init__(mgr, debug=False)
            self.stop_monitor = _AlwaysStoppedMonitor()
            self.position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
            self.odom_position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
            use_odom_without_map(self.tf_buffer, TransformException)

        def on_odom(self, message) -> None:
            super().on_odom(message)
            if self._local_odom is not None:
                self.odom_position = dict(self._local_odom)

        def ready(self) -> bool:
            self.refresh_pose()
            if self.odom_position is None:
                self.odom_position = dict(self._local_odom) if self._local_odom else {"x": 0.0, "y": 0.0, "yaw": 0.0}
            if self.position is None:
                self.position = dict(self.odom_position)
            return True

        def motion_ready(self) -> bool:
            return True

        def motion_block_reason(self) -> str | None:
            return None

        async def wait_stopped(self, *args, **kwargs) -> bool:
            return True

        def base_point_for_track(self, track: dict[str, Any]) -> tuple[float, float, float] | None:
            odom = tuple(track.get(k, math.nan) for k in ("odom_x", "odom_y", "odom_z"))
            use_odom = all(math.isfinite(v) for v in odom)
            source = "odom" if use_odom else "map"
            try:
                tf = self.tf_buffer.lookup_transform("base_footprint", source, Time())
            except TransformException:
                return None
            xyz = odom if use_odom else (track["x"], track["y"], track["z"])
            return BinSorter._to_base({0: tuple(map(float, xyz))}, source, tf).get(0)

        def base_distance_for_track(self, track: dict[str, Any]) -> float | None:
            point = self.base_point_for_track(track)
            if point is None or point[0] <= 0.0 or not 0.0 <= point[2] <= 0.14:
                return None
            return math.hypot(*point[:2])

    return StationaryRobotInputs(manager)


class DirectDropTester:
    """Thin orchestrator: BinSorter ArUco scan -> real PickExecutor.pick -> direct ArUco drop."""

    def __init__(
        self,
        node,
        picker,
        *,
        mode: str = "front",
        marker_size_m: float = MARKER_SIZE_M,
        drop_offset_m: float = 0.0,
        box_in_m: float = FRONT_BOX_IN_M,
        drop_z_m: float | None = None,
        dry_run: bool = False,
        relaxed: bool = False,
        min_confidence: float = 0.4,
    ) -> None:
        if mode not in ("front", "floor", "upright"):
            raise ValueError(f"invalid_mode:{mode}")
        self.node = node
        self.picker = picker
        self.mode = mode
        self.upright = mode == "upright"
        self.marker_size_m = float(marker_size_m)
        self.drop_offset_m = float(drop_offset_m)
        self.box_in_m = float(box_in_m)
        self.drop_z_m = (
            float(drop_z_m)
            if drop_z_m is not None
            else (DROP_HEIGHT_Z_M if mode == "floor" else BOX_RELEASE)
        )
        self.dry_run = dry_run
        self.relaxed = relaxed
        self.min_confidence = float(min_confidence)
        self.sorter = BinSorter(node, dry_run=dry_run)
        self.box_points: list[tuple[float, float, float]] = []
        self.last_check: str | None = None

    async def wait_hardware_ready(self, timeout_s: float = 3.0) -> None:
        if self.dry_run:
            return
        from rclpy.time import Time

        self.sorter._ensure_ros_io()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            tf_ok = self.node.tf_buffer.can_transform("base_footprint", "end_effector_link", Time())
            ik_ok = self.sorter._ik_client.service_is_ready()
            fk_ok = self.sorter._fk_client.service_is_ready()
            if tf_ok and ik_ok and fk_ok:
                return
            await asyncio.sleep(0.1)

    async def solve_drop_ik(self, xyz: tuple[float, float, float]) -> tuple[int, ...] | None:
        return await self.sorter._solve_direct_ik(
            xyz, pitch_range=(30.0, 80.0) if self.relaxed else (45.0, 75.0)
        )

    async def _scan_single_view(
        self,
        target_ids: set[int],
        *,
        timeout_s: float = 3.0,
    ) -> tuple[dict[int, tuple[float, float, float]], dict[int, tuple[int, tuple | None, str | None]]]:
        if self.dry_run:
            pts = {mid: (0.24, 0.08 if mid == 0 else -0.08, self.drop_z_m) for mid in sorted(target_ids)}
            checks = {mid: (3, pt, None) for mid, pt in pts.items()}
            return pts, checks

        if self.mode == "front":
            samples = await self.sorter.sample_front_markers(
                target_ids, box_in_m=self.box_in_m, marker_size_m=self.marker_size_m, timeout_s=timeout_s
            )
        else:
            def detect(bgr, k, d, q):
                normal = camera_floor_normal(q.x, q.y, q.z, q.w)
                if normal is None:
                    return {}
                return detect_markers_drop_points_cam(
                    bgr, k, d, target_ids=target_ids, marker_size_m=self.marker_size_m,
                    drop_offset_m=self.drop_offset_m, floor_normal_cam=normal, upright=self.upright,
                )

            samples = await self.sorter.sample_view(target_ids, detect, timeout_s=timeout_s)
            if self.upright:
                samples = {
                    mid: [(x, y, BOX_RELEASE) for x, y, z in rows if UPRIGHT_MIN_Z_M <= z <= UPRIGHT_MAX_Z_M]
                    for mid, rows in samples.items()
                }
        logger.info("direct_drop_scan_view mode=%s samples=%s", self.mode, {k: len(v) for k, v in samples.items()})
        return resolve_marker_points(samples, target_ids, drop_z=self.drop_z_m, relaxed=self.relaxed)

    async def scan_aruco_targets(
        self,
        target_ids: set[int],
        *,
        timeout_s: float = 3.0,
    ) -> tuple[dict[int, tuple[float, float, float]], dict[int, tuple[int, tuple | None, str | None]]]:
        """Scan ID 0 / ID 3 across primary pose, alternate pitch, and left/right pan if needed."""
        from .collection_geometry import OBSERVE_PULSES

        primary_pose = SCAN_PULSES if self.mode == "floor" else TRAVEL_PULSES
        secondary_pose = OBSERVE_PULSES if self.mode == "floor" else SCAN_PULSES

        if not await self.sorter._move_steps((primary_pose, 1.3)):
            raise RuntimeError("scan_pose_unconfirmed")
        if not await self.sorter._calibrate_fk_offset(primary_pose):
            logger.warning("FK offset calibration unavailable; using zero offset")

        found, checks = await self._scan_single_view(target_ids, timeout_s=timeout_s)
        moved = False
        for view, duration, limit in (
            (secondary_pose, 1.2, min(2.5, timeout_s)),
            ((pan_pulses(20)[0], *primary_pose[1:]), 0.9, 2.0),
            ((pan_pulses(-20)[0], *primary_pose[1:]), 0.9, 2.0),
        ):
            missing = target_ids - found.keys()
            if not missing:
                break
            logger.info("direct_drop_rescan view=%s missing=%s", view, sorted(missing))
            moved = True
            if not await self.sorter._move_steps((view, duration)):
                break
            extra, extra_checks = await self._scan_single_view(missing, timeout_s=limit)
            found.update(extra)
            for mid, info in extra_checks.items():
                if mid in extra or checks.get(mid, (0, None, "samples"))[2] == "samples":
                    checks[mid] = info
        if moved:
            await self.sorter._move_steps((primary_pose, 1.0))

        return found, checks

    def on_box(self, track: dict[str, Any]) -> bool:
        """The box is often seen from above without its marker. Use the positions already scanned."""
        point = self.node.base_point_for_track(track) if self.box_points else None
        return point is not None and any(
            drop_zone(point, box, box_in_m=self.box_in_m) == "box" or math.dist(point[:2], box[:2]) <= self.box_in_m + .02
            for box in self.box_points)

    async def observe_and_pick(
        self,
        available_markers: set[int],
        *,
        forced_material: str | None = None,
        timeout_s: float = 6.0,
        ignore_grip: bool = False,
    ) -> str:
        """Use the real PickExecutor.prepare_view + RobotInputs.grasp_point + PickExecutor.pick."""
        self.last_check = None
        if self.dry_run:
            return forced_material or ("plastic" if 0 in available_markers else "general")

        if not await self.picker.prepare_view(True):
            raise RuntimeError("prepare_observe_view_failed")

        manager = self.node.manager
        seen_seq = manager.track_seq
        saw_tracks = False
        chosen = None
        streak = 0
        deadline = time.monotonic() + timeout_s

        while time.monotonic() < deadline:
            if manager.track_seq == seen_seq:
                manager.tracks_updated.clear()
                try:
                    await asyncio.wait_for(manager.tracks_updated.wait(), max(0.0, deadline - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                continue
            seen_seq = manager.track_seq
            saw_tracks = True
            candidate = select_best_track(
                manager.latest_tracks,
                available_markers,
                base_distance_fn=self.node.base_distance_for_track,
                forced_material=forced_material,
                min_confidence=self.min_confidence,
                exclude_fn=self.on_box,
            )
            if candidate is None:
                continue
            if chosen is not None and chosen["track_id"] == candidate["track_id"]:
                streak += 1
            else:
                streak = 1
            chosen = candidate
            if streak >= 2:
                break

        if not saw_tracks:
            raise RuntimeError("tracks_unavailable")
        if chosen is None:
            raise RuntimeError("no_reachable_trash_found")

        # Reuse real RobotInputs.grasp_point() just like JubjubManager._pick_target().
        pick_target = chosen.copy()
        axis_angle = None
        grasp = await self.node.grasp_point(chosen)
        if grasp is not None:
            position, axis_angle, width = grasp
            for key in ("odom_x", "odom_y", "odom_z", "odom_axis"):
                pick_target.pop(key, None)
            pick_target.update(position)
            logger.info(
                "direct_drop_grasp_surface track_id=%s width_m=%.3f axis_deg=%.1f",
                chosen["track_id"], width, math.degrees(axis_angle) % 180,
            )
        else:
            logger.info(
                "direct_drop_grasp_fallback track_id=%s reason=%s",
                chosen["track_id"], getattr(self.node, "last_grasp_failure", None),
            )

        print(
            f"  실제 PickExecutor.pick() 호출: {pick_target['material']} "
            f"(track={pick_target['track_id']}, conf={pick_target['confidence']:.2f})",
            flush=True,
        )
        ok, reason = await self.picker.pick(pick_target, grasp_axis_map=axis_angle)
        if not ok:
            raise RuntimeError(f"pick_failed:{reason}")

        contact = getattr(self.picker, "pick_contact", None)
        logger.info("direct_drop_pick_complete contact_pulse=%s limit=%s", contact, PICK_HELD_MAX_PULSE)
        if not ignore_grip and (contact is None or contact > PICK_HELD_MAX_PULSE):
            raise RuntimeError(f"grasp_unconfirmed:pulse={contact}")
        return pick_target["material"]

    async def hand_feed_object(self, *, wait_s: float = 3.0, ignore_grip: bool = False) -> None:
        """Use real PickExecutor.move_gripper to open, wait for placement, and close."""
        if self.dry_run:
            return
        if not await self.sorter._move_steps((TRAVEL_PULSES, 1.2)):
            raise RuntimeError("hand_feed_pose_failed")
        opened = await self.picker.move_gripper(GRIPPER_OPEN_PULSE)
        print(f"집게 열림 (실측 펄스={opened}). {wait_s:.0f}초 안에 물체를 넣어주세요...", flush=True)
        await asyncio.sleep(wait_s)
        closed = await self.picker.move_gripper(GRIPPER_CLOSE_PULSE)
        print(f"집게 닫힘 (실측 펄스={closed})", flush=True)
        if closed <= 155:
            raise RuntimeError("gripper_not_closed")
        if not ignore_grip and closed > PICK_HELD_MAX_PULSE:
            raise RuntimeError(f"hand_grip_unconfirmed:pulse={closed}")

    async def drop_at_point(
        self,
        drop_xyz: tuple[float, float, float],
        drop_pulses: tuple[int, ...],
    ) -> bool:
        """Move directly to the scanned ArUco drop point, open via PickExecutor.move_gripper, and retract."""
        approach_xyz = (drop_xyz[0], drop_xyz[1], min(0.30, drop_xyz[2] + 0.06))
        approach_pulses = await self.solve_drop_ik(approach_xyz)

        before = self.sorter.drop_zone_items(drop_xyz, box_in_m=self.box_in_m)
        move_to_drop: list[tuple[tuple[int, ...], float]] = [(TRAVEL_PULSES, 1.4)]
        if approach_pulses is not None:
            move_to_drop.append((approach_pulses, 1.4))
        move_to_drop.append((drop_pulses, 1.4))
        if not await self.sorter._move_steps(*move_to_drop):
            raise RuntimeError("drop_approach_motion_failed")

        if self.dry_run:
            await self.sorter._move_steps((GRIPPER_OPEN_PULSE, 0.7))
        else:
            opened = await self.picker.move_gripper(GRIPPER_OPEN_PULSE)
            logger.info("direct_drop_released gripper_pulse=%s", opened)

        retract: list[tuple[tuple[int, ...], float]] = []
        if approach_pulses is not None:
            retract.append((approach_pulses, 1.0))
        retract.append((TRAVEL_PULSES, 1.4))
        if not await self.sorter._move_steps(*retract):
            raise RuntimeError("drop_retract_failed")
        if self.mode == "front":
            self.last_check = await self.sorter.confirm_drop(drop_xyz, before, box_in_m=self.box_in_m)
        return True


async def _run_cli(args: argparse.Namespace) -> int:
    import rclpy
    from .main import spin_ros
    from .pick_executor import PickExecutor

    rclpy.init()
    manager = StationaryManagerStub()
    node = create_stationary_inputs(manager)
    picker = PickExecutor(node)

    tester = DirectDropTester(
        node,
        picker,
        mode=args.mode,
        marker_size_m=args.marker_size,
        drop_offset_m=args.drop_offset,
        box_in_m=args.box_in,
        drop_z_m=args.drop_z,
        dry_run=args.dry_run,
        relaxed=args.relaxed,
    )

    spin_task = asyncio.create_task(spin_ros(node, keep_going=True))
    try:
        await tester.wait_hardware_ready(timeout_s=3.0)
        wanted_ids = (
            {marker_id_for_material(args.material)}
            if args.drop_only and args.material
            else set(MARKER_FOR_SIDE.values())
        )
        print(
            f"[1단계] ArUco 스캔 시작 (mode={args.mode}, ids={sorted(wanted_ids)}, "
            f"marker_size={args.marker_size*100:.1f}cm, offset={args.drop_offset*100:.1f}cm, "
            f"drop_z={tester.drop_z_m*100:.1f}cm, relaxed={args.relaxed})",
            flush=True,
        )
        points, checks = await tester.scan_aruco_targets(wanted_ids, timeout_s=args.timeout)
        if args.mode == "front":
            tester.box_points = list(points.values())
        for mid, (count, raw, reason) in sorted(checks.items()):
            print(" ", format_marker_status(mid, count, raw, reason, mode=args.mode), flush=True)

        planned_drops: dict[int, tuple[int, ...]] = {}
        for mid, xyz in sorted(points.items()):
            pulses = await tester.solve_drop_ik(xyz)
            if pulses is None:
                print(f"  ID {mid}: 투하점 {tuple(round(v, 3) for v in xyz)} IK 계산 실패", flush=True)
            else:
                planned_drops[mid] = pulses
                print(
                    f"  ID {mid}: 투하점 앞 {xyz[0]*100:.1f}cm "
                    f"{'왼쪽' if xyz[1] >= 0 else '오른쪽'} {abs(xyz[1])*100:.1f}cm "
                    f"높이 {xyz[2]*100:.1f}cm -> IK 통과 {pulses}",
                    flush=True,
                )

        if args.scan_only:
            return 0 if planned_drops else 2

        if not planned_drops:
            print("실패: 투하 가능한 ArUco 마커(ID 0/3)를 찾지 못했습니다.", flush=True)
            return 2

        if args.drop_only:
            material = args.material or ("plastic" if 0 in planned_drops else "general")
            mid = marker_id_for_material(material)
            if mid not in planned_drops:
                print(f"실패: 선택한 재질({material})의 마커 ID {mid}가 스캔되지 않았습니다.", flush=True)
                return 2
            print(f"[2단계] 손으로 물려주기 ({material} -> ArUco ID {mid})", flush=True)
            await tester.hand_feed_object(wait_s=args.hand_wait, ignore_grip=args.ignore_grip)
        else:
            print("[2단계] 기존 PickExecutor.pick()으로 줍기 시작 (옆 바구니 생략)", flush=True)
            try:
                material = await tester.observe_and_pick(
                    set(planned_drops.keys()),
                    forced_material=args.material,
                    timeout_s=args.timeout + 2.0,
                    ignore_grip=args.ignore_grip,
                )
            except RuntimeError as exc:
                if str(exc) == "tracks_unavailable":
                    print(
                        "실패: /trash_tracks 토픽이 들어오지 않습니다.\n"
                        "  ros2 launch jubjub_robot jubjub_robot.launch.py model_path:=\"$JUBJUB_MODEL_PATH\" start_client:=false 를 먼저 실행하세요.",
                        flush=True,
                    )
                    return 2
                raise
            mid = marker_id_for_material(material)

        print(f"[3단계] ArUco ID {mid} ({material}) 위치로 직접 투하 시작", flush=True)
        await tester.drop_at_point(points[mid], planned_drops[mid])
        result = {"confirmed": "상자 안에 들어간 것을 확인했습니다.",
                  "missed": "상자 밖에 떨어졌습니다."}.get(tester.last_check, "상자 안은 확인하지 못했습니다. 직접 확인하세요.")
        print(f"투하 동작 완료: {material} -> ArUco ID {mid}. {result}", flush=True)
        return 3 if tester.last_check == "missed" else 0
    finally:
        if getattr(picker, "_observe_timer", None) is not None:
            node.destroy_timer(picker._observe_timer)
            picker._observe_timer = None
        if not tester.sorter._motion_fault:
            try:
                await tester.sorter._move_steps((TRAVEL_PULSES, 1.3))
            except Exception:
                pass
        spin_task.cancel()
        await asyncio.gather(spin_task, return_exceptions=True)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="기존 PickExecutor.pick() + BinSorter ArUco를 직접 호출해 바구니 없이 바로 투하하는 단독 테스트"
    )
    parser.add_argument(
        "--mode",
        choices=("front", "floor", "upright"),
        default="front",
        help="마커 배치: front(상자 앞면 부착, 기본) / floor(바닥에 눕히기) / upright(상자 뒷벽 부착)",
    )
    parser.add_argument(
        "--marker-size",
        type=float,
        default=MARKER_SIZE_M,
        help="인쇄된 ArUco 검은 사각형 한 변의 실제 길이(m). 기본 0.05 (5cm)",
    )
    parser.add_argument(
        "--box-in",
        type=float,
        default=FRONT_BOX_IN_M,
        help="front 모드에서 앞면 마커보다 상자 안쪽(+X 방향)으로 밀어 넣는 거리(m). 기본 0.06 (6cm)",
    )
    parser.add_argument(
        "--drop-offset",
        type=float,
        default=0.0,
        help="floor 모드에서 마커 중심 -> 글씨(-Y) 방향 오프셋(m). 기본 0.0(마커 바로 위), 종이 매트는 0.11",
    )
    parser.add_argument(
        "--drop-z",
        type=float,
        default=None,
        help="투하 높이(m). 미지정 시 floor=0.13m, upright=0.22m",
    )
    parser.add_argument(
        "--material",
        choices=VALID_MATERIALS,
        default=None,
        help="대상 재질 강제 지정 (plastic/can -> ID 0, general/glass -> ID 3)",
    )
    parser.add_argument("--scan-only", action="store_true", help="ArUco 스캔 + 투하 IK 검증만 실행")
    parser.add_argument("--drop-only", action="store_true", help="줍기 생략, 손으로 물려준 뒤 바로 투하")
    parser.add_argument("--hand-wait", type=float, default=3.0, help="--drop-only 시 물체 넣어줄 대기 시간(초)")
    parser.add_argument("--ignore-grip", action="store_true", help="집게 피드백 검사를 무시하고 투하까지 강제 진행")
    parser.add_argument(
        "--relaxed",
        action="store_true",
        help="마커 높이(z) 검사를 무시하고, 팔 도달 한계(27.5cm) 밖이면 같은 방향 끝점으로 보정해 투하",
    )
    parser.add_argument("--timeout", type=float, default=4.0, help="스캔/탐지 대기 시간(초)")
    parser.add_argument("--dry-run", action="store_true", help="실제 서보 이동 없이 흐름만 확인")
    return parser


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    args = build_parser().parse_args()
    raise SystemExit(asyncio.run(_run_cli(args)))


if __name__ == "__main__":
    main()
