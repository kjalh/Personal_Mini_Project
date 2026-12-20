"""Conservative geometry for alternate pickup poses and short keepout exits."""
import math
from types import SimpleNamespace as NS

import numpy as np
from scipy import ndimage

from .patrol_goal import BASE_RADIUS, Grid


def raw_grid(msg):
    m = msg.metadata
    return Grid(NS(header=msg.header, data=msg.data,
                   info=NS(width=m.size_x, height=m.size_y, origin=m.origin,
                           resolution=m.resolution)), frame="odom")


def footprint_clear(grid, xy, low, high):
    """Check every cell intersecting a .16 m disc, including unknown map edges."""
    if not all(math.isfinite(v) for v in xy):
        return False
    i, j = grid.indices(*xy)
    n = math.ceil(BASE_RADIUS / grid.res) + 1
    ii, jj = np.meshgrid(np.arange(i-n, i+n+1), np.arange(j-n, j+n+1), indexing="ij")
    dx, dy = (jj+.5)*grid.res, (ii+.5)*grid.res
    xx = grid.x + grid.c*dx - grid.s*dy
    yy = grid.y + grid.s*dx + grid.c*dy
    hit = (xx-xy[0])**2 + (yy-xy[1])**2 <= (BASE_RADIUS+grid.res/math.sqrt(2))**2
    h, w = grid.cells.shape
    if np.any(hit & ((ii < 0) | (ii >= h) | (jj < 0) | (jj >= w))):
        return False
    cells = grid.cells[np.clip(ii[hit], 0, h-1), np.clip(jj[hit], 0, w-1)]
    return bool(cells.size and np.all((cells >= low) & (cells <= high)))


def in_odom(xy, pose, odom):
    a = odom["yaw"] - pose["yaw"]
    c, s = math.cos(a), math.sin(a)
    dx, dy = xy[0]-pose["x"], xy[1]-pose["y"]
    return odom["x"]+dx*c-dy*s, odom["y"]+dx*s+dy*c


def escape_progress(before, current, signed):
    """Reject sideways motion, unintended rotation or progress in the wrong direction."""
    dx,dy = current["x"]-before["x"],current["y"]-before["y"]
    forward = dx*math.cos(before["yaw"])+dy*math.sin(before["yaw"])
    lateral = dy*math.cos(before["yaw"])-dx*math.sin(before["yaw"])
    yaw = math.remainder(current["yaw"]-before["yaw"],2*math.pi)
    progress = forward if signed > 0 else -forward
    safe = (-.01 <= progress <= abs(signed)+.04 and abs(lateral) <= .035
            and abs(yaw) <= math.radians(5))
    return safe,progress


def physical_clear(static, local, points, pose, odom):
    return bool(points) and all(
        footprint_clear(static, p, 0, 64)
        and footprint_clear(local, in_odom(p, pose, odom), 0, 253)
        and 0 <= local.sample(*in_odom(p, pose, odom)) < 253
        for p in points)


def approach_positions(start, target, standoff):
    if not all(math.isfinite(v) for v in (*start, *target, standoff)) or not .1 <= standoff <= .3:
        return []
    angle = math.atan2(start[1]-target[1], start[0]-target[0])
    nominal = (target[0]+standoff*math.cos(angle), target[1]+standoff*math.sin(angle))
    points = []
    for radius in (standoff, min(.29, standoff+.05)):
        for deg in (0, 20, -20, 40, -40, 60, -60, 90, -90, 110, -110):
            a = angle + math.radians(deg)
            p = target[0]+radius*math.cos(a), target[1]+radius*math.sin(a)
            # #627 needs about 27 cm extra travel to reach a clear side of the same object.
            # The manager separately enforces and charges its existing total detour budget.
            if math.dist(start, p) <= math.dist(start, nominal)+.35 and p not in points:
                points.append(p)
    return sorted(points, key=lambda p: math.dist(start, p))


