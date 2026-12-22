"""Resolve a patrol destination against the published keepout mask and costmap."""
import math

import numpy as np

# Local costmap footprint and patrol goal checker tolerance, in metres.
BASE_RADIUS = 0.16
ARRIVAL_TOLERANCE = 0.15


class Grid:
    def __init__(self, msg, *, frame="map"):
        info = msg.info
        self.res = info.resolution
        self.x, self.y = info.origin.position.x, info.origin.position.y
        q = info.origin.orientation
        yaw = math.atan2(2 * (q.w*q.z + q.x*q.y), 1 - 2*(q.y*q.y + q.z*q.z))
        self.c, self.s = math.cos(yaw), math.sin(yaw)
        self.cells = np.asarray(msg.data).reshape(info.height, info.width)
        if msg.header.frame_id != frame or not math.isfinite(self.res) or self.res <= 0 or not self.cells.size:
            raise ValueError("invalid patrol grid")

    def indices(self, x, y):
        dx, dy = x - self.x, y - self.y
        if isinstance(x, (int, float, np.number)) and isinstance(y, (int, float, np.number)):
            fx, fy = float(dx), float(dy)
            if math.isfinite(fx) and math.isfinite(fy):
                return (math.floor((-self.s * fx + self.c * fy) / self.res),
                        math.floor((self.c * fx + self.s * fy) / self.res))
            return (-1, -1)
        return (np.floor((-self.s*dx + self.c*dy) / self.res).astype(int),
                np.floor((self.c*dx + self.s*dy) / self.res).astype(int))

    def sample(self, x, y):
        if isinstance(x, (int, float, np.number)) and isinstance(y, (int, float, np.number)):
            dx, dy = float(x) - self.x, float(y) - self.y
            if not (math.isfinite(dx) and math.isfinite(dy)):
                return -1
            i = math.floor((-self.s * dx + self.c * dy) / self.res)
            j = math.floor((self.c * dx + self.s * dy) / self.res)
            h, w = self.cells.shape
            if 0 <= i < h and 0 <= j < w:
                return int(self.cells[i, j])
            return -1
        i, j = self.indices(x, y)
        h, w = self.cells.shape
        valid = (0 <= i) & (i < h) & (0 <= j) & (j < w)
        return np.where(valid, self.cells[np.clip(i, 0, h-1), np.clip(j, 0, w-1)], -1)

    def centers(self):
        i, j = np.indices(self.cells.shape)
        dx, dy = (j + 0.5)*self.res, (i + 0.5)*self.res
        return self.x + self.c*dx - self.s*dy, self.y + self.s*dx + self.c*dy


def approach_allowed(mask_msg, cost_msg, goal):
    """Reject a known blocked pickup pose without asking Nav2 to recover there."""
    if mask_msg is not None and Grid(mask_msg).sample(*goal) != 0:
        return False
    # OccupancyGrid encodes inscribed/lethal as 99/100 (not raw cost 253/254).
    return cost_msg is None or 0 <= Grid(cost_msg).sample(*goal) < 99


def patrol_goal(mask_msg, cost_msg, start, goal):
    """Keep ordinary goals; project forbidden goals onto the connected known floor."""
    if mask_msg is None:
        return None
    from scipy import ndimage
    mask = Grid(mask_msg)
    value = mask.sample(*goal)
    if value == 0:
        return goal
    if value < 0 or cost_msg is None:
        return None
    cost = Grid(cost_msg)
    x, y = cost.centers()
    mask_free = mask.sample(x, y) == 0
    # Pad unknown edges. Subtract the half diagonal to measure to a cell edge.
    clearance = (ndimage.distance_transform_edt(np.pad(mask_free, 1))[1:-1, 1:-1]
                 * cost.res - cost.res / math.sqrt(2))
    known = (cost.cells >= 0) & (cost.cells < 99)
    traversable = known & (clearance >= BASE_RADIUS)
    i, j = cost.indices(*start)
    if not (0 <= i < traversable.shape[0] and 0 <= j < traversable.shape[1] and traversable[i, j]):
        return None
    components, _ = ndimage.label(traversable)
    candidates = (components == components[i, j]) & (clearance >= BASE_RADIUS + ARRIVAL_TOLERANCE)
    if not candidates.any():
        return None
    distance = np.where(candidates, (x-goal[0])**2 + (y-goal[1])**2, np.inf)
    best = np.unravel_index(distance.argmin(), distance.shape)
    return float(x[best]), float(y[best])
