"""Home ArUco 2-bin sorting (ID 0: plastic/can left bin, ID 3: general/glass right bin).

Box667 uses upright 50 mm markers behind the boxes. Floor geometry remains
available to offline callers. Live scans require vertical markers.
"""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import math
import os
import statistics
import sys
import time
from typing import Iterable

import numpy as np

from .robot_types import LIDAR_FAULTS
from .bin_clearance import Clearance, tip as clearance_tip, validate as validate_clearance, segment as clearance_segment
from .collection_geometry import (
    FRONT_BOX_DEPTH_M, FRONT_BOX_HEIGHT_M, FRONT_BOX_WIDTH_M,
    GRIPPER_HELD_MAX_PULSE, MAX_FK_OFFSET_M, OBSERVE_PULSES, PICK_HELD_MAX_PULSE, SCAN_PULSES, TRAVEL_PULSES)

logger = logging.getLogger(__name__)

# ===== 현장 실측 튜닝 상수 (필요 시 여기 숫자만 조정) =====
MARKER_SIZE_M = 0.05          # 인쇄 마커 검은 사각형 한 변 (50 mm)
MARKER_TO_DROP_M = 0.11       # 마커 중심 → 글씨 쪽(-Y, 투하 구역 중앙) 거리 (11 cm)
DROP_HEIGHT_Z_M = 0.13        # 바닥 위 투하 높이 (+Z, 13 cm)
MIN_DROP_Z_M = 0.12           # 바닥/테두리 충돌 방지 최소 투하 높이
MAX_ARM_REACH_M = 0.285       # 팔 최대 도달 안전 클램핑 반경 (실측 한계 30 cm)
MAX_ITEMS_PER_BIN = 5
# Preserve the marker-relative paper target; move the base instead of shifting XY.
MAX_DROP_SHIFT_M = 0.0
MAX_DROP_APPROACH_RANGE_M = 1.2  # base_footprint horizontal distance to the drop target
MAX_DROP_APPROACH_STEPS = 6
MAX_DROP_APPROACH_TRAVEL_M = 1.2
MAX_DROP_APPROACH_SECONDS = 90.
MAX_DROP_TARGET_DRIFT_M = .08  # consistency veto, not a claim of positioning accuracy
MARKER_SCATTER_M = .020
BOX_DEPTH = .25
BOX_GAP = .01
BOX_INSET = .05
BOX_RIM = .11
BOX_RELEASE = .22
BOX_MIN_X = .25  # front edge at least 20 cm ahead for a square-on approach
BOX_AIM = .267
BOX_FINAL_AIM = .271
BOX_EDGE_BAND = .008
FRONT_BOX_IN_M = .06
FRONT_MIN_DROP_X_M = .14
FRONT_DIRECT_AIM_X = .23
FRONT_DIRECT_REACH_M = .275
FRONT_REACH_SHORTFALL_M = .03  # 상자 중심보다 이만큼 앞에 놓아도 상자 안이에요 (중심은 앞면에서 6cm)
RETURN_SIGHTING_MAX_AGE_S = 45.
RETURN_SIGHTING_MAX_MOVE_M = 1.2
RETURN_SIGHTING_MAX_TURN_DEG = 100.
MAX_MARKER_BACKUPS = 2         # 마커가 안 보일 때 10cm씩 물러나 다시 찾는 횟수
MAX_BLIND_APPROACH_M = .50     # 마커를 마지막으로 본 뒤 오도메트리만 믿고 움직일 수 있는 거리


def box_recheck_needed(point):
    return (point is not None and point[2] == BOX_RELEASE and
            (BOX_MIN_X-BOX_EDGE_BAND <= point[0] < BOX_MIN_X or
             MAX_ARM_REACH_M < math.hypot(*point[:2]) <= MAX_ARM_REACH_M+BOX_EDGE_BAND))


def confirmed_box_axis(pairs, mid, point):
    # Only pairs from a single camera capture count. Do not merge pan poses.
    units = []
    for pair in pairs:
        if (marker_layout_issue(pair) or math.dist(pair[mid], point) > MARKER_SCATTER_M):
            continue
        dx, dy = pair[0][0]-pair[3][0], pair[0][1]-pair[3][1]
        span = math.hypot(dx, dy)
        if .14 <= span <= .60 and dy/span >= math.cos(math.radians(30)):
            units.append((dy/span, -dx/span))
    if len(units) < 3:
        return None
    u, v = map(statistics.median, zip(*units))
    length = math.hypot(u,v)
    axis = (u/length,v/length)
    if any(math.dist(axis, observed) > .075 for observed in units):
        return None
    return axis


def box_drop_candidates(point, axis):
    # No lateral displacement: inner box width and object width are not measured.
    # Height changes apply only to the IK waypoint, never to the observed marker.
    x,y,z = point
    yield point,60.
    if (z != BOX_RELEASE or x < BOX_MIN_X or math.hypot(x,y) > MAX_ARM_REACH_M):
        return
    if axis is not None:
        for depth in (.012,.022):
            deeper = (x+depth*axis[0],y+depth*axis[1],z)
            if (math.hypot(*deeper[:2]) <= MAX_ARM_REACH_M and
                    BOX_INSET+depth <= BOX_DEPTH-.05):
                yield deeper,60.
    yield (x,y,z+.008),57.
    yield (x,y,z+.005),63.



# 14 cm nominal width. Reserve 4 cm between the reference tip and
# the nominal rim, including payload extent and camera/placement error.
BOX_WIDTH = .14
BOX_EDGE_RESERVE = .040
PAIR_AIM = .254


def pair_frame(points):
    if set(points) != {0, 3} or any(len(p) != 3 or not all(map(math.isfinite,p))
            or p[2] != BOX_RELEASE or math.hypot(*p[:2]) > MAX_DROP_APPROACH_RANGE_M
            for p in points.values()) or marker_layout_issue(points):
        return None
    a, b = points[0], points[3]
    dx, dy = a[0]-b[0], a[1]-b[1]
    span = math.hypot(dx,dy)
    if not BOX_WIDTH <= span <= .60 or dy/span < math.cos(math.radians(30)):
        return None
    return ((a[0]+b[0])/2, (a[1]+b[1])/2), (dy/span,-dx/span), span


def center_step(points):
    """Use two stable observations for navigation only. Reacquire before release."""
    frame = pair_frame(points)
    if frame is None:
        return None
    (x,y), (u,v), span = frame
    if (min(p[0] for p in points.values()) < BOX_MIN_X or
            x*u+y*v < PAIR_AIM or
            math.hypot(PAIR_AIM, span/2-BOX_WIDTH/2+BOX_EDGE_RESERVE) > MAX_ARM_REACH_M):
        return None
    dx,dy = x-u*PAIR_AIM, y-v*PAIR_AIM
    length = math.hypot(dx,dy)
    if dx < 0 or length < .08:
        return None
    # Do not leave a residual shorter than the controller's minimum step.
    scale = 1. if length <= .199 else min(.199/length, .5 if length < .28 else 1.)
    return dx*scale, dy*scale, math.atan2(v,u)


def inside_box(xyz, raw, axis):
    return (xyz[0] >= BOX_MIN_X and math.hypot(*xyz[:2]) <= MAX_ARM_REACH_M
            and within_opening(xyz, raw, axis))


def within_opening(xyz, raw, axis):
    # Reach limits constrain commands. Measured FK must clear the actual rim.
    u,v = axis
    dx,dy = xyz[0]-raw[0],xyz[1]-raw[1]
    depth = BOX_INSET + dx*u + dy*v
    return (BOX_EDGE_RESERVE <= depth <= BOX_DEPTH-BOX_EDGE_RESERVE
            and abs(dy*u-dx*v) <= BOX_WIDTH/2-BOX_EDGE_RESERVE)


def interior_points(raw, axis, mid):
    """Find an interior landing point, without changing measured marker coordinates."""
    u,v = axis
    sign = -1 if mid == 0 else 1
    choices = []
    for depth in (0., -.004, -.008, .004, .008):
        for mm in range(0,30,2):
            lateral = sign*mm*.001
            pt = (raw[0]+depth*u-lateral*v, raw[1]+depth*v+lateral*u, BOX_RELEASE)
            if inside_box(pt,raw,axis):
                # Prefer at least 2 mm of reach reserve, then minimum displacement.
                choices.append(pt)
    return sorted(choices,key=lambda pt: (
        max(0., math.hypot(*pt[:2])-(MAX_ARM_REACH_M-.002)),
        math.dist(pt,raw)+abs(pt[0]-raw[0])))


def box_step(points):
    """Align one loaded side at a time if both centres cannot fit in arm reach."""
    if not points or (len(points)>1 and marker_layout_issue(points)):
        return None
    if any(not all(map(math.isfinite,p)) or p[2]!=BOX_RELEASE or p[0]<BOX_MIN_X
           or math.hypot(*p[:2])>MAX_DROP_APPROACH_RANGE_M for p in points.values()):
        return None
    x,y,_ = min(points.values(), key=lambda p:math.hypot(*p[:2]))
    if math.hypot(x,y)<=MAX_ARM_REACH_M:
        return None
    # Only change a single-box final translation that can finish on-axis.
    # Intermediate/short steps and multi-box approaches retain their old budgets.
    if len(points)==1 and x > BOX_FINAL_AIM:
        final_dx = x-BOX_FINAL_AIM
        if .08 <= math.hypot(final_dx,y) and math.hypot(x-BOX_AIM,y) <= .199:
            return final_dx,y
    dx=min(.20,max(0.,min(p[0] for p in points.values())-BOX_AIM))
    dy=math.copysign(min(abs(y),math.sqrt(max(0.,.20**2-dx**2))),y)
    if math.hypot(dx,dy)<.08:
        # A short forward request must not overshoot the box front.
        if min(p[0] for p in points.values())>=BOX_MIN_X+.07:
            return .07,0.
        # The controller requires an 8 cm translation. Use a diagonal only
        # when it reduces the target radius and keeps the same front margin.
        dy=math.copysign(math.sqrt(.081**2-dx**2),y)
        if math.hypot(x-dx,y-dy)<math.hypot(x,y)-.005:
            return dx,dy
        return None
    scale=min(1.,.199/math.hypot(dx,dy))
    return dx*scale,dy*scale

GRIPPER_OPEN_PULSE = 130
GRIPPER_CLOSE_PULSE = 665
# 645–660 can overlap empty feedback. Keep the image and release checks.

# 2종 마커 매핑: 좌측 바구니(plastic/can) -> ID 0, 우측 바구니(general/glass) -> ID 3
BIN_OF: dict[str, str] = {
    "plastic": "left",
    "can": "left",
    "general": "right",
    "glass": "right",
}
MARKER_FOR_SIDE: dict[str, int] = {
    "left": 0,   # ID 0: 플라스틱
    "right": 3,  # ID 3: 일반 쓰레기
}

# 바구니별 팔 자세 2단계: (바구니 턱 위 안전높이 hover z≈18.7cm, 안쪽 중앙 집기 pick z≈12.0cm)
BIN_ARM_PULSES: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "left":  ((808, 553, 80, 138, 500), (808, 465, 36, 228, 500)),
    "right": ((192, 553, 80, 138, 500), (192, 465, 36, 228, 500)),
}

# 바구니 내부 3지점 스윕 (중앙 x=3.2cm / 앞쪽 x=6.2cm / 뒤쪽 x=0.2cm, 모두 y=±11.2cm, z=12.0cm)
BIN_PICK_SWEEP_PULSES: dict[str, dict[str, tuple[int, ...]]] = {
    "left": {
        "center": (808, 465, 36, 228, 500),
        "front":  (754, 446, 58, 225, 500),
        "rear":   (871, 474, 26, 229, 500),
    },
    "right": {
        "center": (192, 465, 36, 228, 500),
        "front":  (246, 446, 58, 225, 500),
        "rear":   (129, 474, 26, 229, 500),
    },
}

# 모의 실행 전용. 실제 배출은 마커 위치와 IK가 모두 확인된 경우만 허용한다.
FALLBACK_DROP_PULSES: dict[str, tuple[int, ...]] = {
    "left":  (620, 352, 255, 206, 500),
    "right": (380, 352, 255, 206, 500),
}
# ============================================================


def clamp_to_arm_reach(
    xyz: tuple[float, float, float],
    *,
    max_reach: float = MAX_ARM_REACH_M,
    min_z: float = MIN_DROP_Z_M,
) -> tuple[float, float, float]:
    """Keep target inside horizontal arm reach while preserving bearing and safe z."""
    x, y, z = (float(xyz[0]), float(xyz[1]), float(xyz[2]))
    radial = math.hypot(x, y)
    if radial > max_reach and radial > 1e-6:
        scale = max_reach / radial
        x *= scale
        y *= scale
    return (x, y, max(min_z, z))


def camera_floor_normal(x, y, z, w):
    """Third row of the optical-to-base rotation, i.e. base +Z in the camera frame."""
    norm = math.hypot(x, y, z, w)
    if not math.isfinite(norm) or norm < 1e-6:
        return None
    x, y, z, w = (value / norm for value in (x, y, z, w))
    return np.array([2 * (x*z - w*y), 2 * (y*z + w*x), 1 - 2 * (x*x + y*y)])


_COS_20_DEG = math.cos(math.radians(20))
_SIN_20_DEG = math.sin(math.radians(20))
_COS_25_DEG = math.cos(math.radians(25))
_COS_30_DEG = math.cos(math.radians(30))
_ARUCO_CACHE: tuple[object, object, object, object] | None = None


def _get_aruco_detectors(cv2):
    """Lazily cache DICT_4X4_50 dictionary and primary/upscale detectors."""
    global _ARUCO_CACHE
    if _ARUCO_CACHE is None:
        aruco = cv2.aruco
        dictionary = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
        if hasattr(aruco, "ArucoDetector"):
            base_detector = aruco.ArucoDetector(dictionary, aruco.DetectorParameters())
            up_params = aruco.DetectorParameters()
            up_params.adaptiveThreshWinSizeStep = 4
            up_params.adaptiveThreshConstant = 10
            up_detector = aruco.ArucoDetector(dictionary, up_params)
            _ARUCO_CACHE = (dictionary, base_detector, up_detector, None)
        else:
            up_params = aruco.DetectorParameters_create()
            up_params.adaptiveThreshWinSizeStep = 4
            up_params.adaptiveThreshConstant = 10
            _ARUCO_CACHE = (dictionary, None, None, up_params)
    return _ARUCO_CACHE


