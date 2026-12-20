"""Hardware pick boundary. No verified actuator contract is available yet."""
from .robot_types import MapTrack


class PickExecutor:
    def ready(self) -> bool:
        return False

    async def pick(self, track: MapTrack) -> tuple[bool, str | None]:
        raise RuntimeError("Physical pick is disabled until the real action and safety limits are verified")
