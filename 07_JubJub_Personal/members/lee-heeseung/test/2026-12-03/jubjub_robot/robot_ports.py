"""Interfaces shared by real implementations and test substitutes."""
from typing import Protocol

from .robot_types import MapTrack, NavigationResult, Pose, Stamp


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