def _find_markers(image, allowed):
    """Return ({id: 1x4x2 corners}, ambiguous ids), upscaling once if a wanted id is missing."""
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    dictionary, base_detector, up_detector, up_params = _get_aruco_detectors(cv2)
    found: dict[int, np.ndarray] = {}
    ambiguous: set[int] = set()

    def collect(corners, ids, scale):
        seen = set()
        if ids is None:
            return
        for mid, corner in zip(ids.flatten(), corners):
            mid = int(mid)
            if mid in seen:
                ambiguous.add(mid)
            seen.add(mid)
            adjusted = (corner + .5) / scale - .5
            if mid in found and np.linalg.norm(found[mid].mean(axis=1) - adjusted.mean(axis=1)) > 5.:
                ambiguous.add(mid)
            found.setdefault(mid, adjusted)

    if base_detector is not None:
        corners, ids, _ = base_detector.detectMarkers(gray)
    else:
        corners, ids, _ = cv2.aruco.detectMarkers(gray, dictionary)
    collect(corners, ids, 1.)
    # The small, foreshortened labels near the edge often miss at 640x360.
    if not allowed.issubset(found):
        large = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        if up_detector is not None:
            corners, ids, _ = up_detector.detectMarkers(large)
        else:
            corners, ids, _ = cv2.aruco.detectMarkers(large, dictionary, parameters=up_params)
        collect(corners, ids, 2.)
    return found, ambiguous


def box_marker_centers(image) -> list[tuple[float, float]]:
    """Image centers of the drop-box markers visible in this frame."""
    wanted = set(MARKER_FOR_SIDE.values())
    found, _ = _find_markers(image, wanted)
    return [tuple(float(v) for v in found[mid].reshape(4, 2).mean(axis=0)) for mid in wanted & found.keys()]


def drop_zone(point, drop_xyz, *, box_in_m: float = FRONT_BOX_IN_M) -> str | None:
    """Place a base_footprint item relative to the front-marker box: "box", "floor", or None if unclear."""
    bearing = math.atan2(drop_xyz[1], drop_xyz[0])
    dx, dy = point[0] - drop_xyz[0], point[1] - drop_xyz[1]
    along = dx * math.cos(bearing) + dy * math.sin(bearing) + box_in_m  # from the marker face
    across = abs(dy * math.cos(bearing) - dx * math.sin(bearing))
    margin = .02
    if (margin <= along <= FRONT_BOX_DEPTH_M and across <= FRONT_BOX_WIDTH_M / 2
            and -.03 <= point[2] <= FRONT_BOX_HEIGHT_M + .06):
        return "box"
    outside = (along < -margin or along > FRONT_BOX_DEPTH_M + 2 * margin
               or across > FRONT_BOX_WIDTH_M / 2 + 2 * margin)
    if outside and point[2] <= .10 and math.hypot(dx, dy) <= .45:
        return "floor"
    return None


def _camera_valid(camera_matrix, dist_coeffs):
    return (camera_matrix.shape == (3, 3) and np.isfinite(camera_matrix).all()
            and min(camera_matrix[0, 0], camera_matrix[1, 1]) > 0 and np.isfinite(dist_coeffs).all())


def _marker_object_points(marker_size_m):
    # OpenCV ArUco corner order: TL, TR, BR, BL (+X right, +Y up/far, +Z out of marker)
    half = marker_size_m / 2.0
    return np.array([[-half, half, 0.], [half, half, 0.], [half, -half, 0.], [-half, -half, 0.]],
                    dtype=np.float64)


def detect_marker_centers_cam(
    bgr_image: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    *,
    target_ids: Iterable[int] = (0, 3),
    marker_size_m: float = MARKER_SIZE_M,
) -> tuple[dict[int, tuple[float, float, float]], set[int]]:
    """Detect DICT_4X4_50 markers and return camera-frame centers (tvec) without orientation filters."""
    import cv2

    allowed = set(target_ids)
    found, _ = _find_markers(bgr_image, allowed)
    centers: dict[int, tuple[float, float, float]] = {}
    if not found or not _camera_valid(camera_matrix, dist_coeffs):
        return centers, set(found)
    obj_pts = _marker_object_points(marker_size_m)
    pnp_flag = getattr(cv2, "SOLVEPNP_IPPE_SQUARE", cv2.SOLVEPNP_ITERATIVE)
    for mid in allowed & found.keys():
        img_pts = found[mid].reshape(4, 2).astype(np.float64)
        ok, _, tvec = cv2.solvePnP(obj_pts, img_pts, camera_matrix, dist_coeffs, flags=pnp_flag)
        if not ok:
            continue
        center = tuple(float(v) for v in tvec.reshape(3))
        if all(math.isfinite(v) for v in center) and 0.05 <= center[2] <= 2.5:
            centers[mid] = center
    return centers, set(found)


def pan_pulses(degrees: float) -> tuple[int, ...]:
    """Travel view rotated about the arm base (1000 pulses = 240 deg)."""
    return (TRAVEL_PULSES[0] + round(degrees * 1000 / 240), *TRAVEL_PULSES[1:])


def front_marker_drop_point(
    marker_base_xyz: tuple[float, float, float],
    *,
    box_in_m: float = FRONT_BOX_IN_M,
    drop_z_m: float = BOX_RELEASE,
) -> tuple[float, float, float] | None:
    """Shift a front-mounted box marker inward (+box_in_m away from robot) at safe box-rim drop height."""
    mx, my, mz = marker_base_xyz
    if not all(math.isfinite(v) for v in (mx, my, mz)) or mx <= 0.0:
        return None
    radius = math.hypot(mx, my)
    if radius < 1e-6:
        return None
    dx = mx + box_in_m * (mx / radius)
    dy = my + box_in_m * (my / radius)
    return (dx, dy, max(MIN_DROP_Z_M, float(drop_z_m)))


def front_box_approach_step(point: tuple[float, float, float] | None) -> tuple[float, float] | None:
    """Compute one bounded base translation to bring a front-mounted box drop point into arm reach."""
    if point is None or len(point) != 3 or not all(math.isfinite(v) for v in point):
        return None
    x, y, _ = point
    radius = math.hypot(x, y)
    if radius > MAX_DROP_APPROACH_RANGE_M + 1e-9:
        return None
    if x < FRONT_MIN_DROP_X_M:
        back = min(0.10, max(0.05, FRONT_DIRECT_AIM_X - x))
        return (-back, 0.0)
    if radius <= FRONT_DIRECT_REACH_M:
        return None
    dx = max(0.0, x - FRONT_DIRECT_AIM_X)
    dy = y
    dist = math.hypot(dx, dy)
    if dist < 0.08:
        if x >= FRONT_MIN_DROP_X_M + 0.07:
            return (0.07, 0.0)
        return None
    scale = min(1.0, 0.195 / dist)
    return (dx * scale, dy * scale)


def shift_by_odom(point, seen, now, *, max_move=MAX_BLIND_APPROACH_M, max_turn_deg=15.) -> tuple[float, float, float] | None:
    """Move a base_footprint point seen at odom pose `seen` into the base frame at odom pose `now`."""
    dx, dy = now["x"] - seen["x"], now["y"] - seen["y"]
    turn = math.remainder(now["yaw"] - seen["yaw"], 2 * math.pi)
    if (not all(math.isfinite(v) for v in (dx, dy, turn))
            or math.hypot(dx, dy) > max_move or abs(turn) > math.radians(max_turn_deg)):
        return None
    c, s = math.cos(seen["yaw"]), math.sin(seen["yaw"])
    x, y = point[0] - (dx * c + dy * s), point[1] - (-dx * s + dy * c)
    c, s = math.cos(turn), math.sin(turn)
    return x * c + y * s, -x * s + y * c, point[2]


def detect_markers_drop_points_cam(
    bgr_image: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    *,
    target_ids: Iterable[int] = (0, 3),
    marker_size_m: float = MARKER_SIZE_M,
    drop_offset_m: float = MARKER_TO_DROP_M,
    drop_height_m: float = DROP_HEIGHT_Z_M,
    floor_normal_cam: np.ndarray | None = None,
    upright: bool = False,
) -> dict[int, tuple[float, float, float]]:
    """Detect DICT_4X4_50 markers and compute each drop center in camera optical frame."""
    import cv2

    if not _camera_valid(camera_matrix, dist_coeffs):
        return {}
    if upright and floor_normal_cam is None:
        return {}
    normal = None
    if floor_normal_cam is not None:
        normal = np.asarray(floor_normal_cam, dtype=np.float64)
        normal_norm = float(np.linalg.norm(normal))
        if normal.shape != (3,) or not np.isfinite(normal).all() or normal_norm < 1e-6:
            return {}
        normal = normal / normal_norm

    allowed = set(target_ids)
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY) if bgr_image.ndim == 3 else bgr_image
    found, ambiguous = _find_markers(gray, allowed)
    if not found:
        return {}

    obj_pts = _marker_object_points(marker_size_m)
    local_drop = np.array([[0.0], [-drop_offset_m], [drop_height_m]], dtype=np.float64)
    pnp_flag = getattr(cv2, "SOLVEPNP_IPPE_SQUARE", cv2.SOLVEPNP_ITERATIVE)
    subpix_criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 20, .01)

    results: dict[int, tuple[float, float, float]] = {}
    wall = {}
    for mid, corner in found.items():
        if mid not in allowed or mid in ambiguous:
            continue
        img_pts = corner.reshape(4, 2).astype(np.float64)
        # A one-pixel error on a small foreshortened label gets amplified
        # by the 11 cm offset. Limit how far a highlight can pull a corner.
        refined = cv2.cornerSubPix(gray, img_pts.astype(np.float32), (2, 2), (-1, -1), subpix_criteria)
        if np.max(np.linalg.norm(refined - img_pts, axis=1)) <= 2.5:
            img_pts = refined.astype(np.float64)
        # Planar PnP can return two poses. A low image error alone may
        # select the flipped plane. The labels lie flat on the ground.
        ok, rvecs, tvecs, errors = cv2.solvePnPGeneric(
            obj_pts, img_pts, camera_matrix, dist_coeffs, flags=pnp_flag)
        if not ok or errors is None:
            continue
        poses = []
        for rvec, tvec, error in zip(rvecs, tvecs, errors.flatten()):
            if not np.isfinite(error) or error > 1.5 or tvec.ravel()[2] <= 0:
                continue
            rotation, _ = cv2.Rodrigues(rvec)
            if upright:
                if (abs(normal @ rotation[:, 2]) > _SIN_20_DEG
                        or normal @ rotation[:, 1] < _COS_25_DEG
                        or rotation[:, 2] @ tvec.ravel() >= 0):
                    continue
            elif normal is not None and normal @ rotation[:, 2] < _COS_20_DEG:
                continue
            poses.append((float(error), rotation, tvec))
        if not poses:
            continue
        _, rot, tvec = min(poses, key=lambda item: item[0])
        if upright:
            wall[mid] = (tvec.ravel(),rot[:,2])
            continue
        cam_pt = (rot @ local_drop + tvec.reshape(3, 1)).flatten()
        if all(math.isfinite(float(v)) for v in cam_pt) and float(cam_pt[2]) > 0.05:
            results[mid] = (float(cam_pt[0]), float(cam_pt[1]), float(cam_pt[2]))
    if upright:
        # Two co-planar centres provide a longer baseline than a 5 cm square.
        common = None
        if 0 in wall and 3 in wall:
            across = wall[3][0]-wall[0][0]
            common = np.cross(across,normal)
            common_norm = float(np.linalg.norm(common))
            if common_norm < .14 or abs(across @ normal) > .06:
                return {}
            common /= common_norm
        for mid,(center,face) in wall.items():
            outward = face - normal*(face @ normal)
            outward /= np.linalg.norm(outward)
            if common is not None:
                if common @ outward < _COS_25_DEG:
                    continue
                outward = common
            # Keep the observed marker height until transformed to base_footprint.
            target = center + outward*(BOX_DEPTH+BOX_GAP-BOX_INSET)
            if target[2]>.05 and np.isfinite(target).all():
                results[mid]=tuple(map(float,target))
    return results


def marker_assessment(samples):
    """Return the raw consensus, feasible release centre and rejection reason."""
    good = [p for p in samples if len(p) == 3 and all(math.isfinite(v) for v in p)]
    if len(good) < 3:
        return None, None, "samples"
    center = tuple(statistics.median(axis) for axis in zip(*good))
    cluster = [p for p in good if math.dist(p, center) <= MARKER_SCATTER_M]
    if len(cluster) < 3 or len(cluster) * 2 <= len(good):
        return None, None, "scatter"
    point = tuple(statistics.median(axis) for axis in zip(*cluster))
    if point[0] <= 0. or (point[2]!=BOX_RELEASE and abs(point[2] - DROP_HEIGHT_Z_M) > .05):
        return point, None, "geometry"
    if math.hypot(*point[:2]) > MAX_DROP_APPROACH_RANGE_M + 1e-9:
        return point, None, "range"
    feasible = clamp_to_arm_reach(point)
    if math.dist(feasible[:2], point[:2]) > MAX_DROP_SHIFT_M + 1e-9:
        return point, None, "reach"
    return point, feasible, None


def stable_drop_point(samples):
    return marker_assessment(samples)[1]


def scan_consensus(samples):
    """Finish a view early only for release or two tight out-of-reach clusters."""
    raw, point, reason = marker_assessment(samples)
    if point is not None:
        return True
    if reason != "reach" or len(samples) < 6:
        return False
    # Keep both camera poses. Skipping idle time must not make a bad height
    # or a single lucky reading usable as a release position.
    for group in (samples[:3], samples[-3:]):
        center, _, issue = marker_assessment(group)
        if issue != "reach" or math.dist(center, raw) > MARKER_SCATTER_M / 2:
            return False
    return True


def marker_layout_issue(points):
    """For the published mat, the left zone must be left of the right one in base coordinates."""
    if not {0, 3}.issubset(points):
        return "marker_unconfirmed"
    if math.dist(points[0][:2], points[3][:2]) < .12:
        return "drop_zones_overlap"
    if points[0][1] <= points[3][1]:
        return "drop_zones_reversed"
    return None


