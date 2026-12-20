"""파일끼리 주고받는 데이터 모양과 인터페이스 (ROS 메시지 정의 아님)."""
from enum import Enum
from typing import Any, Literal, Protocol, TypedDict

JsonObject = dict[str, Any]
EventKind = Literal["point_arrived", "patrol_end", "detection", "pick_result", "error"]
EndResult = Literal["completed", "stopped", "aborted"]


class NavigationResult(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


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


class MapTrack(TrackMetadata, XYZ):
    material: str


class DebugTrack(TrackMetadata):
    position: XYZ


class DebugFrame(TypedDict):
    stamp: Stamp
    frame_id: str
    image_frame_id: str
    jpeg: bytes
    tracks: list[DebugTrack]


class Waypoint(XY):
    seq: int


# ---- 진짜 구현과 테스트용 가짜가 같이 따르는 모양 ----

class InputsPort(Protocol):
    position: Pose | None
    battery_voltage: float | None
    jpeg: bytes | None
    jpeg_received_at: float
    tracks_received_at: float

    def ready(self) -> bool: ...
    def motion_ready(self) -> bool: ...
    def is_track_fresh(self, stamp: Stamp) -> bool: ...


class NavigatorPort(Protocol):
    def ready(self) -> bool: ...
    async def go_to(self, x: float, y: float) -> NavigationResult: ...
    async def cancel(self) -> None: ...


class PickPort(Protocol):
    def ready(self) -> bool: ...
    async def pick(self, track: MapTrack) -> tuple[bool, str | None]: ...
