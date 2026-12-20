"""Require fresh odometry showing sustained low speed and negligible displacement."""
import math
import threading
from collections import deque


class StopMonitor:
    def __init__(self):
        self.samples = deque(maxlen=150)
        self.lock = threading.Lock()
        self.last_drive_command = -math.inf
        self.generation = 0

    def command(self, received, vx, vy, wz):
        # A nonzero command can precede the first moving odometry sample.
        if (not all(math.isfinite(v) for v in (vx, vy, wz))
                or math.hypot(vx, vy) > .001 or abs(wz) > .001):
            with self.lock:
                self.last_drive_command = max(received, self.last_drive_command)

    def update(self, stamp, received, x, y, yaw, vx, vy, wz):
        with self.lock:
            if (not all(math.isfinite(v) for v in (stamp, received, x, y, yaw, vx, vy, wz))
                    or self.samples and (stamp < self.samples[-1][0] or received < self.samples[-1][1])):
                self.generation += 1
                self.samples.clear()
                return False
            if self.samples and stamp == self.samples[-1][0]:
                return False
            self.samples.append((stamp, received, x, y, yaw, vx, vy, wz))
            return True

    def invalidate(self):
        with self.lock:
            self.generation += 1
            self.samples.clear()

    def stopped(self, since, now):
        with self.lock:
            if not math.isfinite(now) or not math.isfinite(since) or now - self.last_drive_command < .5:
                return False
            history = [s for s in self.samples if s[1] >= now-.65]
        # Arm commands check the whole history. A stop request also requires
        # a fresh window after the request, with its own displacement anchor.
        if not self._stationary(history, now):
            return False
        if history[0][1] >= since:
            return True
        return self._stationary([s for s in history if s[1] >= since], now)

    def motion_observed(self, since):
        with self.lock:
            return (self.last_drive_command >= since or any(
                v[1] >= since and (math.hypot(v[5], v[6]) > .02 or abs(v[7]) > .05)
                for v in self.samples))

    @staticmethod
    def _stationary(recent, now):
        if (len(recent) < 3 or now-recent[-1][1] > .25
                or recent[-1][1]-recent[0][1] < .5
                or any(b[1]-a[1] > .25 for a,b in zip(recent,recent[1:]))):
            return False
        return StopMonitor._still(recent, recent[0])

    def stationary_anchor(self, since, previous=None):
        # Do not allow motion or invalidation to age out during a data gap.
        with self.lock:
            history = [s for s in self.samples if s[1] >= since]
            if not history or self.last_drive_command >= since:
                return None
            generation, first = previous or (self.generation, history[0])
            if generation != self.generation or not self._still(history, first):
                return None
            return generation, first

    @staticmethod
    def _still(recent, first):
        return all(math.hypot(s[5], s[6]) <= .02 and abs(s[7]) <= .05
                   and math.hypot(s[2]-first[2], s[3]-first[3]) <= .01
                   and abs(math.remainder(s[4]-first[4], 2*math.pi)) <= .02
                   for s in recent)