def drop_approach_offset(points):
    """Choose one <=20 cm progress step; every subsequent step needs a new scan."""
    if not points or (len(points) > 1 and marker_layout_issue(points)):
        return None
    if not all(len(p) == 3 and all(math.isfinite(v) for v in p)
               and p[0] > 0 and abs(p[2] - DROP_HEIGHT_Z_M) <= .05 for p in points.values()):
        return None
    if max(math.hypot(*p[:2]) for p in points.values()) > MAX_DROP_APPROACH_RANGE_M + 1e-9:
        return None
    if max(math.hypot(*p[:2]) for p in points.values()) <= MAX_ARM_REACH_M + MAX_DROP_SHIFT_M:
        return None
    deficit = max(max(0., math.hypot(*p[:2])-MAX_ARM_REACH_M) for p in points.values())
    # Aim near the centre of the arm workspace. Prefer keeping markers in
    # the forward view over a radial approach that can leave them to the side.
    candidates = []
    for i in range(21):
        for j in range(-20, 21):
            dx, dy = i / 100., j / 100.
            step = math.hypot(dx, dy)
            if not .08 <= step <= .20 and not (i == 7 and j == 0):
                continue
            moved = [(x - dx, y - dy) for x, y, _ in points.values()]
            if not all(x >= .185 and math.hypot(x,y) >= .215 for x,y in moved):
                continue
            remaining = max(max(0.,math.hypot(x,y)-MAX_ARM_REACH_M) for x,y in moved)
            if deficit-remaining < min(.025,deficit)-1e-9:
                continue
            # Prefer 23-25 cm forward clearance, then the shortest translation.
            outside = max(max(.23-x, x-.25, 0.) for x,y in moved)
            score = (round(remaining, 6), round(outside, 6),
                     step + .25*abs(dy) + .5*max(abs(x-.24) for x,y in moved))
            candidates.append((score, dx, dy))
    return min(candidates)[1:] if candidates else None


def marker_guidance(mid, count, raw, reason):
    prefix = f"ID {mid}　유효 관측 {count}회"
    if raw is None:
        return prefix + ("　보류　위치 편차가 큽니다." if reason == "scatter"
                         else "　보류　마커 네 모서리, 가림, 시야, 카메라 좌표 변환을 확인하세요.")
    radius = math.hypot(*raw[:2])
    shift = max(0., radius - MAX_ARM_REACH_M)
    detail = f"　중심 반경 {radius*100:.1f}cm　필요 보정 {shift*100:.1f}cm"
    if reason == "reach":
        return prefix + detail + f"　보류　허용 보정 {MAX_DROP_SHIFT_M*100:.1f}cm 초과"
    if reason is not None:
        return prefix + detail + "　보류　바닥 높이와 방향을 확인하세요."
    return prefix + detail + "　위치 검사 통과"


def bin_foreground(image):
    """Saturated non-blue material inside the hover view, excluding the blue basket."""
    import cv2

    h, w = image.shape[:2]
    roi = image[int(h*.2):int(h*.9), int(w*.16):int(w*.84)]
    hue, sat, val = cv2.split(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV))
    return (sat > 95) & (val > 85) & ((hue < 90) | (hue > 140))


def bin_structure_match(before, current):
    """Compare both outer basket bands, allowing contents to move after jaw opening.

    Color content may be hidden by white paper. Return evidence, never a claim
    that the gripper holds a safe load. Strong matches only permit re-observation
    and a new basket sweep after releasing above the basket.
    """
    import cv2

    result = dict(ok=False, shifted=False, corners=0, tracked=0, stationary=0, left=0, right=0)
    if (before is None or current is None or before.shape != current.shape
            or before.ndim != 3 or min(before.shape[:2]) < 100):
        return result
    prior = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
    now = cv2.cvtColor(current, cv2.COLOR_BGR2GRAY)
    # Normalize the pixel tolerance to the recorded 640x360 camera geometry.
    h, w = prior.shape
    if w != 640:
        prior = cv2.resize(prior, (640, round(h * 640 / w)))
        now = cv2.resize(now, (640, round(h * 640 / w)))
    h, w = prior.shape
    mask = np.zeros((h, w), np.uint8)
    mask[int(.45*h):int(.92*h), :int(.20*w)] = 255
    mask[int(.45*h):int(.92*h), int(.80*w):] = 255
    points = cv2.goodFeaturesToTrack(prior, 150, .02, 7, mask=mask)
    if points is None:
        return result
    result['corners'] = len(points)
    dest, valid, errors = cv2.calcOpticalFlowPyrLK(
        prior, now, points, None, winSize=(21, 21), maxLevel=2)
    if dest is None:
        return result
    back, backward_valid, _ = cv2.calcOpticalFlowPyrLK(
        now, prior, dest, None, winSize=(21, 21), maxLevel=2)
    if back is None:
        return result
    tracked = (valid.ravel().astype(bool) & backward_valid.ravel().astype(bool)
               & np.isfinite(dest).all(axis=(1, 2))
               & (np.linalg.norm(points-back, axis=2).ravel() < 1.5)
               & (errors.ravel() < 18))
    stationary = tracked & (np.linalg.norm(points-dest, axis=2).ravel() < 8)
    # A coherent shift on BOTH outer bands at the same commanded hover
    # indicates a disturbed basket or camera, not just an item in the middle.
    if tracked.sum() >= 16:
        flow = (dest-points)[:, 0, :]
        delta = np.median(flow[tracked], axis=0)
        agrees = tracked & (np.linalg.norm(flow-delta, axis=1) <= 4.)
        result['shifted'] = bool(np.linalg.norm(delta) > 12
                                 and agrees.sum() >= .75 * tracked.sum()
                                 and (agrees & (points[:, 0, 0] < .20*w)).sum() >= 5
                                 and (agrees & (points[:, 0, 0] > .80*w)).sum() >= 5)
    result.update(tracked=int(tracked.sum()), stationary=int(stationary.sum()),
                  left=int((stationary & (points[:, 0, 0] < .20*w)).sum()),
                  right=int((stationary & (points[:, 0, 0] > .80*w)).sum()))
    result['ok'] = (result['stationary'] >= 16
                    and result['stationary'] >= .30 * len(points)
                    and result['left'] >= 3 and result['right'] >= 3)
    # Fine, repetitive textures can confuse individual optical-flow points.
    # Only consider an independent large translation shared by both bands.
    if not result['ok'] and not result['shifted'] and len(points) >= 16:
        bands = []
        for x in (0, int(.80*w)):
            roi = np.s_[int(.45*h):int(.92*h), x:x+int(.20*w)]
            a, b = prior[roi].astype(np.float32), now[roi].astype(np.float32)
            if min(a.std(), b.std()) < 6:
                break
            offset, score = cv2.phaseCorrelate(a-a.mean(), b-b.mean())
            if score < .55 or not 12 < math.hypot(*offset) <= 45:
                break
            bands.append(offset)
        result['shifted'] = len(bands) == 2 and math.dist(*bands) <= 3
    return result


def bin_view_restored(before, reopened):
    """Retry a color-occluded grasp only if its original target is visible again."""
    import cv2

    if before is None or reopened is None or before.shape != reopened.shape:
        return False

    def coverage(frame):
        mask = bin_foreground(frame).astype(np.float32)
        return cv2.resize(mask, (16, 12), interpolation=cv2.INTER_AREA)

    prior, now = coverage(before), coverage(reopened)
    area = float(prior.sum())
    if area < 0.08 * prior.size or not 0.6 * area <= now.sum() <= 1.6 * area:
        return False
    return bool(np.minimum(prior, now).sum() >= 0.5 * area)


def bin_change_visible(before, after):
    """Conservative same-hover comparison. No change is not a successful drop."""
    import cv2

    if before is None or after is None or before.shape != after.shape:
        return False
    color = bin_foreground(before).mean()
    if color >= 0.08:
        if bin_foreground(after).mean() >= .6 * color:
            return False
        # Red material and a blue basket can have the same luminance.
        # Compensate global white-balance changes in each channel instead.
        h, w = before.shape[:2]
        roi = np.s_[int(h*.2):int(h*.9), int(w*.16):int(w*.84)]
        diff = after[roi].astype(np.float32) - before[roi]
        local = np.abs(diff - np.median(diff, axis=(0, 1))).max(axis=2)
        return bool((local > 30).mean() >= .08)
    # Remove a global exposure shift, including for colored material. Require
    # local change and, for neutral objects, a decrease in structure in the ROI.
    def gray(frame):
        h, w = frame.shape[:2]
        crop = frame[int(h*.25):int(h*.85), int(w*.2):int(w*.8)]
        return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (48, 32),
                          interpolation=cv2.INTER_AREA).astype(np.float32)

    prior, current = gray(before), gray(after)
    delta = current - prior
    changed = np.mean(np.abs(delta - np.median(delta)) > 30)
    if changed < .08:
        return False
    def structure(view):
        return float(np.abs(np.diff(view, axis=0)).mean() + np.abs(np.diff(view, axis=1)).mean())
    return structure(current) < .8 * structure(prior)


def detect_bin_sweep_order(bgr_image: np.ndarray | None, side: str) -> list[str]:
    """Inspect bin-hover ROI and order ('center', 'front', 'rear') toward the largest foreground blob.

    In left-bin view, image-right corresponds to robot-front (+X); in right-bin view, image-left is +X.
    Falls back to ['center', 'front', 'rear'] if no clear foreground contour is found.
    """
    default_order = ["center", "front", "rear"]
    if bgr_image is None or bgr_image.size == 0:
        return default_order
    try:
        import cv2

        # Prefer a colored object over the bright rim and perforations of the basket.
        color = bin_foreground(bgr_image)
        if color.mean() >= 0.08:
            center = np.nonzero(color)[1].mean() / color.shape[1]
            bias = (center - .5) if side == "left" else (.5 - center)
            if abs(bias) <= .14:
                return default_order
            return ["front", "center", "rear"] if bias > 0 else ["rear", "center", "front"]

        h, w = bgr_image.shape[:2]
        # Focus on the central basket opening (avoid edges/floor outside the bin)
        x0, x1 = int(w * 0.20), int(w * 0.80)
        y0, y1 = int(h * 0.25), int(h * 0.85)
        roi = bgr_image[y0:y1, x0:x1]
        if roi.size == 0:
            return default_order

        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        # Mask out the blue plastic basket walls (H ~ 95..135, S > 45) and very dark slots (V < 55)
        blue_mask = cv2.inRange(hsv, np.array([92, 42, 40]), np.array([138, 255, 255]))
        dark_mask = cv2.inRange(hsv, np.array([0, 0, 0]), np.array([180, 255, 55]))
        # Foreground = bright/high-contrast non-blue regions inside the basket
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 45, 130)
        bright = cv2.inRange(gray, 165, 255)
        fg = cv2.bitwise_or(cv2.dilate(edges, np.ones((5, 5), np.uint8), iterations=1), bright)
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(cv2.bitwise_or(blue_mask, dark_mask)))

        contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = roi.shape[0] * roi.shape[1] * 0.025
        valid = [c for c in contours if cv2.contourArea(c) >= min_area]
        if not valid:
            return default_order
        largest = max(valid, key=cv2.contourArea)
        m = cv2.moments(largest)
        if m["m00"] <= 1e-6:
            return default_order
        cx_norm = (m["m10"] / m["m00"]) / float(roi.shape[1])  # 0.0 (left) .. 1.0 (right)
        # Left bin camera faces +Y -> right side of image is robot +X (front); right bin is opposite
        front_bias = (cx_norm - 0.5) if side == "left" else (0.5 - cx_norm)
        if front_bias > 0.14:
            return ["front", "center", "rear"]
        if front_bias < -0.14:
            return ["rear", "center", "front"]
        return default_order
    except Exception:
        return default_order


