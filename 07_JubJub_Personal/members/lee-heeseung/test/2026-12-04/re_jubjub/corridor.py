# 복도 따라 가기 (B안): 지도에서 가운데 통로와 가로 복도를 찾고 (12-03 patrol.py의 find_route),
# 서버 점 사이를 "지금 복도 → 가운데 통로 → 다음 점 복도 → 점" 순서로 지나갈 점들을 만든다.
# 같은 복도 안이거나 복도를 못 찾으면 곧게 간다 (A안과 같음).

import math

import numpy as np

# ===== 설정 =====
WALL = 0.5      # 방 벽에서 이만큼(m) 안쪽만 본다
NOISE = 1       # 한 줄에 검은 점이 이 개수 이하면 빈 줄로 본다 (지도 잡음 무시). 복도를 못 찾으면 올리기
MIN_GAP = 0.25  # 빈 줄이 이 폭(m) 이상 이어져야 복도로 본다
SPACE = 0.6     # 같은 쪽 복도끼리 이보다(m) 가까우면 하나만 남긴다. 두 점의 복도가 이 반보다 가까우면 같은 복도
THICK = 2       # 지도의 벽을 몇 칸(1칸 5cm) 두껍게 볼지 (벽 틈으로 방 밖까지 새는 것 막기)
NEAR = 0.3      # 지나갈 점이 이보다(m) 가까우면 뺀다 (짧게 가려고 제자리에서 도는 것 막기)
# ================


# True가 이어지는 구간들 → [(시작 m, 끝 m), ...]   (lo: 첫 칸의 좌표, res: 칸 크기)
def runs(empty, lo, res):
    out, s = [], None
    for k, e in enumerate(list(empty) + [False]):   # 끝에 False를 붙여 마지막 구간도 닫히게
        if e and s is None:
            s = k
        if not e and s is not None:
            out.append((lo + s * res, lo + (k - 1) * res))
            s = None
    return out


# 지도에서 가운데 통로 x, 통로 반폭, 왼쪽·오른쪽 복도 y들을 찾는다 (12-03 find_route에서 4)만 다름)
def find_route(msg, sx, sy):
    res = msg.info.resolution
    ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
    g = np.array(msg.data).reshape(msg.info.height, msg.info.width)   # g[행=y, 열=x]
    occ = g > 50                                   # 100 = 벽·책상
    wall = occ.copy()
    for _ in range(THICK):                         # 벽을 THICK칸 두껍게 → 벽 틈으로 번져 나가지 않게
        wall[1:] |= wall[:-1].copy()
        wall[:-1] |= wall[1:].copy()
        wall[:, 1:] |= wall[:, :-1].copy()
        wall[:, :-1] |= wall[:, 1:].copy()
    free = ~wall

    # 1) 로봇 자리에서 빈칸을 따라 번져 나가 방 안만 고른다 (벽 밖 잡음 빼기)
    room = np.zeros_like(free)
    room[int((sy - oy) / res), int((sx - ox) / res)] = True
    while True:
        grow = room.copy()
        grow[1:] |= room[:-1]      # 위아래 왼오른 한 칸씩 번짐
        grow[:-1] |= room[1:]
        grow[:, 1:] |= room[:, :-1]
        grow[:, :-1] |= room[:, 1:]
        grow &= free               # 빈칸으로만
        if (grow == room).all():
            break
        room = grow

    # 2) 방이 넓게 걸친 행·열만 남기고, 벽에서 WALL만큼 안쪽 네모를 본다
    rows = np.where(room.sum(axis=1) > room.sum(axis=1).max() / 2)[0]
    cols = np.where(room.sum(axis=0) > room.sum(axis=0).max() / 2)[0]
    m = int(WALL / res)
    r0, r1, c0, c1 = rows.min() + m, rows.max() - m, cols.min() + m, cols.max() - m
    x0, x1, y0 = ox + c0 * res, ox + c1 * res, oy + r0 * res
    box = occ[r0:r1 + 1, c0:c1 + 1]

    # 3) 가운데 통로: 세로로 검은 점이 거의 없는 가장 넓은 구간의 가운데
    a, b = max(runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda gap: gap[1] - gap[0])
    mid = (a + b) / 2
    cm = int((mid - x0) / res)

    # 4) 가로 복도: 통로 양쪽 따로, 가로로 검은 점이 거의 없는 구간의 가운데 y (뒷벽 쪽도 가운데로)
    left, right = [], []
    for part, lanes in ((box[:, :cm], left), (box[:, cm:], right)):
        for lo, hi in runs(part.sum(axis=1) <= NOISE, y0, res):
            y = (lo + hi) / 2
            if hi - lo >= MIN_GAP and (not lanes or y - lanes[-1] >= SPACE):   # 바로 앞 줄과 너무 붙으면 버림
                lanes.append(y)
    return mid, (b - a) / 2, left, right


def find(msg, x, y):   # 지도와 지금 위치 → (통로 x, 통로 반폭, 왼쪽 복도들, 오른쪽 복도들). 못 찾으면 None
    if msg is None:
        return None
    try:
        return find_route(msg, x, y)
    except (ValueError, IndexError):
        return None


def route(found, a, b):   # a에서 b까지 지나갈 점들 [..., b]
    if found is None:
        return [b]                                    # 복도를 못 찾음 → 곧게 (A안)
    mid, half, left, right = found

    def lane(p):   # p가 있는 복도의 y. 가운데 통로 안이면 p의 y 그대로
        if abs(p[0] - mid) <= half:
            return p[1]
        side = left if p[0] < mid else right   # 통로에서 p와 같은 쪽 복도들 중 가장 가까운 것
        return min(side, key=lambda y: abs(y - p[1]), default=p[1])

    ya, yb = lane(a), lane(b)
    if abs(ya - yb) < SPACE / 2:
        way = [(a[0], ya), (b[0], yb)]                        # 같은 복도: 복도 가운데를 따라
    else:
        way = [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]  # 내 복도 → 가운데 통로 → b 복도
    out = []
    for p in way:   # 너무 가까운 점은 뺀다
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:
            out.append(p)
    return out + [b]
