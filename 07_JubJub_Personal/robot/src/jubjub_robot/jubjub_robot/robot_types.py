"""Shared data contracts at the Python boundaries (not ROS message definitions)."""
from enum import Enum
from typing import Any, Literal, TypedDict

JsonObject = dict[str, Any]
EventKind = Literal["point_arrived", "patrol_end", "detection", "pick_result", "error"]
EndResult = Literal["completed", "stopped", "aborted"]
LIDAR_FAULTS = frozenset({"lidar_heartbeat_missing", "lidar_unhealthy"})
PAUSABLE_MOTION_FAULTS = LIDAR_FAULTS | {"pose_or_battery_unavailable", "navigation_not_ready"}


class NavigationResult(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    PAUSED = "paused"


class XY(TypedDict):
    x: float
    y: float


class Pose(XY):
    yaw: float


class XYZ(XY):
    z: float


class Stamp(TypedDict):
    sec: int
    nanosec: int


class _ImageCandidateOptional(TypedDict, total=False):
    depth_m: float


class ImageCandidate(_ImageCandidateOptional):
    stamp: Stamp
    frame_id: str
    bbox: list[int]
    class_id: int
    class_name: str
    confidence: float
    depth_sample_ratio: float
    has_depth: bool


class TrackMetadata(TypedDict):
    track_id: int
    class_id: int
    class_name: str
    confidence: float
    bbox: list[int]
    depth_m: float
    depth_sample_ratio: float
    observed: bool
    last_seen: Stamp


class OdomXYZ(TypedDict, total=False):
    odom_x: float
    odom_y: float
    odom_z: float


class _TrackConfirmation(TypedDict, total=False):
    near_marker_box: bool
    material_changed: bool


class MapTrack(TrackMetadata, XYZ, OdomXYZ, _TrackConfirmation):
    material: str


class DebugTrack(TrackMetadata):
    position: XYZ


class DebugDetection(TypedDict):
    class_id: int
    class_name: str
    confidence: float
    bbox: list[int]
    has_depth: bool
    depth_m: float


class _DebugFrameOptional(TypedDict, total=False):
    detections: list[DebugDetection]
    image_width: int
    image_height: int


class DebugFrame(_DebugFrameOptional):
    stamp: Stamp
    frame_id: str
    image_frame_id: str
    jpeg: bytes
    tracks: list[DebugTrack]


class Waypoint(XY):
    seq: int
