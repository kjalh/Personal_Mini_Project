"""Patrol recovery timing and the measured cost of getting back to home."""

import math
import os
from dataclasses import dataclass


MIN_DRIVE_VOLTAGE = 9.8


@dataclass(frozen=True)
class PatrolPolicy:
    recovery_timeout_s: float = 30.0
    # Patrol 84: 10.349 V to 10.285 V across 1.376 m of odometry.
    return_volts_per_m: float = 0.047

    def __post_init__(self) -> None:
        if not all(math.isfinite(v) and v > 0 for v in (self.recovery_timeout_s, self.return_volts_per_m)):
            raise ValueError("Recovery timeout and return consumption must be finite and positive")

    @classmethod
    def from_env(cls) -> "PatrolPolicy":
        return cls(
            float(os.getenv("JUBJUB_MOTION_RECOVERY_SECONDS", cls.recovery_timeout_s)),
            float(os.getenv("JUBJUB_RETURN_VOLTS_PER_M", cls.return_volts_per_m)),
        )

    def required_home_voltage(self, distance_m: float) -> float:
        return MIN_DRIVE_VOLTAGE + distance_m * self.return_volts_per_m
