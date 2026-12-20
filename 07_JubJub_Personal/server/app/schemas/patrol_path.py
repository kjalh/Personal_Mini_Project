from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class PatrolSummary(BaseModel):
    id: str
    robotName: str
    startedAt: datetime
    endedAt: datetime | None
    result: Literal["running", "completed", "stopped", "aborted", "missed"]
    pickups: int
    failed: int
    errors: int
    distanceM: float
    hasPath: bool


class PathPosition(BaseModel):
    x: float
    y: float
    latitude: float | None
    longitude: float | None


class PathPoint(PathPosition):
    t: datetime


class PathDetection(PathPosition):
    id: str
    material: str
    pickupResult: Literal["collected", "failed"] | None
    time: datetime


class PathError(PathPosition):
    code: str
    action: str
    time: datetime


class PatrolPathResponse(BaseModel):
    taskId: str
    points: list[PathPoint]
    detections: list[PathDetection]
    errors: list[PathError]
