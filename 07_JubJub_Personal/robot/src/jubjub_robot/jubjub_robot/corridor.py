"""교실 지도에서 팀 순찰용 복도 경유지를 계산한다."""
import math

import numpy as np

try:
    from scipy.ndimage import label as _ndimage_label
except ImportError:
    _ndimage_label = None

STEP = 1.5          # 팀 주행은 3m 미만 직선에서 끝점만 전송
TURN_FIRST = 120    # 120도 넘게 틀어져 있으면 제자리 회전 먼저
WALL = 0.5          # 복도 찾기: 벽에서 안쪽으로 뺄 여유 (m)
NOISE = 1           # 복도 찾기: 한 줄에 검은 점 1개 이하면 빈 줄 취급
MIN_GAP = 0.25      # 복도 찾기: 최소 복도 폭 (m)
SPACE = 0.6         # 복도 찾기: 복도 간 최소 간격 (m)
THICK = 2           # 복도 찾기: 벽을 2칸(10cm) 두껍게 칠해 틈새 차단
NEAR = 0.3          # 0.3m 이내로 너무 가까운 경유지는 생략


def _runs(empty, lo, res):   # 빈 칸(True)이 이어지는 구간들 → [(시작 m, 끝 m), ...]
    # np.r_: 양 끝에 0을 이어 붙임 / np.diff: 앞뒤 값 차이 계산 (0→1 시작, 1→0 끝)
    d = np.diff(np.r_[0, np.asarray(empty, int), 0])
    # np.where: 조건에 맞는 칸 번호 찾기 / tolist(): NumPy 배열을 파이썬 리스트로 변환
    starts, ends = np.where(d == 1)[0].tolist(), np.where(d == -1)[0].tolist()
    return [(lo + s * res, lo + (e - 1) * res) for s, e in zip(starts, ends)]


def find_corridor(msg, sx, sy):   # 지도에서 가운데 통로와 양쪽 책상 사이 복도 찾기. 실패 시 None
    if msg is None:
        return None
    try:
        res = msg.info.resolution
        if not math.isfinite(res) or res <= 0:
            return None
        ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
        # np.asarray(...).reshape(세로, 가로): 1줄짜리 지도 데이터를 2차원 격자 표로 변환
        occ = np.asarray(msg.data).reshape(msg.info.height, msg.info.width) > 50

        wall = occ.copy()
        for _ in range(THICK):
            wall[1:] |= wall[:-1].copy(); wall[:-1] |= wall[1:].copy()
            wall[:, 1:] |= wall[:, :-1].copy(); wall[:, :-1] |= wall[:, 1:].copy()
        free = ~wall   # ~: True/False 뒤집기 (벽이 아닌 빈 칸)

        row, col = math.floor((sy - oy) / res), math.floor((sx - ox) / res)
        if not (0 <= row < msg.info.height and 0 <= col < msg.info.width and free[row, col]):
            return None
        if _ndimage_label is not None:
            labels, _ = _ndimage_label(free)
            room = labels == labels[row, col]
        else:
            room = np.zeros_like(free)
            room[row, col] = True
            while True:
                grow = room.copy()
                grow[1:] |= room[:-1]
                grow[:-1] |= room[1:]
                grow[:, 1:] |= room[:, :-1]
                grow[:, :-1] |= room[:, 1:]
                grow &= free
                if (grow == room).all():
                    break
                room = grow

        rs, cs = room.sum(axis=1), room.sum(axis=0)   # .sum(axis=1/0): 가로줄/세로줄마다 빈 칸 개수 합산
        rows, cols = np.where(rs > rs.max() / 2)[0], np.where(cs > cs.max() / 2)[0]
        m = int(WALL / res)
        r0, r1, c0, c1 = rows.min() + m, rows.max() - m, cols.min() + m, cols.max() - m
        x0, y0 = ox + c0 * res, oy + r0 * res
        box = occ[r0:r1 + 1, c0:c1 + 1]

        a, b = max(_runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda g: g[1] - g[0])
        mid, cm = (a + b) / 2, int(((a + b) / 2 - x0) / res)
        left, right = [], []
        for part, lanes in ((box[:, :cm], left), (box[:, cm:], right)):
            for lo, hi in _runs(part.sum(axis=1) <= NOISE, y0, res):
                y = (lo + hi) / 2
                if hi - lo >= MIN_GAP and (not lanes or y - lanes[-1] >= SPACE):
                    lanes.append(y)
        return mid, (b - a) / 2, left, right
    except (ValueError, IndexError):
        return None


def corridor_route(found, a, b):   # a → b 복도 경유지 목록 [..., b] (복도 없으면 직선)
    if found is None:
        return [b]
    mid, half, left, right = found

    def lane(p):   # 점 p가 속한 가장 가까운 가로 복도의 y 좌표
        if abs(p[0] - mid) <= half:
            return p[1]
        side = left if p[0] < mid else right
        return min(side, key=lambda y: abs(y - p[1]), default=p[1])

    ya, yb = lane(a), lane(b)
    way = [(a[0], ya), (b[0], yb)] if abs(ya - yb) < SPACE / 2 else [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]
    out = []
    for p in way:
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:   # math.dist: 두 점 직선 거리(m)
            out.append(p)
    return out + [b]