class BinSorter:
    """Empty left (plastic/can) and right (general/glass) side bins at home using ArUco."""

    def __init__(self, node, *, dry_run: bool = False) -> None:
        self.node = node
        self.dry_run = dry_run
        self.bins: dict[str, list[str]] = {"left": [], "right": []}
        self.unverified_sides: set[str] = set()
        self.pending_releases: set[str] = set()
        self.drop_points_base: dict[int, tuple[float, float, float]] = {}
        self.fk_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._rgb_msg = None
        self._cam_info = None
        self._subs_ready = False
        self._camera_ready = False
        self._scan_counts = {}
        self.last_marker_checks: dict[int, tuple[int, tuple | None, str | None]] = {}
        self._servo_pub = None
        self._servo_state_client = None
        self._ik_client = None
        self._fk_client = None
        self._motion_fault = False
        self.clearance = Clearance()
        self._drop_paths = {}
        self._recovery_deadline = 0.
        self._expected_arm = TRAVEL_PULSES
        self._drop_active = False
        self._bridge = None
        self.last_drop_check: str | None = None
        self._marker_watch = None      # background marker reading during the drive home
        self._return_sighting = None   # (drop point, odom pose, monotonic time, marker id)

    def can_store(self, material: str) -> bool:
        side = BIN_OF.get(material)
        return (side is not None and side not in self.unverified_sides
                and side not in self.pending_releases and len(self.bins[side]) < MAX_ITEMS_PER_BIN)

    def mark_release_uncertain(self, material: str) -> None:
        """No load on arm, but image cannot certify this basket's inventory."""
        self.pending_releases.add(BIN_OF[material])

    def sortable_sides(self):
        return [s for s in ("left", "right") if self.bins[s] and s not in self.pending_releases]

    def mark_unverified(self, material: str) -> None:
        self.unverified_sides.add(BIN_OF[material])

    def record(self, material: str) -> None:
        """Record a collected item into its corresponding side bin."""
        side = BIN_OF.get(material)
        if side is not None:
            self.bins[side].append(material)
            logger.info("bin_sorter_recorded material=%s side=%s count=%s", material, side, len(self.bins[side]))

    def has_items(self) -> bool:
        return any(self.bins.values())

    def clear(self) -> None:
        self.unverified_sides.clear()
        self.pending_releases.clear()
        for side in self.bins:
            self.bins[side].clear()

    def _ensure_camera(self) -> None:
        if self._camera_ready:
            return
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import CameraInfo, Image

        self.node.create_subscription(
            Image,
            "/depth_cam/rgb/image_raw",
            lambda msg: setattr(self, "_rgb_msg", msg),
            qos_profile_sensor_data,
        )
        self.node.create_subscription(
            CameraInfo,
            "/depth_cam/rgb/camera_info",
            lambda msg: setattr(self, "_cam_info", msg),
            qos_profile_sensor_data,
        )
        self._camera_ready = True

    def _ensure_ros_io(self) -> None:
        if self._subs_ready:
            return
        from kinematics_msgs.srv import SetJointValue, SetRobotPose
        from ros_robot_controller_msgs.srv import GetBusServoState
        from servo_controller_msgs.msg import ServosPosition

        self._ensure_camera()
        self._servo_pub = self.node.create_publisher(ServosPosition, "/servo_controller", 10)
        self._servo_state_client = self.node.create_client(
            GetBusServoState, "/ros_robot_controller/bus_servo/get_state"
        )
        self._ik_client = self.node.create_client(SetRobotPose, "/kinematics/set_pose_target")
        self._fk_client = self.node.create_client(SetJointValue, "/kinematics/set_joint_value_target")
        self._subs_ready = True

    async def _read_positions(self, ids: tuple[int, ...]) -> tuple[int, ...] | None:
        if self.dry_run or self.node is None:
            return None
        try:
            from ros_robot_controller_msgs.msg import GetBusServoCmd
            from ros_robot_controller_msgs.srv import GetBusServoState

            from .navigator import await_ros_future

            self._ensure_ros_io()
            if not self._servo_state_client.service_is_ready():
                return None
            req = GetBusServoState.Request(cmd=[GetBusServoCmd(id=i, get_position=1) for i in ids])
            res = await asyncio.wait_for(
                await_ros_future(self._servo_state_client.call_async(req)), timeout=1.5
            )
            if (res is not None and res.success and len(res.state) == len(ids)
                    and all(len(v.position) == 1 and 0 <= v.position[0] <= 1000 for v in res.state)):
                return tuple(int(v.position[0]) for v in res.state)
        except Exception as exc:
            logger.warning("bin_sorter_feedback_missing ids=%s error=%s", ids, exc)
        return None

    async def _read_gripper_pulse(self) -> int | None:
        positions = await self._read_positions((10,))
        return positions[0] if positions else None

    async def _transfer_grip(self, side, phase):
        """One read-only retry at rest. Do not repeat the lift or open the jaw."""
        manager = getattr(self.node, "manager", None)
        # Manual return already has stop_event set when sorting begins.
        # A new interruption during the read must still win.
        stopping = getattr(manager, "stop_requested", False)
        def ready():
            return (not self._motion_fault and getattr(manager, "stop_requested", False) == stopping
                    and not getattr(manager, "navigation_inhibited", False)
                    and self._motion_allowed())
        value = await self._read_gripper_pulse()
        if not ready():
            if (stopping or getattr(self.node, "lidar_block_reason", lambda: None)() not in LIDAR_FAULTS
                    or not await self.wait_sort_ready()):
                return None
            # Feedback from before a USB reconnect cannot certify a held item.
            value = None
        if value is None or (phase != "grasp" and GRIPPER_HELD_MAX_PULSE < value <= 665):
            if not ready():
                return None
            await asyncio.sleep(.12)
            if not ready():
                return None
            first = value
            value = await self._read_gripper_pulse()
            logger.info("bin_sorter_grip_resampled side=%s phase=%s first=%s second=%s",
                        side, phase, first, value)
        if not ready():
            return None
        return value

    def _motion_allowed(self) -> bool:
        manager = getattr(self.node, "manager", None)
        if manager is None:
            return True  # Standalone operator-controlled diagnostics.
        return (not manager.shutdown_requested and manager.pause_action is None
                and manager.stop_reason != "low_battery" and not manager.pause_event.is_set()
                and self.node.motion_ready()
                and self.node.stop_monitor.stopped(0., time.monotonic()))

    async def wait_sort_ready(self) -> bool:
        try:
            return await self._wait_sort_ready()
        finally:
            self._recovery_deadline = 0.

    async def _wait_sort_ready(self) -> bool:
        """Wait in place on an isolated lidar fault. Never retry a physical command."""
        if self._motion_fault:
            return False
        if self._motion_allowed():
            return True
        node = self.node
        manager = getattr(node, "manager", None)
        lidar_reason = getattr(node, "lidar_block_reason", node.motion_block_reason)
        if manager is None:
            return False
        if lidar_reason() not in LIDAR_FAULTS:
            return await self._recheck_stationary(manager)
        initial = getattr(node, "odom_position", None)
        if initial is None:
            return False
        anchor = initial.copy()
        start = time.monotonic()
        deadline = start + manager.policy.recovery_timeout_s
        self._recovery_deadline = deadline
        healthy_since = None
        logger.warning("bin_sorter_lidar_wait reason=%s", node.motion_block_reason())
        manager.set_phase("sorting_bins", "분리배출 대기 · 라이다 복구 확인 중")
        while time.monotonic() < deadline:
            now = time.monotonic()
            if (manager.shutdown_requested or manager.stop_requested or manager.stop_reason == "low_battery"
                    or manager.pause_action is not None or manager.user_pause_event.is_set()
                    or manager.pause_event.is_set() or self._motion_fault):
                return False
            reason = node.motion_block_reason()
            pose = node.odom_position
            observed_motion = getattr(node.stop_monitor, "motion_observed", lambda since: False)
            local_reason = getattr(node, "sort_local_block_reason", lambda: None)()
            if observed_motion(start):
                logger.error("bin_sorter_recovery_motion_observed")
                return False
            if local_reason not in (None, "odometry_unavailable"):
                logger.error("bin_sorter_recovery_blocked reason=%s", local_reason)
                return False
            if local_reason is None and pose is not None:
                distance = math.hypot(pose["x"] - anchor["x"], pose["y"] - anchor["y"])
                angle = abs(math.remainder(pose["yaw"] - anchor["yaw"], 2*math.pi))
                if not distance <= .01 or not angle <= .02:
                    logger.error("bin_sorter_recovery_base_moved distance=%.4f yaw=%.4f", distance, angle)
                    return False
            if (local_reason == "odometry_unavailable" or pose is None
                    or not node.stop_monitor.stopped(0., now)):
                healthy_since = None
            elif reason in LIDAR_FAULTS or reason == "pose_or_battery_unavailable":
                # Battery was checked independently above. During this known
                # lidar recovery a missing map pose must not discard fresh odom.
                healthy_since = None
            elif reason is not None:
                logger.error("bin_sorter_recovery_blocked reason=%s", reason)
                return False
            elif healthy_since is None:
                healthy_since = now
            elif (now - healthy_since >= .5 and node.lidar_received_at > healthy_since
                  and node.stop_monitor.stopped(healthy_since, now)):
                # Verify actual joints even if the interrupted step was a gripper
                # command. A USB reconnect may invalidate old arm feedback.
                actual = await self._read_positions((1, 2, 3, 4, 5))
                if (not actual or len(actual) != 5
                        or not all(abs(p-q) <= 20 for p, q in zip(actual, self._expected_arm))):
                    logger.error("bin_sorter_recovery_arm_unconfirmed target=%s actual=%s",
                                 self._expected_arm, actual)
                    self._motion_fault = True
                    return False
                if (time.monotonic() >= deadline or not self._motion_allowed()
                        or manager.stop_requested or manager.user_pause_event.is_set()):
                    return False
                if self._drop_active:
                    # Loss of grip during an extended hold must not count as release.
                    grip = await self._read_gripper_pulse()
                    if (grip is None or not 155 < grip <= GRIPPER_HELD_MAX_PULSE
                            or not self._motion_allowed() or manager.stop_requested
                            or time.monotonic() >= deadline):
                        logger.error("bin_sorter_recovery_grip_unconfirmed pulse=%s", grip)
                        self._motion_fault = True
                        return False
                logger.info("bin_sorter_lidar_resumed wait_s=%.2f", time.monotonic() - start)
                manager.set_phase("sorting_bins", "라이다와 팔 자세 확인 완료 · 분리배출 재개")
                return True
            await asyncio.sleep(.1)
        logger.error("bin_sorter_lidar_timeout")
        return False

    def _get_bridge(self):
        bridge = getattr(self, "_bridge", None)
        if bridge is None:
            from cv_bridge import CvBridge
            bridge = CvBridge()
            self._bridge = bridge
        return bridge

    def _camera_arrays(self, info):
        """Intrinsics as arrays, rebuilt only when the calibration changes."""
        key = (tuple(info.k), tuple(info.d))
        cached = getattr(self, "_camera_cache", None)
        if cached is None or cached[0] != key:
            k = np.array(info.k, dtype=np.float64).reshape(3, 3)
            d = np.array(info.d, dtype=np.float64) if len(info.d) else np.zeros(5, dtype=np.float64)
            self._camera_cache = cached = (key, k, d)
        return cached[1], cached[2]

    @staticmethod
    def _to_base(points, frame_id, tf):
        """Transform {id: camera xyz} into finite base_footprint points."""
        from geometry_msgs.msg import PointStamped
        from tf2_geometry_msgs import do_transform_point

        result = {}
        for mid, (x, y, z) in points.items():
            pt = PointStamped()
            pt.header.frame_id = frame_id
            pt.point.x, pt.point.y, pt.point.z = x, y, z
            base = do_transform_point(pt, tf).point
            if all(math.isfinite(v) for v in (base.x, base.y, base.z)):
                result[mid] = (float(base.x), float(base.y), float(base.z))
        return result

    async def sample_view(self, target_ids, detect, *, timeout_s: float, enough: int = 5):
        """Collect {id: [base xyz]} from new frames of one stationary view.

        detect(bgr, k, d, rotation) returns {id: camera xyz}.
        """
        from rclpy.time import Time
        from tf2_ros import TransformException

        self._ensure_camera()
        samples: dict[int, list[tuple[float, float, float]]] = {}
        last_ns = self.node.get_clock().now().nanoseconds - 1
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            rgb, info = self._rgb_msg, self._cam_info
            if rgb is not None and info is not None:
                stamp, frame_id = rgb.header.stamp, rgb.header.frame_id
                capture_ns = stamp.sec * 10**9 + stamp.nanosec
                if (capture_ns > last_ns and frame_id
                        and (info.width, info.height) == (rgb.width, rgb.height)):
                    last_ns = capture_ns
                    try:
                        lookup = self.node.tf_buffer.lookup_transform
                        try:
                            tf = lookup("base_footprint", frame_id, Time.from_msg(stamp))
                        except TransformException:
                            tf = lookup("base_footprint", frame_id, Time())
                        bgr = self._get_bridge().imgmsg_to_cv2(rgb, desired_encoding="bgr8")
                        found = detect(bgr, *self._camera_arrays(info), tf.transform.rotation)
                        for mid, point in self._to_base(found, frame_id, tf).items():
                            samples.setdefault(mid, []).append(point)
                    except Exception as exc:
                        logger.debug("bin_sorter_view_error: %s", exc)
            if all(len(samples.get(mid, ())) >= enough for mid in target_ids):
                break
            await asyncio.sleep(0.03)
        return samples

    async def sample_front_markers(self, target_ids, *, box_in_m: float, marker_size_m: float, timeout_s: float,
                                   enough: int = 5):
        """Observe front-mounted markers and return {id: [drop point inside the box]}."""
        def detect(bgr, k, d, _rotation):
            return detect_marker_centers_cam(bgr, k, d, target_ids=target_ids, marker_size_m=marker_size_m)[0]

        views = await self.sample_view(target_ids, detect, timeout_s=timeout_s, enough=enough)
        shifted = {mid: [front_marker_drop_point(p, box_in_m=box_in_m) for p in rows]
                   for mid, rows in views.items()}
        return {mid: [p for p in rows if p is not None] for mid, rows in shifted.items()}

    def _current_bgr_frame(self) -> np.ndarray | None:
        if self.dry_run or self._rgb_msg is None:
            return None
        try:
            return self._get_bridge().imgmsg_to_cv2(self._rgb_msg, desired_encoding="bgr8")
        except Exception:
            return None

    async def _fresh_hover_frame(self, accept=None):
        if self.dry_run:
            return None
        prior = self._rgb_msg
        after_ns = self.node.get_clock().now().nanoseconds if self.node is not None else 0
        deadline = time.monotonic() + 0.8
        checked_ns = -1
        checked = 0
        while time.monotonic() < deadline:
            if self._rgb_msg is not None and (prior is None or self._rgb_msg.header.stamp != prior.header.stamp):
                stamp = self._rgb_msg.header.stamp
                capture_ns = stamp.sec * 10**9 + stamp.nanosec
                if capture_ns >= after_ns and capture_ns > checked_ns:
                    checked_ns = capture_ns
                    self._last_hover_stamp_ns = capture_ns
                    frame = self._current_bgr_frame()
                    checked += 1
                    if accept is None or accept(frame):
                        return frame
                    if checked >= 2:
                        return None
            await asyncio.sleep(0.04)
        return None

    async def _recheck_stationary(self, manager) -> bool:
        """Recheck a short odometry window before publishing, never replay a servo step."""
        node = self.node
        start = time.monotonic()
        deadline = start + 2.0
        observed = getattr(node.stop_monitor, "motion_observed", None)
        while True:
            if (self._motion_fault or manager.shutdown_requested or manager.pause_action is not None
                    or manager.stop_reason == "low_battery" or manager.pause_event.is_set()
                    or manager.stop_requested or manager.user_pause_event.is_set()):
                reason = "interrupted"
                break
            reason = node.motion_block_reason()
            if reason or not node.motion_ready():
                reason = reason or "motion_not_ready"
                break
            if not callable(observed) or observed(start - .65):
                reason = "motion_observed_or_unknown"
                break
            now = time.monotonic()
            if now >= deadline:
                reason = "stationary_timeout"
                break
            if node.stop_monitor.stopped(0., now):
                logger.info("bin_sorter_stop_recovered elapsed_s=%.3f", now-start)
                return True
            await asyncio.sleep(min(.05, deadline-now))
        logger.warning("bin_sorter_blocked reason=%s elapsed_s=%.3f", reason, time.monotonic()-start)
        return False

    async def _move_steps(self, *steps: tuple[int | tuple[int, ...], float]) -> bool:
        from servo_controller_msgs.msg import ServoPosition, ServosPosition

        if self._motion_fault:
            return False
        for target, duration in steps:
            pairs = [(10, target)] if isinstance(target, int) else list(zip((1, 2, 3, 4, 5), target))
            if self.dry_run:
                logger.info("bin_sorter_dry_move pairs=%s duration=%.1f", pairs, duration)
                continue
            self._ensure_ros_io()
            deadline = time.monotonic() + 2.0
            while self._servo_pub.get_subscription_count() == 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if self._servo_pub.get_subscription_count() == 0:
                logger.warning("bin_sorter: /servo_controller subscriber unavailable")
                return False
            if not await self.wait_sort_ready():
                self._motion_fault = True
                logger.error("bin_sorter_motion_blocked")
                return False
            self._servo_pub.publish(
                ServosPosition(
                    duration=float(duration),
                    position_unit="pulse",
                    position=[ServoPosition(id=sid, position=float(val)) for sid, val in pairs],
                )
            )
            if not isinstance(target, int):
                self._expected_arm = tuple(target)
            elif target == GRIPPER_OPEN_PULSE:
                self._drop_active = False
            await asyncio.sleep(duration + 0.4)
            if not await self.wait_sort_ready():
                self._motion_fault = True
                logger.error("bin_sorter_motion_interrupted")
                return False
            # Confirm arm position before the next step, especially before opening.
            if not isinstance(target, int) or target == GRIPPER_OPEN_PULSE:
                ids = (10,) if isinstance(target, int) else (1, 2, 3, 4, 5)
                goals = (target,) if isinstance(target, int) else target
                for sample in (1, 2, 3):
                    actual = await self._read_positions(ids)
                    if actual and len(actual) == len(goals) and all(abs(p-q) <= 20 for p, q in zip(actual, goals)):
                        break
                    logger.warning("bin_sorter_arm_feedback sample=%s target=%s actual=%s", sample, target, actual)
                    if sample < 3:
                        await asyncio.sleep(.2)
                        if sample == 2 and not await self.wait_sort_ready():
                            self._motion_fault = True
                            return False
                else:
                    self._motion_fault = True
                    return False
        return True

    async def _calibrate_fk_offset(self, pose_pulses: tuple[int, ...]) -> bool:
        if self.dry_run:
            return True
        from kinematics_msgs.srv import SetJointValue
        from rclpy.time import Time

        from .navigator import await_ros_future

        self._ensure_ros_io()
        if not self._fk_client.service_is_ready():
            return False
        try:
            tf = self.node.tf_buffer.lookup_transform("base_footprint", "end_effector_link", Time())
            tip = tf.transform.translation
            fk = await asyncio.wait_for(
                await_ros_future(
                    self._fk_client.call_async(SetJointValue.Request(joint_value=[float(v) for v in pose_pulses]))
                ),
                timeout=2.5,
            )
            if fk is not None and fk.success and fk.solution:
                m = fk.pose.position
                offset = (tip.x - m.x, tip.y - m.y, tip.z - m.z)
                if all(math.isfinite(v) for v in offset) and math.hypot(*offset) <= MAX_FK_OFFSET_M:
                    self.fk_offset = offset
                    logger.info("bin_sorter_fk_offset=(%.4f,%.4f,%.4f)", *offset)
                    return True
        except Exception as exc:
            logger.warning("bin_sorter FK offset skipped: %s", exc)
        return False

    def _validate_visible_zones(self, resolved, samples):
        # A second stable marker can veto an unsafe layout. Never wait for an empty side.
        # A well-localized but distant zone can still reveal reversed labels.
        raw_layout = {}
        for mid in (0, 3):
            raw, _, reason = marker_assessment(samples.get(mid, ()))
            if raw is not None and reason in (None, "reach"):
                raw_layout[mid] = raw
        if len(raw_layout) == 2 and (problem := marker_layout_issue(raw_layout)):
            self.drop_points_base = {}
            raise RuntimeError(problem)
        visible = dict(resolved)
        for mid in {0, 3} - visible.keys():
            other = stable_drop_point(samples.get(mid, ()))
            if other is not None:
                visible[mid] = other
        issue = marker_layout_issue(visible)
        if issue and issue != "marker_unconfirmed":
            self.drop_points_base = {}
            raise RuntimeError(issue)

    async def scan_markers(self, timeout_s: float = 3.0, target_ids=None) -> dict[int, tuple[float, float, float]]:
        """Scan ArUco ID 0 and ID 3 over multiple frames and return median base_footprint drop points."""
        from rclpy.time import Time
        from tf2_ros import TransformException

        self._ensure_camera()
        self.last_marker_checks.clear()
        bridge = self._get_bridge()
        samples: dict[int, list[tuple[float, float, float]]] = {}
        wanted = set(MARKER_FOR_SIDE.values() if target_ids is None else target_ids)
        after_ns = self.node.get_clock().now().nanoseconds
        last_ns = after_ns - 1
        deadline = time.monotonic() + timeout_s
        paired = []
        marginal = set()
        self._box_axes = {}
        # One queue per stationary view. Never mix captures across arm poses.
        pending = deque(maxlen=10)
        received = transformed = recovered = 0
        while time.monotonic() < deadline:
            rgb = self._rgb_msg
            info = self._cam_info
            now = time.monotonic()
            if rgb is not None and info is not None:
                stamp = rgb.header.stamp
                capture_ns = stamp.sec * 10**9 + stamp.nanosec
                if (capture_ns > last_ns and rgb.header.frame_id
                        and (not info.header.frame_id or info.header.frame_id == rgb.header.frame_id)
                        and (info.width, info.height) == (rgb.width, rgb.height)):
                    last_ns = capture_ns
                    pending.append((now, rgb, info))
                    received += 1

            while pending and now - pending[0][0] > 1.35:
                pending.popleft()
            # A missing old TF must never block a newer usable capture.
            for index, (queued, rgb, info) in enumerate(tuple(pending)):
                src_frame = rgb.header.frame_id
                try:
                    capture = Time.from_msg(rgb.header.stamp)
                    tf = self.node.tf_buffer.lookup_transform("base_footprint", src_frame, capture)
                except TransformException:
                    continue
                for _ in range(index + 1):
                    pending.popleft()
                transformed += 1
                if queued < now:
                    recovered += 1
                try:
                    bgr = bridge.imgmsg_to_cv2(rgb, desired_encoding="bgr8")
                    q = tf.transform.rotation
                    normal = camera_floor_normal(q.x, q.y, q.z, q.w)
                    if normal is None:
                        break
                    cam_pts = detect_markers_drop_points_cam(
                        bgr, *self._camera_arrays(info), target_ids=wanted | {0, 3},
                        floor_normal_cam=normal, upright=True)
                    if cam_pts:
                        capture_points = {
                            mid: (x, y, BOX_RELEASE)
                            for mid, (x, y, z) in self._to_base(cam_pts, src_frame, tf).items()
                            if BOX_RIM <= z <= .55
                        }
                        for mid, point in capture_points.items():
                            samples.setdefault(mid, []).append(point)
                        if 0 in capture_points and 3 in capture_points:
                            paired.append(capture_points)
                except Exception as exc:
                    logger.debug("bin_sorter_scan_frame_error: %s", exc)
                break
            for mid in wanted - marginal:
                rows = samples.get(mid, ())
                if len(rows) >= 3 and box_recheck_needed(marker_assessment(rows)[0]):
                    marginal.add(mid)
                    logger.info("box_boundary_recheck marker=%s", mid)
            if (all(scan_consensus(samples.get(mid, ())) for mid in wanted)
                    and all(len(samples[mid]) >= 7 for mid in marginal)):
                break
            await asyncio.sleep(0.15)

        self._scan_counts = {mid: len(rows) for mid, rows in samples.items()}
        logger.info("bin_sorter_scan_summary received=%d transformed=%d recovered=%d samples=%s",
                    received, transformed, recovered, {mid: len(v) for mid,v in samples.items()})
        resolved: dict[int, tuple[float, float, float]] = {}
        for mid in wanted:
            pts = samples.get(mid, [])
            raw, point, reason = marker_assessment(pts)
            if mid in marginal and point is not None and point[0] >= BOX_MIN_X:
                # Four fresh frames must confirm crossing back into the valid band.
                recent = stable_drop_point(pts[-4:]) if len(pts) >= 7 else None
                if recent is None or recent[0] < BOX_MIN_X or math.dist(point,recent) > .010:
                    point, reason = None, "scatter"
            if raw is not None and raw[2] == BOX_RELEASE:
                self._box_axes[mid] = (raw,confirmed_box_axis(paired,mid,raw))
            self.last_marker_checks[mid] = len(pts), raw, reason
            if point is None:
                shift = None if raw is None else round(1000 * max(0., math.hypot(*raw[:2]) - MAX_ARM_REACH_M), 1)
                logger.warning("bin_sorter_marker_unconfirmed id=%s samples=%s reason=%s raw=%s "
                               "shift_mm=%s max_shift_mm=%s", mid, len(pts), reason, raw, shift,
                               MAX_DROP_SHIFT_M * 1000)
                continue
            resolved[mid] = point
            raw_xy = raw[:2]
            logger.info("bin_sorter_marker_reach id=%s median_xy=%s shift_mm=%.1f",
                        mid, tuple(round(v, 4) for v in raw_xy), 1000 * math.dist(raw_xy, point[:2]))
            logger.info("bin_sorter_marker_found id=%s samples=%s drop_base=(%.3f,%.3f,%.3f)", mid, len(pts), *resolved[mid])
        self._validate_visible_zones(resolved, samples)
        self._resolve_interiors(resolved, paired)
        self.drop_points_base = resolved
        return resolved

    def _resolve_interiors(self, resolved, paired):
        self._interiors = {}
        if not {0,3}.issubset(self._box_axes):
            return
        raw = {m:self._box_axes[m][0] for m in (0,3)}
        frame = pair_frame(raw)
        if not frame or any(self.last_marker_checks[m][2] not in (None,"reach") for m in raw):
            return
        (x,y), axis, _ = frame
        u,v = axis
        if (x*u+y*v < BOX_MIN_X or abs(x*v-y*u) > .04 or abs(v) > math.sin(math.radians(10))
                or min(pt[0] for pt in raw.values()) < BOX_MIN_X):
            return
        # Require both centres to agree in the same frames, even if a pan
        # provided the earlier navigation estimate.
        shared = [pair for pair in paired if all(m in pair and
                  math.dist(pair[m],raw[m]) <= MARKER_SCATTER_M for m in raw)]
        measured = confirmed_box_axis(shared,0,raw[0])
        if measured is None or math.dist(measured,axis) > .05:
            return
        for mid, point in raw.items():
            if mid in resolved or self.last_marker_checks[mid][2] != "reach":
                continue
            choices = interior_points(point,axis,mid)
            if not choices:
                continue
            self._interiors[mid] = (point,axis,choices)
            resolved[mid] = choices[0]
            logger.info("box_interior id=%d measured=%s selected=%s",mid,point,choices[0])

    async def _plan_drop(self, side: str) -> tuple[int, ...] | None:
        """Solve and check every loaded exit segment before entering a basket."""
        self._drop_paths.pop(side, None)
        if self.dry_run:
            return FALLBACK_DROP_PULSES[side]
        from kinematics_msgs.srv import SetRobotPose, SetJointValue
        from .navigator import await_ros_future
        marker = MARKER_FOR_SIDE[side]
        drop = self.drop_points_base.get(marker)
        if drop is None:
            return None
        interior = getattr(self,"_interiors",{}).get(marker)
        if interior and interior[2][0] != drop:
            return None
        reference = interior[0] if interior else drop
        if not self._drop_target_matches_anchor(marker,reference):
            logger.warning("bin_sorter_original_target_unconfirmed marker=%s",marker)
            return None
        self._ensure_ros_io()
        if not self._ik_client.service_is_ready() or not self._fk_client.service_is_ready():
            return None
        cfg = self.clearance
        offset = tuple(self.fk_offset)
        hover, _ = BIN_ARM_PULSES[side]

        async def fk_checked(pulses):
            req = SetJointValue.Request(joint_value=[float(v) for v in pulses])
            res = await asyncio.wait_for(await_ros_future(self._fk_client.call_async(req)), 2.5)
            if res is None or not res.success or not res.solution:
                raise ValueError("clearance_fk_unavailable")
            pt = res.pose.position
            actual = (pt.x+offset[0], pt.y+offset[1], pt.z+offset[2])
            predicted = clearance_tip(pulses, offset)
            if not all(math.isfinite(v) for v in actual) or math.dist(actual, predicted)>cfg.fk_error:
                raise ValueError("clearance_fk_model_mismatch")
            return actual

        async def ik_checked(xyz,pitch=60.):
            req = SetRobotPose.Request(position=[v-o for v,o in zip(xyz, offset)],
                                       pitch=pitch, pitch_range=[55.0,65.0], resolution=2.0)
            res = await asyncio.wait_for(await_ros_future(self._ik_client.call_async(req)), 2.5)
            if res is not None and res.success and not res.pulse:
                raise ValueError("clearance_no_solution")
            if (res is None or not res.success or len(res.pulse)!=5
                    or not all(2<=v<=998 for v in res.pulse)):
                raise ValueError("clearance_ik_unavailable")
            pulses = tuple(int(round(v)) for v in res.pulse)
            actual = await fk_checked(pulses)
            if math.dist(actual, xyz)>.012:
                raise ValueError("clearance_ik_position_error")
            return pulses

        try:
            start = await fk_checked(hover)
            high = max(cfg.lift_z, start[2]+.04)
            if high>.315 or drop[0]<cfg.outside_x:
                raise ValueError("clearance_workspace")
            prefix = ((start[0],start[1],high), (cfg.exit_x,start[1],high))
            fixed = tuple([await ik_checked(xyz) for xyz in prefix])
            measured, axis = getattr(self,"_box_axes",{}).get(marker,(None,None))
            if measured != drop:
                axis = None
            last = None
            started = time.monotonic()
            candidates = box_drop_candidates(drop,axis)
            if interior:
                candidates = [(pt,60.) for pt in interior[2][:4]]
            for index,(xyz,pitch) in enumerate(candidates):
                if index and (time.monotonic()-started > 1.5 or self._motion_fault
                              or getattr(getattr(self.node,"manager",None),"navigation_inhibited",False)):
                    break
                if not self._drop_target_matches_anchor(marker,reference):
                    raise ValueError("drop_approach_target_changed")
                try:
                    stages = (*fixed, await ik_checked(xyz,pitch))
                    if interior and not inside_box(clearance_tip(stages[-1],offset),reference,interior[1]):
                        raise ValueError("clearance_workspace")
                    checks = validate_clearance(hover, stages, offset, cfg)
                    if drop[2]==BOX_RELEASE and checks[-1]["min_z"] < BOX_RIM+cfg.load_hang+cfg.margin:
                        raise ValueError("clearance_load_below_rim")
                except ValueError as error:
                    # A service/feedback failure is never a geometry retry.
                    if str(error) not in ("clearance_no_solution", "clearance_load_below_rim",
                                           "clearance_lower_inside_basket", "clearance_workspace"):
                        raise
                    last = error
                    logger.info("box_plan_rejected side=%s candidate=%s reason=%s",side,index,error)
                    continue
                self._drop_paths[side] = (stages,offset)
                logger.info("bin_sorter_clearance_plan side=%s candidate=%s xyz=%s pitch=%s stages=%s checks=%s",
                            side,index,(*prefix,xyz),pitch,stages,checks)
                return stages[-1]
            raise last or ValueError("clearance_no_solution")
        except (Exception, asyncio.TimeoutError) as error:
            self._clearance_blocked = isinstance(error, ValueError) and str(error) in {
                "clearance_workspace", "clearance_load_below_rim", "clearance_lower_inside_basket",
                "clearance_no_solution",
                "clearance_endpoint", "clearance_lift_not_vertical", "clearance_lift_drift",
            }
            logger.warning("bin_sorter_clearance_rejected side=%s reason=%s", side, error)
            return None

    async def _drop_to_side(self, side: str, drop_pulses: tuple[int, ...]) -> tuple[bool, str | None]:
        hover, _ = BIN_ARM_PULSES[side]
        def blocked(reason):
            # Suppress empty_at_home's direct travel-pose cleanup while a load
            # or interrupted arm path is unresolved.
            self._motion_fault = True
            return False, reason
        if self.dry_run:
            stages = (drop_pulses,)
            back = (hover,)
        else:
            stored = self._drop_paths.get(side)
            if stored is None or stored[0][-1] != tuple(drop_pulses) or stored[1] != tuple(self.fk_offset):
                return blocked("drop_path_unplanned")
            stages, offset = stored
            actual = await self._read_positions((1,2,3,4,5))
            if (actual is None or len(actual)!=5
                    or not all(abs(a-b)<=20 for a,b in zip(actual, hover))):
                self._motion_fault = True
                return blocked("drop_start_pose_unconfirmed")
            try:
                clearance_segment(actual, stages[0], "lift", offset, self.clearance)
            except ValueError:
                self._motion_fault = True
                return blocked("drop_start_path_unconfirmed")
            back = (stages[1], stages[0], hover)
        previous_actual = None if self.dry_run else actual
        for index, pulses in enumerate(stages):
            if not self.dry_run:
                try:
                    phase = ("lift", "exit", "lower")[index]
                    check = clearance_segment(previous_actual, pulses, phase, offset, self.clearance)
                    if (phase=="lower" and self.drop_points_base.get(MARKER_FOR_SIDE[side],(0,0,0))[2]==BOX_RELEASE
                            and check["min_z"]<BOX_RIM+self.clearance.load_hang+self.clearance.margin):
                        raise ValueError("box_rim_clearance")
                except ValueError:
                    return blocked("drop_measured_path_unconfirmed")
            logger.info("bin_sorter_clearance_step side=%s stage=%s/%s", side, index+1, len(stages))
            duration = (.85 if self.dry_run else max(.85, max(abs(a-b) for a,b in zip(previous_actual,pulses))/self.clearance.max_pulse_rate))
            if not await self._move_steps((pulses, duration)):
                return blocked("drop_pose_unconfirmed")
            if not self.dry_run:
                actual = await self._read_positions((1,2,3,4,5))
                if (actual is None or len(actual)!=5
                        or not all(abs(a-b)<=20 for a,b in zip(actual,pulses))):
                    return blocked("drop_feedback_unconfirmed")
                try:
                    xyz = clearance_tip(actual, offset)
                    target_xyz = clearance_tip(pulses, offset)
                    if math.dist(xyz, target_xyz)>.020:
                        raise ValueError("drop_tip_error")
                    if index==2 and self.drop_points_base.get(MARKER_FOR_SIDE[side],(0,0,0))[2]==BOX_RELEASE:
                        if xyz[2]<BOX_RIM+self.clearance.load_hang+self.clearance.margin:
                            raise ValueError("box_rim_clearance")
                        interior = getattr(self,"_interiors",{}).get(MARKER_FOR_SIDE[side])
                        if interior and not within_opening(xyz,interior[0],interior[1]):
                            raise ValueError("box_interior_unconfirmed")
                    if index<2 and xyz[2]<self.clearance.rim_z+self.clearance.load_hang+self.clearance.margin:
                        raise ValueError("drop_clearance_height")
                    if index>=1 and xyz[0]<self.clearance.outside_x:
                        raise ValueError("drop_clearance_edge")
                except ValueError as error:
                    logger.error("bin_sorter_measured_clearance_rejected stage=%s reason=%s actual=%s", index+1, error, actual)
                    return blocked("drop_measured_clearance_unconfirmed")
                previous_actual = actual
                held = await self._transfer_grip(side, phase)
                if held is None or not 155<held<=GRIPPER_HELD_MAX_PULSE:
                    logger.warning("bin_sorter_transfer_unconfirmed side=%s phase=%s pulse=%s", side, phase, held)
                    self.unverified_sides.add(side)
                    return blocked(side+":drop_grip_unconfirmed")
        # Release only after the final pose and held-load feedback were confirmed.
        if not await self._move_steps((GRIPPER_OPEN_PULSE,.6)):
            return blocked("servo_unavailable")
        prior = stages[-1] if self.dry_run else previous_actual
        for pulses in back:
            duration = (.8 if self.dry_run else max(.8, max(abs(a-b) for a,b in zip(prior,pulses))/self.clearance.max_pulse_rate))
            if not await self._move_steps((pulses,duration)):
                return blocked("drop_retract_unconfirmed")
            prior = pulses
        return True, None

    async def scan_for_sides(self, sides: list[str]) -> dict[int, tuple[float, float, float]]:
        """Use the same two poses for field diagnostics and actual sorting."""
        self.drop_points_base = {}
        self._box_axes = {}
        self._interiors = {}
        self.fk_offset = (0., 0., 0.)
        # Upright markers are normally visible in the travel view.
        if not await self._move_steps((TRAVEL_PULSES, 1.3)):
            raise RuntimeError("travel_pose_unconfirmed")
        if not await self._calibrate_fk_offset(TRAVEL_PULSES):
            raise RuntimeError("drop_calibration_unconfirmed")
        if self.dry_run:
            return {}
        wanted = {MARKER_FOR_SIDE[side] for side in sides}
        self.last_marker_checks.clear()
        self._scan_counts = {}
        points = await self.scan_markers(timeout_s=3.0, target_ids=wanted)
        seen = {mid for mid, count in self._scan_counts.items() if count >= 3}
        primary = self.last_marker_checks.copy()
        # A stable box outside arm reach needs a base move, not a lower view.
        approach_only = {mid for mid, (count, raw, cause) in primary.items()
                         if cause == "reach" and count >= 3 and raw is not None
                         and raw[2] == BOX_RELEASE}
        missing = wanted - points.keys() - approach_only
        if missing:
            logger.info("bin_sorter_rescan missing=%s", sorted(missing))
            if not await self._move_steps((SCAN_PULSES, 1.3)):
                raise RuntimeError("rescan_pose_unconfirmed")
            extra = await self.scan_markers(timeout_s=2.0, target_ids=missing)
            seen.update(mid for mid, count in self._scan_counts.items() if count >= 3)
            points = {**points, **extra}
            # #331: 13 good samples in scan pose, only one in travel pose.
            # Preserve a distance estimate for navigation only, never for release.
            for mid, check in primary.items():
                other = self.last_marker_checks.get(mid, (0, None, "samples"))
                if mid not in missing or other[2] == "samples":
                    self.last_marker_checks[mid] = check
                elif check[1] and other[1] and math.dist(check[1], other[1]) > .05:
                    raise RuntimeError("marker_views_disagree")
                elif (check[2] == "reach" and other[2] == "geometry" and check[1] and other[1]
                      and other[1][0] > 0 and math.dist(check[1], other[1]) <= MARKER_SCATTER_M):
                    # #632: a second view just outside the height band must not
                    # erase the first consensus. Navigation only, never an IK goal.
                    self.last_marker_checks[mid] = check
                    logger.info("bin_sorter_keep_approach_only id=%s raw=%s", mid, check[1])
        # #653: a visible companion ID tells us where to look, never where to drop.
        for mid, peer, direction in ((3, 0, -1), (0, 3, 1)):
            if mid not in wanted or mid in points or peer not in seen:
                continue
            if self.last_marker_checks.get(mid, (0, None, "samples"))[2] != "samples":
                continue
            checks = self.last_marker_checks.copy()
            for degrees in (15, 30):
                pulse = TRAVEL_PULSES[0] + direction * round(degrees * 1000 / 240)
                view = (pulse, *TRAVEL_PULSES[1:])
                logger.info("bin_sorter_pan id=%d yaw_deg=%d pulse=%d", mid, direction*degrees, pulse)
                if not await self._move_steps((view, .8)):
                    raise RuntimeError("marker_pan_unconfirmed")
                found = await self.scan_markers(timeout_s=1.8, target_ids={mid})
                check = self.last_marker_checks.get(mid, (0, None, "samples"))
                if mid in found or check[2] != "samples":
                    checks[mid] = check
                    if mid in found:
                        points[mid] = found[mid]
                    break
            if not await self._move_steps((TRAVEL_PULSES, 1.0)):
                raise RuntimeError("marker_pan_return_unconfirmed")
            self.last_marker_checks = checks
            break
        self._validate_visible_zones(points, {})
        self.drop_points_base = points
        return points

    def _drop_odometry(self):
        node = self.node
        if node is None:
            return None
        ready = getattr(node,"local_odom_ready",None)
        pose = getattr(node,"odom_position",None)
        if (not callable(ready) or not ready() or not isinstance(pose,dict)
                or not all(math.isfinite(pose.get(k,float('nan'))) for k in ('x','y','yaw'))):
            return None
        return pose.copy()

    @staticmethod
    def _drop_world_xy(point,pose):
        c,s=math.cos(pose['yaw']),math.sin(pose['yaw'])
        return pose['x']+point[0]*c-point[1]*s,pose['y']+point[0]*s+point[1]*c

    def _drop_target_matches_anchor(self,marker,point):
        anchor=getattr(self,'_drop_approach_anchors',{}).get(marker)
        if anchor is None:
            return True
        pose=self._drop_odometry()
        return (pose is not None
                and math.dist(self._drop_world_xy(point,pose),anchor)<=MAX_DROP_TARGET_DRIFT_M)

    async def empty_with_approach(self,reposition):
        """Reobserve the same marker after each bounded, owned base movement."""
        self._drop_approach_anchors={}
        backed_up = False
        total=0.;moves=0;deadline=None
        blocked_rescan = False
        try:
            while True:
                self.last_marker_checks.clear()
                ok,reason=await self.empty_at_home()
                if ok or self._motion_fault or self.dry_run or self.unverified_sides:
                    return ok,reason
                remaining=self.sortable_sides()
                # A skewed station may leave one box near and the other beyond
                # arm reach. Retreat only after verifying both observations.
                mixed = (len(remaining) == 2 and reason in (
                    "left:drop_too_close,right:marker_unconfirmed",
                    "left:marker_unconfirmed,right:drop_too_close"))
                close = mixed or (bool(remaining) and reason == ','.join(s+':drop_too_close' for s in remaining))
                if close and backed_up:
                    return ok, reason
                if not remaining or (not close and reason!=','.join(s+':marker_unconfirmed' for s in remaining)):
                    return ok,reason
                points={}
                before=self._drop_odometry()
                # Live hardware needs independent fresh odometry. Node-less test/operator
                # adapters retain their single-port contract; they cannot certify a robot.
                if self.node is not None and before is None:
                    return False,'drop_approach_odometry_unconfirmed'
                for side in remaining:
                    mid=MARKER_FOR_SIDE[side]
                    count,raw,cause=self.last_marker_checks.get(mid,(0,None,'samples'))
                    if not close and cause=='samples':
                        continue
                    near = close and side + ":drop_too_close" in reason.split(",")
                    if cause != (None if near else 'reach') or count<3 or raw is None:
                        return ok,reason
                    if not self._drop_target_matches_anchor(mid,raw):
                        return False,'drop_approach_target_changed'
                    if before is not None:
                        self._drop_approach_anchors.setdefault(mid,self._drop_world_xy(raw,before))
                    points[mid]=raw
                if mixed and pair_frame(points) is None:
                    return ok,reason
                turn = None
                if close:
                    # A straight retreat only. Never back away into a second reposition loop.
                    box = all(pt[2]==BOX_RELEASE for pt in points.values())
                    distance = min(.10, max(.05,BOX_AIM-min(pt[0] for pt in points.values()))) if box else min(.10, .24 - min(pt[0] for pt in points.values()))
                    if not .05 <= distance <= .10 or not all(
                            (BOX_MIN_X <= x+distance <= .31 if box else
                             .23 <= x+distance <= .25 and math.hypot(x+distance,y) <= MAX_ARM_REACH_M)
                            for x,y,z in points.values()):
                        return ok, reason
                    # Preflight while still stationary. An unsafe path leaves the load in place.
                    manager = getattr(self.node, "manager", None)
                    if manager is not None and not manager.navigator.drop_reverse_clear(distance):
                        if box and not blocked_rescan and all(box_recheck_needed(p) for p in points.values()):
                            blocked_rescan = True
                            logger.info("box_reverse_blocked_rescan; no base motion")
                            continue
                        logger.warning("drop_reverse_not_clear; retaining inventory")
                        return ok, reason
                    offset = (-distance, 0.)
                    backed_up = True
                elif backed_up and not all(p[2]==BOX_RELEASE for p in points.values()):
                    return ok, reason
                else:
                    centered = center_step(points)
                    if centered:
                        dx,dy,turn = centered
                        offset = (dx,dy)
                        logger.info("box_center_step offset=%s yaw_delta=%.4f",offset,turn)
                    else:
                        offset=box_step(points) if any(p[2]==BOX_RELEASE for p in points.values()) else drop_approach_offset(points)
                if offset is None:
                    logger.info('bin_sorter_approach_unavailable points=%s',points)
                    return ok,reason
                step=math.hypot(*offset)
                now=time.monotonic()
                if deadline is None:deadline=now+MAX_DROP_APPROACH_SECONDS
                if (moves>=MAX_DROP_APPROACH_STEPS or total+step>MAX_DROP_APPROACH_TRAVEL_M+1e-9
                        or now>=deadline):
                    return False,'drop_approach_budget_exhausted'
                logger.info('bin_sorter_approach step=%s offset_base=%s total=%.3f range_m=%.1f',
                            moves+1,offset,total,MAX_DROP_APPROACH_RANGE_M)
                self.drop_points_base.clear();self.last_marker_checks.clear()
                self._interiors = {}
                args = offset if turn is None else (*offset,turn)
                if not await reposition(*args):
                    return False,'drop_approach_unconfirmed'
                if before is not None:
                    after=self._drop_odometry()
                    if after is None:
                        return False,'drop_approach_odometry_unconfirmed'
                    distance=math.dist((after['x'],after['y']),(before['x'],before['y']))
                    if not .04<=distance<=.25:
                        return False,'drop_approach_progress_unconfirmed'
                    total+=distance
                else:
                    total+=step
                moves+=1
                if total>MAX_DROP_APPROACH_TRAVEL_M+1e-9:
                    return False,'drop_approach_budget_exhausted'
                # The next iteration rescans, recalibrates and replans IK before release.
        finally:
            self._drop_approach_anchors={}

    async def empty_at_home(self, sides: list[str] | None = None) -> tuple[bool, str | None]:
        """Scan ID 0 / ID 3 markers from SCAN view and empty recorded items with vision-guided sweep."""
        targets = sides if sides is not None else self.sortable_sides()
        blocked = self.unverified_sides | self.pending_releases
        incomplete = [s + ":inventory_unverified" for s in targets if s in blocked]
        targets = [s for s in targets if s not in blocked]
        if not targets:
            return not incomplete, ",".join(incomplete) or None
        logger.info("bin_sorter_started sides=%s counts=%s", targets, {s: len(self.bins[s]) for s in targets})
        self.drop_points_base = {}
        try:
            try:
                self.drop_points_base = await self.scan_for_sides(targets)
            except RuntimeError as exc:
                return False, str(exc)

            for side in targets:
                if not self.dry_run and MARKER_FOR_SIDE[side] not in self.drop_points_base:
                    incomplete.append(side + ":marker_unconfirmed")
                    continue
                marker = MARKER_FOR_SIDE[side]
                point = self.drop_points_base.get(marker)
                if not self.dry_run and point is not None and point[0] < (BOX_MIN_X if point[2]==BOX_RELEASE else self.clearance.outside_x):
                    if not self._drop_target_matches_anchor(marker, point):
                        return False, "drop_approach_target_changed"
                    logger.info("bin_sorter_too_close side=%s x=%.3f", side, point[0])
                    incomplete.append(side + ":drop_too_close")
                    continue
                reference = self._interiors[marker][0] if marker in getattr(self, "_interiors", {}) else point
                if not self.dry_run and not self._drop_target_matches_anchor(marker, reference):
                    return False, "drop_approach_target_changed"
                self._clearance_blocked = False
                drop_pulses = await self._plan_drop(side)
                if drop_pulses is None:
                    issue = "drop_clearance" if self._clearance_blocked else "drop_pose_unconfirmed"
                    incomplete.append(f"{side}:{issue}")
                    continue
                count = min(MAX_ITEMS_PER_BIN, max(1, len(self.bins[side])) if sides is not None else len(self.bins[side]))
                hover, _ = BIN_ARM_PULSES[side]
                sweep_map = BIN_PICK_SWEEP_PULSES[side]
                for idx in range(count):
                    logger.info("bin_sorter_item side=%s index=%s/%s marker=%s", side, idx + 1, count, MARKER_FOR_SIDE[side])
                    ok = await self._move_steps(
                        (GRIPPER_OPEN_PULSE, 0.6),
                        (hover, 1.3),
                    )
                    if not ok:
                        return False, "servo_unavailable"
                    before = await self._fresh_hover_frame()
                    if before is None and not self.dry_run:
                        incomplete.append(side + ":camera_unavailable")
                        break
                    order = detect_bin_sweep_order(before, side)
                    before_color = None
                    before_texture = None
                    gripped = False
                    used_slots = set()
                    for slot_name in order:
                        used_slots.add(slot_name)
                        pick_pose = sweep_map[slot_name]
                        ok = await self._move_steps(
                            (pick_pose, 1.0),
                            (GRIPPER_CLOSE_PULSE, 0.7),
                            (hover, 1.2),
                        )
                        if not ok:
                            return False, "servo_unavailable"
                        actual_grip = (await self._read_gripper_pulse() if self.dry_run
                                       else await self._transfer_grip(side, "grasp"))
                        if actual_grip is None and not self.dry_run:
                            self._motion_fault = True
                            self.unverified_sides.add(side)
                            return False, "gripper_feedback_unavailable"
                        logger.info(
                            "bin_sorter_grasp_check side=%s slot=%s actual_pulse=%s threshold=%s",
                            side,
                            slot_name,
                            actual_grip,
                            GRIPPER_HELD_MAX_PULSE,
                        )
                        if actual_grip is None or 155 < actual_grip <= GRIPPER_HELD_MAX_PULSE:
                            if not self.dry_run:
                                lifted = await self._fresh_hover_frame()
                                # A caught rim can hide the colored item instead of lifting it.
                                if before_color is None:
                                    before_color = bin_foreground(before).mean()
                                def texture(frame):
                                    if frame is None:
                                        return 0.
                                    import cv2
                                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                                    return float(cv2.Laplacian(gray, cv2.CV_32F).var())
                                if before_texture is None:
                                    before_texture = texture(before)
                                flat_occlusion = before_texture >= 25 and texture(lifted) < .08 * before_texture
                                shifted = bin_structure_match(before, lifted).get("shifted", False)
                                if shifted:
                                    logger.warning("bin_sorter_rim_displaced side=%s slot=%s", side, slot_name)
                                if lifted is None or shifted or flat_occlusion or (before_color >= 0.08 and bin_foreground(lifted).mean() < .4 * before_color):
                                    logger.warning("bin_sorter_grasp_occluded side=%s slot=%s", side, slot_name)
                                    self.unverified_sides.add(side)
                                    if not await self._move_steps((GRIPPER_OPEN_PULSE, 0.6)):
                                        return False, "servo_unavailable"
                                    if lifted is None:
                                        return False, "camera_unavailable"
                                    # The bin itself may have moved. A pre-grasp slot order
                                    # is unsafe to reuse until the view has recovered.
                                    restored_cache = [None, False]
                                    def restored(frame):
                                        if frame is not None and frame is restored_cache[0]:
                                            return restored_cache[1]
                                        color_restored = bin_view_restored(before, frame)
                                        structure = bin_structure_match(before, frame)
                                        logger.info("bin_sorter_view_check side=%s slot=%s stamp_ns=%s "
                                                    "color_restored=%s structure=%s", side, slot_name,
                                                    getattr(self, "_last_hover_stamp_ns", None),
                                                    color_restored, structure)
                                        ok_view = False if (structure.get('shifted') or (shifted and not structure['ok'])) else (color_restored or structure['ok'])
                                        restored_cache[0], restored_cache[1] = frame, ok_view
                                        return ok_view
                                    # Use the existing 0.8s fresh-frame window, at most
                                    # two captures. No arm target or duration is added.
                                    reopened = await self._fresh_hover_frame(accept=restored)
                                    if reopened is None or not restored(reopened):
                                        logger.warning("bin_sorter_view_unconfirmed side=%s slot=%s", side, slot_name)
                                        return False, side + ":bin_view_unconfirmed"
                                    # A USB reconnect or operator stop can invalidate
                                    # feedback while the camera recovers. Reconfirm hover.
                                    actual = await self._read_positions((1, 2, 3, 4, 5))
                                    if (self.node is not None and
                                            (not self._motion_allowed() or actual is None
                                             or len(actual) != 5
                                             or not all(abs(a-b) <= 20 for a, b in zip(actual, hover)))):
                                        self._motion_fault = True
                                        return False, "bin_recovery_pose_unconfirmed"
                                    self.unverified_sides.discard(side)
                                    before = reopened
                                    before_color = None
                                    before_texture = None
                                    # Recompute the remaining sweep order from this
                                    # visible configuration, keeping each slot single-use.
                                    order[order.index(slot_name)+1:] = [name for name in detect_bin_sweep_order(reopened, side) if name not in used_slots]
                                    logger.info("bin_sorter_view_recovered side=%s slot=%s", side, slot_name)
                                    continue
                            gripped = True
                            break
                        # Empty jaw: release and try the next position inside the bin
                        logger.info("bin_sorter_empty_grasp side=%s slot=%s retrying_next_slot", side, slot_name)
                        if not await self._move_steps((GRIPPER_OPEN_PULSE, 0.5)):
                            return False, "servo_unavailable"
                    if not gripped:
                        logger.info("bin_sorter_bin_empty_early side=%s item=%s/%s", side, idx + 1, count)
                        incomplete.append(side + ":grasp_unconfirmed")
                        break
                    # Keep the basket blocked across lost replies and cancelled transfers.
                    self.unverified_sides.add(side)
                    self._drop_active = True
                    try:
                        ok, err = await self._drop_to_side(side, drop_pulses)
                    finally:
                        self._drop_active = False
                    if not ok:
                        return False, err
                    # Count the completed release and retraction, without a post-drop image.
                    logger.info("bin_sorter_drop_cycle_complete side=%s item=%s visual_check=skipped",
                                side, idx + 1)
                    if self.bins[side]:
                        self.bins[side].pop()
                    self.unverified_sides.discard(side)
                if self.bins[side] and not any(reason.startswith(side + ":") for reason in incomplete):
                    incomplete.append(side + ":item_limit")
            logger.info("bin_sorter_finished ok=%s incomplete=%s", not incomplete, incomplete)
            return not incomplete, ",".join(incomplete) or None
        finally:
            if not self._motion_fault and not await self._move_steps((TRAVEL_PULSES, 1.3)):
                raise RuntimeError("travel_pose_unconfirmed")

    async def _solve_direct_ik(
        self,
        xyz: tuple[float, float, float],
        *,
        pitch: float = 60.0,
        pitch_range: tuple[float, float] = (30.0, 80.0),
    ) -> tuple[int, ...] | None:
        if self.dry_run:
            return FALLBACK_DROP_PULSES["left" if xyz[1] >= 0 else "right"]
        from kinematics_msgs.srv import SetRobotPose
        from .navigator import await_ros_future

        self._ensure_ros_io()
        if not self._ik_client.service_is_ready():
            return None
        ox, oy, oz = self.fk_offset
        req = SetRobotPose.Request(
            position=[float(xyz[0] - ox), float(xyz[1] - oy), float(xyz[2] - oz)],
            pitch=float(pitch),
            pitch_range=[float(pitch_range[0]), float(pitch_range[1])],
            resolution=2.0,
        )
        try:
            res = await asyncio.wait_for(await_ros_future(self._ik_client.call_async(req)), timeout=3.0)
        except Exception as exc:
            logger.warning("bin_sorter_direct_ik_error xyz=%s error=%s", xyz, exc)
            return None
        if res is None or not res.success or len(res.pulse) != 5:
            return None
        pulses = tuple(int(round(v)) for v in res.pulse)
        return pulses if all(2 <= v <= 998 for v in pulses) else None

    async def _scan_front_marker(
        self,
        marker_id: int,
        *,
        box_in_m: float,
        drop_z_m: float,
        marker_size_m: float,
        quick: bool = False,
    ) -> tuple[int, tuple[float, float, float] | None, str | None]:
        """Scan one front-mounted box marker. The first view that reads it wins.

        A held item hangs at the bottom of the image. OBSERVE looks farther down, which puts
        a near marker higher in the image, above the item. quick skips the remaining views.
        """
        if not await self._move_steps((TRAVEL_PULSES, 1.3)):
            raise RuntimeError("travel_pose_unconfirmed")
        if not await self._calibrate_fk_offset(TRAVEL_PULSES):
            raise RuntimeError("drop_calibration_unconfirmed")
        if self.dry_run:
            return 3, (0.24, 0.08 if marker_id == 0 else -0.08, drop_z_m), None

        async def observe(timeout_s):
            samples = (await self.sample_front_markers(
                (marker_id,), box_in_m=box_in_m, marker_size_m=marker_size_m, timeout_s=timeout_s
            )).get(marker_id, [])
            raw, point, reason = marker_assessment(samples)
            if point is not None:
                raw = (point[0], point[1], max(MIN_DROP_Z_M, float(drop_z_m)))
            return len(samples), raw, reason

        best = await observe(3.0)
        views = ((OBSERVE_PULSES, 1.2), (SCAN_PULSES, 0.9), (pan_pulses(20), 0.9), (pan_pulses(-20), 0.9))
        for view, duration in views[:1] if quick else views:
            if best[1] is not None:
                break
            if not await self._move_steps((view, duration)):
                break
            seen = await observe(2.0)
            if seen[1] is not None or seen[0] > best[0]:
                best = seen
        return best

    def _odom_pose(self) -> dict[str, float] | None:
        """Fresh wheel odometry, or None. Never fall back to an old pose."""
        ready = getattr(self.node, "local_odom_ready", None)
        pose = getattr(self.node, "odom_position", None)
        if not isinstance(pose, dict) or not callable(ready) or not ready():
            return None
        return dict(pose)

    def start_marker_watch(self, material: str | None) -> None:
        """Read the box marker as soon as it shows up on the drive home. Never moves anything."""
        self.stop_marker_watch()
        self._return_sighting = None
        side = BIN_OF.get(material)
        if side is not None and not self.dry_run:
            self._marker_watch = asyncio.create_task(self._watch_marker(MARKER_FOR_SIDE[side]))

    def stop_marker_watch(self) -> None:
        task, self._marker_watch = self._marker_watch, None
        if task is not None:
            task.cancel()

    async def _watch_marker(self, marker_id: int) -> None:
        box_in = float(os.environ.get("JUBJUB_FRONT_BOX_IN_M", FRONT_BOX_IN_M))
        size = float(os.environ.get("JUBJUB_MARKER_SIZE_M", MARKER_SIZE_M))
        rows: list = []
        while True:
            try:
                found = (await self.sample_front_markers(
                    (marker_id,), box_in_m=box_in, marker_size_m=size, timeout_s=.5, enough=1)).get(marker_id)
                odom = self._odom_pose()
                if found and odom is not None:
                    rows = [*rows[-7:], (found[-1], odom)]
                    here = [shift_by_odom(p, seen, odom) for p, seen in rows]
                    raw = marker_assessment([p for p in here if p is not None])[0]
                    if raw is not None and math.hypot(raw[0], raw[1]) <= MAX_DROP_APPROACH_RANGE_M:
                        if self._return_sighting is None:
                            logger.info("direct_drop_marker_seen_on_return marker=%d raw=%s", marker_id, raw)
                        self._return_sighting = (raw, odom, time.monotonic(), marker_id)
            except Exception as exc:
                logger.debug("direct_drop_marker_watch_error: %s", exc)
            await asyncio.sleep(.1)

    def _open_approach_step(self, step, raw):
        """The planned forward step, or the longest shorter one the map accepts.

        Near the wall the full step can end in a blocked cell, though a shorter one already
        brings the box within reach.
        """
        navigator = getattr(getattr(self.node, "manager", None), "navigator", None)
        pose = getattr(self.node, "position", None)
        if navigator is None or not isinstance(pose, dict):
            return step

        def is_open(dx, dy):
            c, s = math.cos(pose["yaw"]), math.sin(pose["yaw"])
            return all(navigator.approach_allowed(pose["x"] + (dx * c - dy * s) * k / 10,
                                                  pose["y"] + (dx * s + dy * c) * k / 10)
                       for k in range(1, 11))

        length = math.hypot(*step)
        shorter = [(step[0] * m / length, step[1] * m / length)
                   for m in (.18, .16, .14, .12, .10, .08) if m < length - .005]
        for option in (step, *shorter, (.07, 0.0)):
            if is_open(*option):
                if option != step:
                    logger.info("direct_drop_front_shorter_step raw=%s planned=%s used=%s", raw, step, option)
                return option
        logger.warning("direct_drop_front_blocked raw=%s planned=%s pose=%s", raw, step, pose)
        return None

    def _take_return_sighting(self, marker_id: int):
        """The marker read on the drive home, moved to the current pose, or None."""
        self.stop_marker_watch()
        seen, self._return_sighting = self._return_sighting, None
        odom = self._odom_pose()
        if (seen is None or odom is None or seen[3] != marker_id
                or time.monotonic() - seen[2] > RETURN_SIGHTING_MAX_AGE_S):
            return None
        point = shift_by_odom(seen[0], seen[1], odom, max_move=RETURN_SIGHTING_MAX_MOVE_M,
                              max_turn_deg=RETURN_SIGHTING_MAX_TURN_DEG)
        logger.info("direct_drop_return_sighting marker=%d seen=%s now=%s", marker_id, seen[0], point)
        return None if point is None else (point, odom)

    def drop_zone_items(self, drop_xyz, *, box_in_m: float) -> dict[str, list[tuple[float, float, float]]]:
        """Currently observed trash in and beside the box, in base_footprint."""
        from rclpy.time import Time

        zones: dict[str, list[tuple[float, float, float]]] = {"box": [], "floor": []}
        tracks = getattr(getattr(self.node, "manager", None), "latest_tracks", None)
        if self.dry_run or not isinstance(tracks, list):
            return zones
        for source, keys in (("odom", ("odom_x", "odom_y", "odom_z")), ("map", ("x", "y", "z"))):
            points = {i: tuple(float(t[k]) for k in keys) for i, t in enumerate(tracks)
                      if t["observed"] and t["material"] in BIN_OF and ("odom_x" in t) == (source == "odom")}
            if not points:
                continue
            try:
                tf = self.node.tf_buffer.lookup_transform("base_footprint", source, Time())
            except Exception as exc:
                logger.info("drop_check_transform_unavailable %s", exc)
                continue
            for point in self._to_base(points, source, tf).values():
                zone = drop_zone(point, drop_xyz, box_in_m=box_in_m)
                if zone is not None:
                    zones[zone].append(point)
        return zones

    async def confirm_drop(self, drop_xyz, before, *, box_in_m: float) -> str:
        """Look into the box after release: "confirmed", "missed" (new item beside it) or "unconfirmed"."""
        begin = getattr(self.node, "begin_observation", None)
        if self.dry_run or not callable(begin):
            return "unconfirmed"
        manager = self.node.manager
        for view in (SCAN_PULSES, OBSERVE_PULSES):
            if not await self._move_steps((view, 1.2)):
                return "unconfirmed"
            begin()
            last = manager.latest_tracks
            votes = {"box": 0, "floor": 0}
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and self._motion_allowed():
                if manager.latest_tracks is not last:
                    last = manager.latest_tracks
                    now = self.drop_zone_items(drop_xyz, box_in_m=box_in_m)
                    # Old contents and litter that was already there prove nothing about this item.
                    votes["box"] += len(now["box"]) > len(before["box"])
                    votes["floor"] += any(all(math.dist(p[:2], q[:2]) > .10 for q in before["floor"])
                                          for p in now["floor"])
                    if max(votes.values()) >= 3:
                        break
                await asyncio.sleep(.03)
            logger.info("drop_check view=%s votes=%s before=%s", view, votes, {k: len(v) for k, v in before.items()})
            if votes["floor"] >= 2:
                return "missed"
            if votes["box"] >= 2:
                return "confirmed"
        return "unconfirmed"

    async def direct_drop_front(
        self,
        material: str,
        reposition=None,
        *,
        box_in_m: float | None = None,
        drop_z_m: float | None = None,
        marker_size_m: float | None = None,
    ) -> tuple[bool, str | None]:
        """Drop an item already held in the gripper onto a front-mounted ArUco box (no side bins)."""
        side = BIN_OF.get(material)
        if side is None:
            return False, f"unknown_material:{material}"
        marker_id = MARKER_FOR_SIDE[side]
        def setting(value, name, default):
            return float(os.environ.get(name, default) if value is None else value)

        box_in = setting(box_in_m, "JUBJUB_FRONT_BOX_IN_M", FRONT_BOX_IN_M)
        marker_size = setting(marker_size_m, "JUBJUB_MARKER_SIZE_M", MARKER_SIZE_M)
        safe_z = max(MIN_DROP_Z_M, setting(drop_z_m, "JUBJUB_FRONT_DROP_Z_M", FRONT_BOX_HEIGHT_M + .11))

        moves = 0
        total = 0.0
        self.last_drop_check = None
        deadline = time.monotonic() + MAX_DROP_APPROACH_SECONDS
        try:
            drop_xyz: tuple[float, float, float] | None = None
            # (drop point, odom pose) of the last full marker reading
            sighting = self._take_return_sighting(marker_id)
            backups = 0
            while True:
                count, raw, reason = await self._scan_front_marker(
                    marker_id, box_in_m=box_in, drop_z_m=safe_z, marker_size_m=marker_size,
                    quick=sighting is not None or backups > 0,
                )
                logger.info(
                    "direct_drop_front_scan material=%s marker=%d count=%d raw=%s reason=%s",
                    material, marker_id, count, raw, reason,
                )
                odom = self._odom_pose()
                if raw is not None:
                    sighting = (raw, odom) if odom is not None else None
                elif sighting is not None and odom is not None:
                    # Close to the box the low marker leaves the camera view.
                    raw = shift_by_odom(*sighting, odom)
                    logger.info("direct_drop_front_from_memory marker=%d seen=%s now=%s",
                                marker_id, sighting[0], raw)
                step = None
                if raw is None:
                    # Too close, or hidden behind the held item: look again from farther away.
                    navigator = getattr(getattr(self.node, "manager", None), "navigator", None)
                    if (sighting is not None or backups >= MAX_MARKER_BACKUPS or not callable(reposition)
                            or navigator is None or not navigator.drop_reverse_clear(.10)):
                        return False, f"{side}:marker_unconfirmed"
                    backups += 1
                    step = (-.10, 0.0)
                elif raw[0] >= FRONT_MIN_DROP_X_M and math.hypot(raw[0], raw[1]) <= MAX_ARM_REACH_M:
                    drop_xyz = (raw[0], raw[1], safe_z)
                    break

                if step is None and callable(reposition):
                    step = front_box_approach_step(raw)
                    if step is not None and step[0] > 0:
                        step = self._open_approach_step(step, raw)
                if step is None:
                    # Allow a gentle bearing clamp when already close to arm reach (no box collision).
                    # Farther than the shortfall, the item would land in front of the box.
                    radius = math.hypot(raw[0], raw[1])
                    if radius > FRONT_DIRECT_REACH_M + FRONT_REACH_SHORTFALL_M:
                        return False, "drop_approach_unconfirmed"
                    if raw[0] >= FRONT_MIN_DROP_X_M:
                        clamped = clamp_to_arm_reach((raw[0], raw[1], safe_z), max_reach=FRONT_DIRECT_REACH_M, min_z=MIN_DROP_Z_M)
                        if clamped[0] >= FRONT_MIN_DROP_X_M:
                            drop_xyz = clamped
                            break
                    return False, f"{side}:{'drop_too_close' if raw[0] < FRONT_MIN_DROP_X_M else 'marker_unconfirmed'}"

                step_dist = math.hypot(*step)
                if (
                    moves >= MAX_DROP_APPROACH_STEPS
                    or total + step_dist > MAX_DROP_APPROACH_TRAVEL_M + 1e-9
                    or time.monotonic() >= deadline
                ):
                    return False, "drop_approach_budget_exhausted"

                if step[0] < 0:
                    manager = getattr(self.node, "manager", None)
                    if manager is not None and manager.navigator is not None and not manager.navigator.drop_reverse_clear(-step[0]):
                        return False, f"{side}:drop_too_close"

                # A lower or panned scan view may have found the marker. Never drive in that pose.
                if self._expected_arm != TRAVEL_PULSES and not await self._move_steps((TRAVEL_PULSES, 1.0)):
                    return False, "drop_approach_unconfirmed"
                logger.info("direct_drop_front_approach step=%d offset=%s", moves + 1, step)
                if not await reposition(*step):
                    return False, "drop_approach_unconfirmed"
                moves += 1
                total += step_dist

            drop_pulses = await self._solve_direct_ik(drop_xyz)
            if drop_pulses is None:
                return False, f"{side}:drop_pose_unconfirmed"

            approach_xyz = (drop_xyz[0], drop_xyz[1], min(0.30, drop_xyz[2] + 0.06))
            approach_pulses = await self._solve_direct_ik(approach_xyz)

            before = self.drop_zone_items(drop_xyz, box_in_m=box_in)
            above = [(approach_pulses, 1.4)] if approach_pulses is not None else []
            self._drop_active = True
            try:
                if not await self._move_steps(*above, (drop_pulses, 1.4)):
                    return False, "drop_pose_unconfirmed"
                # Opening over the box is safe either way. The reading only tells what was released.
                held = None if self.dry_run else await self._transfer_grip(side, "drop")
                if not await self._move_steps((GRIPPER_OPEN_PULSE, 0.7), *above):
                    return False, "drop_pose_unconfirmed"
            finally:
                self._drop_active = False

            if self.bins[side]:
                self.bins[side].pop()
            seen = await self.confirm_drop(drop_xyz, before, box_in_m=box_in)
            lost = held is not None and not 155 < held <= PICK_HELD_MAX_PULSE
            self.last_drop_check = "lost" if lost and seen == "unconfirmed" else seen
            logger.info("direct_drop_front_complete material=%s marker=%d xyz=%s grip=%s check=%s",
                        material, marker_id, drop_xyz, held, self.last_drop_check)
            if self._motion_fault:
                return False, "drop_check_pose_unconfirmed"
            return True, None
        finally:
            if not self._motion_fault and not await self._move_steps((TRAVEL_PULSES, 1.3)):
                raise RuntimeError("travel_pose_unconfirmed")