def escape_plan(mask, cost, static, local, pose, odom):
    """One straight forward/back exit, <=30 cm. Never cross a real obstacle."""
    start = pose["x"], pose["y"]
    if mask.sample(*start) < 0 or footprint_clear(mask,start,0,0):
        return None
    free = mask.cells == 0
    clearance = ndimage.distance_transform_edt(np.pad(free,1))[1:-1,1:-1]*mask.res
    safe_centers = clearance >= BASE_RADIUS+mask.res/math.sqrt(2)
    if not safe_centers.any():
        return None
    distance = ndimage.distance_transform_edt(~safe_centers)*mask.res
    for length in np.arange(.06, .301, .02):
        for direction in (1., -1.):
            signed = float(direction*length)
            vx, vy = signed*math.cos(pose["yaw"]), signed*math.sin(pose["yaw"])
            count = max(1, math.ceil(length / min(.01, mask.res/2, local.res/2, static.res/2)))
            points = [(start[0]+vx*k/count, start[1]+vy*k/count) for k in range(count+1)]
            end = points[-1]
            if any(mask.sample(*p) < 0 for p in points):
                continue
            if not (footprint_clear(mask, end, 0, 0) and 0 <= cost.sample(*end) < 99):
                continue
            indices = [mask.indices(*p) for p in points]
            if any(not (0 <= i < distance.shape[0] and 0 <= j < distance.shape[1]) for i,j in indices):
                continue
            depths = [distance[i,j] for i,j in indices]
            # Never move deeper into the mask or re-enter it after leaving.
            if any(b > a+1e-8 for a,b in zip(depths, depths[1:])):
                continue
            if physical_clear(static, local, points, pose, odom):
                return signed, end
    return None


def escape_turn(mask, cost, static, local, pose, odom):
    """Probe headings without moving. Both frames turn together about the base."""
    pt = pose["x"], pose["y"]
    if mask.sample(*pt) < 0 or not physical_clear(static, local, [pt], pose, odom):
        return None
    for degrees in (30, -30, 60, -60, 90):
        delta = math.radians(degrees)
        turned = dict(pose, yaw=pose["yaw"] + delta)
        wheels = dict(odom, yaw=odom["yaw"] + delta)
        if escape_plan(mask, cost, static, local, turned, wheels) is not None:
            return delta
    return None


def predict_pose(anchor, wheels):
    """Carry a trusted map pose forward using relative odometry in SE(2)."""
    _, pose, previous = anchor
    x, y = in_odom((wheels["x"], wheels["y"]), previous, pose)
    yaw = math.remainder(pose["yaw"] + wheels["yaw"] - previous["yaw"], 2*math.pi)
    return dict(x=x, y=y, yaw=yaw)


def pose_error(a, b):
    return (math.hypot(a["x"]-b["x"], a["y"]-b["y"]),
            abs(math.remainder(a["yaw"]-b["yaw"], 2*math.pi)))


def jump_anchor(history, sample):
    stamp, pose, wheels = sample
    if history and stamp == history[-1][0]:
        return None
    if history and not 0 < stamp-history[-1][0] <= 750_000_000:
        history.clear()
    while history and stamp-history[0][0] > 4_500_000_000:
        history.popleft()
    for anchor in history:
        distance, yaw = pose_error(predict_pose(anchor, wheels), pose)
        if distance >= .45 or yaw >= math.radians(25):
            return anchor
    history.append(sample)
    return None




def narrow_lane(mask, start, goal):
    """Recognize repeated, aligned north/south gaps on the room keepout grid."""
    x, y = start
    gx, gy = goal
    if abs(gy-y) < .48 or abs(gx-x) > .55 or abs(mask.s) > .001 or mask.c < .999:
        return None
    row, col = mask.indices((x+gx)/2, y)
    last, _ = mask.indices(gx, gy)
    h, w = mask.cells.shape
    if not (0 <= col < w and 0 <= row < h and 0 <= last < h):
        return None
    direction = 1 if last > row else -1
    widths = []
    for i in range(int(row), int(last)+direction, direction):
        line = mask.cells[i]
        if line[col] != 0:
            return None
        left = np.flatnonzero(line[:col] != 0)
        right = np.flatnonzero(line[col:] != 0)
        if not left.size or not right.size:
            continue
        lo, hi = left[-1]+1, col+right[0]
        if (line[lo-1] > 0 and line[hi] > 0 and .45 <= (hi-lo)*mask.res <= .85):
            widths.append((mask.x+(lo+hi)*mask.res/2, mask.y+(i+.5)*mask.res))
    if len(widths)*mask.res < .25:
        return None
    center = float(np.median([v[0] for v in widths]))
    if (max(abs(v[0]-center) for v in widths) > .04
            or abs(x-center) > .42 or abs(gx-center) > .32):
        return None
    # Keep a correctly aligned pass continuous. Only add one anchor after a
    # lateral detour or when approaching the entrance at a large angle.
    gate = None
    if abs(x-center) > .065:
        ahead = max(.23, direction*(widths[0][1]-y)-.23)
        if ahead < abs(gy-y)-.20:
            gate = (center, float(y+direction*ahead))
    return center, gate, direction*math.pi/2
