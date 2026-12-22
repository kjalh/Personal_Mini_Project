"""로봇 WebSocket 입력은 문서의 snake_case 계약을 검증해요."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[int, Field(gt=0, le=9223372036854775807, strict=True)]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecoveryHeartbeat(Input):
    """Connection liveness only. Carries no inferred pose or operating state."""
    pass


class Position(Input):
    x: Finite
    y: Finite


class Pose(Position):
    yaw: Finite


class Status(Input):
    state: Literal["idle", "working", "returning", "paused", "error", "emptying"]
    patrol_id: Identifier | None = None
    # 지도에서 위치를 못 잡았으면 null이에요. 배터리와 상태는 그대로 받아요.
    position: Pose | None
    battery_voltage: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)]

    @model_validator(mode="after")
    def patrol_state(self):
        if self.state in ("working", "returning", "paused") and self.patrol_id is None:
            raise ValueError("작업 중이면 순찰 번호가 필요해요")
        if self.state == "idle" and self.patrol_id is not None:
            raise ValueError("대기 중에는 순찰 번호가 없어요")
        return self


class Hello(Status):
    pending_count: Annotated[int, Field(ge=0, strict=True)]


class PointArrived(Input):
    patrol_id: Identifier
    seq: Annotated[int, Field(ge=0, le=32767, strict=True)]
    result: Literal["arrived", "skipped"]
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def valid_reason(self):
        if (self.result == "skipped" and not (self.reason or "").strip()) or (
            self.result == "arrived" and self.reason is not None
        ):
            raise ValueError("건너뛴 지점에만 사유를 넣어 주세요")
        return self


class PatrolEnd(Input):
    patrol_id: Identifier
    result: Literal["completed", "stopped", "aborted"]


class DetectionInput(Input):
    detection_id: UUID
    patrol_id: Identifier
    material: Literal["plastic", "can", "glass", "general"]
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    position: Position
    image: str = Field(repr=False, min_length=1)


class PickResult(Input):
    detection_id: UUID
    patrol_id: Identifier
    result: Literal["collected", "failed"]
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def valid_reason(self):
        if self.reason is not None and self.result != "failed":
            raise ValueError("실패한 수거에만 사유를 넣어 주세요")
        return self


class ErrorInput(Input):
    code: Literal["path_blocked", "pick_failed_repeatedly", "low_battery", "return_failed", "device_failure"]
    patrol_id: Identifier | None = None
    action: Literal["returning", "stopped"]
    position: Position
    detail: str | None = Field(default=None, max_length=2000)


class PatrolPathInput(Input):
    """patrol_route·patrol_plan·patrol_trail의 공통 형식이에요. 점 개수 상한은 서비스에서 확인해요."""

    patrol_id: Identifier
    points: list[Position] = Field(max_length=100000)


class AckInput(Input):
    result: Literal["accepted", "rejected"]
    reason: str | None = Field(default=None, max_length=1000)


class StampInput(Input):
    sec: int
    nanosec: Annotated[int, Field(ge=0, lt=1_000_000_000, strict=True)]


class XYZ(Position):
    z: Finite


class DebugTrackInput(Input):
    track_id: Annotated[int, Field(ge=0, le=2**64 - 1, strict=True)]
    class_id: int
    class_name: str = Field(max_length=128)
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    bbox: list[int] = Field(min_length=4, max_length=4)
    depth_m: Finite
    depth_sample_ratio: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    observed: bool
    last_seen: StampInput
    position: XYZ


class DebugTelemetryInput(Input):
    battery_voltage: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)] | None = None
    lidar_healthy: bool | None = None
    servo_ready: bool | None = None
    motion_block_reason: str | None = Field(default=None, max_length=128)


class DebugDetectionInput(Input):
    class_id: int
    class_name: str = Field(max_length=128)
    confidence: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    bbox: list[int] = Field(min_length=4, max_length=4)
    has_depth: bool
    depth_m: Finite


class DebugFrameInput(Input):
    detections: list[DebugDetectionInput] | None = Field(default=None, max_length=256)
    stamp: StampInput
    frame_id: str = Field(max_length=128)
    image_frame_id: str = Field(max_length=128)
    image_width: Annotated[int, Field(gt=0, le=8192, strict=True)] | None = None
    image_height: Annotated[int, Field(gt=0, le=8192, strict=True)] | None = None
    jpeg: str = Field(repr=False, min_length=4, max_length=1_400_000)
    tracks: list[DebugTrackInput] = Field(max_length=256)
    active_track_id: Annotated[int, Field(ge=0, le=2**64 - 1, strict=True)] | None = None
    robot_state: str | None = Field(default=None, max_length=64)
    phase: str | None = Field(default=None, max_length=64)
    phase_detail: str | None = Field(default=None, max_length=200)
    telemetry: DebugTelemetryInput | None = None


DATA_TYPES = {
    "hello": Hello,
    "status": Status,
    "recovery_heartbeat": RecoveryHeartbeat,
    "point_arrived": PointArrived,
    "patrol_end": PatrolEnd,
    "detection": DetectionInput,
    "pick_result": PickResult,
    "error": ErrorInput,
    "ack": AckInput,
    "patrol_route": PatrolPathInput,
    "patrol_plan": PatrolPathInput,
    "patrol_trail": PatrolPathInput,
    "debug_frame": DebugFrameInput,
}


class RobotMessage(Input):
    type: Literal[
        "hello",
        "status",
        "recovery_heartbeat",
        "point_arrived",
        "patrol_end",
        "detection",
        "pick_result",
        "error",
        "ack",
        "patrol_route",
        "patrol_plan",
        "patrol_trail",
        "debug_frame",
    ]
    message_id: UUID
    request_id: UUID | None = None
    occurred_at: AwareDatetime
    data: dict

    @model_validator(mode="after")
    def valid_payload(self):
        DATA_TYPES[self.type].model_validate(self.data)
        if (self.type == "ack") != (self.request_id is not None):
            raise ValueError("ack에만 응답 대상 번호를 넣어 주세요")
        return self

    def payload(self):
        return DATA_TYPES[self.type].model_validate(self.data)