async def _cli_main() -> None:
    """Standalone test CLI: python3 -m jubjub_robot.bin_sorter [--scan-only] [--dry-run] [--side left|right]."""
    import rclpy
    from rclpy.node import Node
    from tf2_ros import Buffer, TransformListener

    import argparse
    parser = argparse.ArgumentParser(description="Stationary bin diagnostic. Scan and side modes move the arm.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--scan-only", action="store_true")
    group.add_argument("--side", choices=("left", "right"))
    group.add_argument("--passive", action="store_true", help="Observe the current camera pose without moving.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    rclpy.init()
    node = Node("jubjub_bin_sorter_cli")
    node.tf_buffer = Buffer()
    node._tf_listener = TransformListener(node.tf_buffer, node)
    sorter = BinSorter(node, dry_run=args.dry_run)

    from .main import spin_ros

    spin_task = asyncio.create_task(spin_ros(node))
    try:
        if args.passive:
            points = await sorter.scan_markers(timeout_s=4.0)
            for mid, (count, raw, reason) in sorted(sorter.last_marker_checks.items()):
                print(marker_guidance(mid, count, raw, reason))
            issue = marker_layout_issue(points)
            if issue == "drop_zones_overlap":
                print("보류　두 투하 중심이 겹칩니다. 마커 배치와 방향을 확인하세요.")
            elif issue == "drop_zones_reversed":
                print("보류　차체 앞을 기준으로 ID 0은 왼쪽, ID 3은 오른쪽에 놓으세요.")
            elif issue:
                print("보류　현재 카메라 자세에서 두 투하 구역을 모두 확인하지 못했습니다.")
            else:
                for mid, (x, y, _) in sorted(points.items()):
                    print(f"ID {mid}　계산한 투하 중심　앞 {100*x:.1f}cm　{'왼쪽' if y >= 0 else '오른쪽'} {100*abs(y):.1f}cm")
            print("현재 카메라 자세의 관측입니다. 팔 도달 동작과 실제 배출은 시험하지 않았습니다.", flush=True)
            if issue:
                raise SystemExit(2)
        elif args.scan_only:
            try:
                pts = await sorter.scan_for_sides(["left", "right"])
                print("스캔 결과 (base_footprint m):", pts)
                if not sorter.dry_run and set(pts) != set(MARKER_FOR_SIDE.values()):
                    raise RuntimeError("marker_unconfirmed")
                for side in MARKER_FOR_SIDE:
                    if await sorter._plan_drop(side) is None:
                        raise RuntimeError(side + ":drop_pose_unconfirmed")
                    print(side, "투하 자세 계산 통과")
            finally:
                if not await sorter._move_steps((TRAVEL_PULSES, 1.3)):
                    raise RuntimeError("travel_pose_unconfirmed")
        else:
            res = await sorter.empty_at_home(sides=[args.side])
            print("분리배출 결과:", res)
            if not res[0]:
                raise RuntimeError(res[1] or "sort_unconfirmed")
    finally:
        spin_task.cancel()
        await asyncio.gather(spin_task, return_exceptions=True)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    asyncio.run(_cli_main())
