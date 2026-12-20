"""SLAM 지도에서 금지구역(keepout) 사각형을 계산해요. DB 없이 숫자만 다뤄요.

라이다가 낮게 달려 있어서 책상·의자는 다리만 점처럼 찍혀요. Nav2는 점 사이로 지나갈 수 있다고
착각하니까, 작은 점들을 묶어 사각형 금지구역으로 막아요. 순서는 이래요.

1. 방 안 바닥 찾기: 로봇이 지도를 만들기 시작한 자리(SLAM 0, 0)에서 이어진 빈 칸이에요.
2. 작은 점 고르기: 장애물 중 작은 덩어리만 골라요. 벽처럼 큰 덩어리와 방 밖 점은 빼요.
3. 묶기: 가까운 점끼리 한 무리로 묶고, 무리마다 감싸는 사각형을 만들어요.
4. 나누기: 사각형 안에 로봇이 지나갈 만큼 넓은 빈 줄(통로)이 있으면 둘로 나눠요.
   통로는 책상 줄처럼 사각형의 긴 변과 나란한 것만 봐요.
5. 벽까지 늘리기: 사각형과 벽 사이 틈이 로봇보다 좁으면 그 틈까지 막아요.

기준값은 강의실 지도(room_04)에서 사람이 만든 금지구역과 가장 많이 겹치도록 정했어요 (방 안 빈 바닥 기준 IoU 0.78).
"""

import math
import re
from collections import deque
from dataclasses import dataclass

import numpy as np

# 로봇 지름 (m). Nav2 지역 반경 0.16m × 2예요. 이보다 넓은 통로는 막지 않아요.
ROBOT_DIAMETER = 0.32
# 이 칸 수 이하로 이어진 장애물만 "작은 점"(책상·의자 다리)으로 봐요.
MAX_DOT_CELLS = 20
# 점과 점 사이가 이 거리(m) 안이면 한 무리로 묶어요.
CLUSTER_DISTANCE = 0.5
# 점이 이보다 적은 무리는 지도 잡음으로 보고 버려요.
MIN_DOTS = 15
# 방 안 바닥에서 이 칸 수 안에 있는 점만 써요 (벽 너머 점 빼기).
ROOM_MARGIN_CELLS = 2
# 통로 줄에 점이 이만큼까지는 있어도 빈 줄로 봐요 (통로에 놓인 의자 다리 한 칸 등).
AISLE_DOTS = 1
# 너무 큰 지도는 받지 않아요 (계산 시간). 1000×1000칸이면 0.05m 지도로 50m × 50m예요.
MAX_CELLS = 1_000_000

# map_saver가 모르는 칸에 쓰는 밝기예요.
UNKNOWN_PIXEL = 205

NEIGHBORS_8 = [(dr, dc) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc]


class MapError(ValueError):
    """지도 파일이나 값이 잘못됐을 때 써요. 메시지는 관리자·로봇 담당에게 그대로 보여요."""


@dataclass(frozen=True)
class MapInfo:
    """map.yaml 값이에요."""

    resolution: float
    origin_x: float
    origin_y: float
    negate: int = 0
    occupied_thresh: float = 0.65
    free_thresh: float = 0.25


@dataclass(frozen=True)
class Grid:
    occupied: np.ndarray  # 장애물 칸 (bool, 그림 맨 윗줄이 y가 가장 커요)
    free: np.ndarray  # 빈 칸
    info: MapInfo

    @property
    def shape(self) -> tuple[int, int]:
        return self.occupied.shape


def read_pgm(data: bytes) -> np.ndarray:
    """바이너리 PGM(P5, 8비트) 그림을 0~255 배열로 읽어요."""
    match = re.match(rb"P5(?:\s+|#[^\n]*\n)+(\d+)(?:\s+|#[^\n]*\n)+(\d+)(?:\s+|#[^\n]*\n)+(\d+)\s", data)
    if match is None:
        raise MapError("지도 그림은 PGM(P5) 형식이어야 해요")
    width, height, maxval = (int(v) for v in match.groups())
    if not (width > 0 and height > 0 and 0 < maxval <= 255):
        raise MapError("지도 그림의 크기나 밝기 범위가 잘못됐어요")
    if width * height > MAX_CELLS:
        raise MapError(f"지도가 너무 커요 ({width}×{height}칸). {MAX_CELLS:,}칸까지 받아요")
    body = data[match.end() :]
    if len(body) < width * height:
        raise MapError("지도 그림 데이터가 크기보다 짧아요")
    pixels = np.frombuffer(body[: width * height], dtype=np.uint8).reshape(height, width)
    return pixels if maxval == 255 else (pixels.astype(np.uint16) * 255 // maxval).astype(np.uint8)


def to_grid(pixels: np.ndarray, info: MapInfo) -> Grid:
    """Nav2 map_server와 같은 기준으로 칸을 장애물·빈 칸·모름으로 나눠요."""
    if not (info.resolution > 0 and 0 <= info.free_thresh < info.occupied_thresh <= 1):
        raise MapError("지도 해상도나 장애물·빈 칸 기준값이 잘못됐어요")
    darkness = (pixels / 255.0) if info.negate else (255 - pixels.astype(np.float64)) / 255.0
    # map_saver는 모르는 칸을 205로 저장해요. 기준값으로는 빈 칸에 들어가서 따로 빼요.
    unknown = pixels == UNKNOWN_PIXEL
    return Grid(occupied=darkness > info.occupied_thresh, free=(darkness < info.free_thresh) & ~unknown, info=info)


def _label(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """8방향으로 이어진 칸끼리 같은 번호를 붙여요. 장애물 칸은 적어서 단순하게 돌아요."""
    height, width = mask.shape
    labels = np.zeros(mask.shape, np.int32)
    count = 0
    for start in zip(*np.nonzero(mask), strict=True):
        if labels[start]:
            continue
        count += 1
        labels[start] = count
        queue = deque([start])
        while queue:
            r, c = queue.popleft()
            for dr, dc in NEIGHBORS_8:
                rr, cc = r + dr, c + dc
                if 0 <= rr < height and 0 <= cc < width and mask[rr, cc] and not labels[rr, cc]:
                    labels[rr, cc] = count
                    queue.append((rr, cc))
    return labels, count


def _grow(mask: np.ndarray, cells: int) -> np.ndarray:
    """칸을 사방으로 cells칸씩 넓혀요 (정사각형 모양)."""
    if cells <= 0:
        return mask.copy()
    height, width = mask.shape
    padded = np.pad(mask, cells)
    out = np.zeros_like(mask)
    for dr in range(-cells, cells + 1):
        for dc in range(-cells, cells + 1):
            out |= padded[cells + dr : cells + dr + height, cells + dc : cells + dc + width]
    return out


def _cell_of(grid: Grid, x: float, y: float) -> tuple[int, int]:
    info, (height, _) = grid.info, grid.shape
    return height - 1 - math.floor((y - info.origin_y) / info.resolution), math.floor(
        (x - info.origin_x) / info.resolution
    )


def room_floor(grid: Grid) -> np.ndarray:
    """SLAM (0, 0)에서 상하좌우로 이어진 빈 칸이에요. (0, 0)이 빈 칸이 아니면 가장 가까운 빈 칸에서 시작해요."""
    free = grid.free
    if not free.any():
        raise MapError("지도에 빈 바닥이 없어요")
    r, c = _cell_of(grid, 0.0, 0.0)
    rows, cols = np.nonzero(free)
    nearest = int(np.argmin((rows - r) ** 2 + (cols - c) ** 2))
    floor = np.zeros_like(free)
    floor[rows[nearest], cols[nearest]] = True
    while True:
        grown = floor.copy()
        grown[1:] |= floor[:-1]
        grown[:-1] |= floor[1:]
        grown[:, 1:] |= floor[:, :-1]
        grown[:, :-1] |= floor[:, 1:]
        grown &= free
        if (grown == floor).all():
            return floor
        floor = grown


def _widest_aisle(counts: np.ndarray, min_width: int) -> tuple[int, int] | None:
    """빈 줄(점 AISLE_DOTS개 이하)이 min_width줄 이상 이어진 곳 중 가장 넓은 곳 (양 끝 제외)이에요."""
    best, start = None, None
    for i, count in enumerate([*counts, AISLE_DOTS + 1]):
        if count <= AISLE_DOTS and start is None:
            start = i
        elif count > AISLE_DOTS and start is not None:
            if (
                start > 0
                and i < len(counts)
                and i - start >= min_width
                and (best is None or i - start > best[1] - best[0])
            ):
                best = (start, i)
            start = None
    return best


def _split(dots: np.ndarray, box: tuple[int, int, int, int], min_width: int) -> list[tuple[int, int, int, int]]:
    """사각형(r0, r1, c0, c1) 안의 긴 변과 나란한 통로로 나누고, 남은 점을 꼭 맞게 감싸요."""
    r0, r1, c0, c1 = box
    part = dots[r0 : r1 + 1, c0 : c1 + 1]
    rows, cols = np.nonzero(part)
    if not len(rows):
        return []
    r0, r1, c0, c1 = r0 + rows.min(), r0 + rows.max(), c0 + cols.min(), c0 + cols.max()
    part = dots[r0 : r1 + 1, c0 : c1 + 1]
    wide = (c1 - c0) >= (r1 - r0)
    # 가로로 긴 사각형은 가로 통로(빈 행)로, 세로로 긴 사각형은 세로 통로(빈 열)로 나눠요.
    aisle = _widest_aisle(part.sum(axis=1) if wide else part.sum(axis=0), min_width)
    if aisle is None:
        return [(r0, r1, c0, c1)]
    a, b = aisle
    if wide:
        return _split(dots, (r0, r0 + a - 1, c0, c1), min_width) + _split(dots, (r0 + b, r1, c0, c1), min_width)
    return _split(dots, (r0, r1, c0, c0 + a - 1), min_width) + _split(dots, (r0, r1, c0 + b, c1), min_width)


def _gap(line: np.ndarray) -> int:
    """줄을 따라 처음 막힌 칸까지의 빈 칸 수예요. 끝까지 안 막히면 아주 큰 값이에요."""
    hits = np.nonzero(line)[0]
    return int(hits[0]) if len(hits) else 1 << 30


def _reach_walls(box: list[int], blocked: np.ndarray, max_gap: int) -> list[int]:
    """사각형 네 변마다 벽(또는 모르는 칸)까지의 틈 중앙값이 max_gap보다 작으면 그만큼 늘려요."""
    r0, r1, c0, c1 = box
    sides = {
        "left": [_gap(blocked[r, c0 - 1 :: -1]) if c0 > 0 else 0 for r in range(r0, r1 + 1)],
        "right": [_gap(blocked[r, c1 + 1 :]) for r in range(r0, r1 + 1)],
        "top": [_gap(blocked[r0 - 1 :: -1, c]) if r0 > 0 else 0 for c in range(c0, c1 + 1)],
        "bottom": [_gap(blocked[r1 + 1 :, c]) for c in range(c0, c1 + 1)],
    }
    gaps = {side: int(np.median(values)) for side, values in sides.items()}
    grow = {side: gap if gap < max_gap else 0 for side, gap in gaps.items()}
    return [r0 - grow["top"], r1 + grow["bottom"], c0 - grow["left"], c1 + grow["right"]]


def small_dots(grid: Grid) -> np.ndarray:
    """방 안 바닥 가까이에 있는 작은 장애물 점(책상·의자 다리)이에요."""
    labels, _ = _label(grid.occupied)
    sizes = np.bincount(labels.ravel())
    return grid.occupied & (sizes[labels] <= MAX_DOT_CELLS) & _grow(room_floor(grid), ROOM_MARGIN_CELLS)


def find_zones(grid: Grid) -> list[dict]:
    """금지구역 사각형 목록 (SLAM 좌표 m, {x0, x1, y0, y1})을 돌려줘요."""
    info, (height, width) = grid.info, grid.shape
    dots = small_dots(grid)
    blocked = (grid.occupied & ~dots) | (~grid.occupied & ~grid.free)  # 벽과 모르는 칸
    min_width = max(1, math.ceil(ROBOT_DIAMETER / info.resolution))
    reach = max(1, round(CLUSTER_DISTANCE / info.resolution / 2))
    groups, count = _label(_grow(dots, reach))

    boxes = []
    for group in range(1, count + 1):
        members = (groups == group) & dots
        if members.sum() < MIN_DOTS:
            continue
        rows, cols = np.nonzero(members)
        for r0, r1, c0, c1 in _split(members, (rows.min(), rows.max(), cols.min(), cols.max()), min_width):
            if members[r0 : r1 + 1, c0 : c1 + 1].sum() >= MIN_DOTS:
                boxes.append(_reach_walls([r0, r1, c0, c1], blocked, min_width))

    zones = []
    for r0, r1, c0, c1 in boxes:
        r0, r1, c0, c1 = max(0, r0), min(height - 1, r1), max(0, c0), min(width - 1, c1)
        zones.append(
            {
                "x0": round(float(info.origin_x + c0 * info.resolution), 3),
                "x1": round(float(info.origin_x + (c1 + 1) * info.resolution), 3),
                "y0": round(float(info.origin_y + (height - 1 - r1) * info.resolution), 3),
                "y1": round(float(info.origin_y + (height - r0) * info.resolution), 3),
            }
        )
    return sorted(zones, key=lambda z: (-z["y1"], z["x0"]))


def rasterize(zones: list[dict], shape: tuple[int, int], info: MapInfo) -> np.ndarray:
    """칸 가운데가 사각형 안이면 금지예요 (로봇의 예전 make_keepout과 같은 방식)."""
    height, width = shape
    xs = info.origin_x + (np.arange(width) + 0.5) * info.resolution
    ys = info.origin_y + (height - 1 - np.arange(height) + 0.5) * info.resolution
    x, y = np.meshgrid(xs, ys)
    mask = np.zeros(shape, bool)
    for zone in zones:
        mask |= (x >= zone["x0"]) & (x <= zone["x1"]) & (y >= zone["y0"]) & (y <= zone["y1"])
    return mask


def keepout_pgm(mask: np.ndarray) -> bytes:
    """Nav2 keepout 필터용 그림이에요. 검정(0) = 금지, 흰색(255) = 통과."""
    height, width = mask.shape
    return f"P5\n{width} {height}\n255\n".encode() + np.where(mask, 0, 255).astype(np.uint8).tobytes()


def keepout_yaml(info: MapInfo) -> dict:
    """keepout.yaml 내용이에요. 해상도·원점은 원래 지도와 같아요."""
    return {
        "image": "keepout.pgm",
        "mode": "scale",
        "resolution": info.resolution,
        "origin": [info.origin_x, info.origin_y, 0.0],
        "negate": 0,
        "occupied_thresh": 0.65,
        "free_thresh": 0.25,
    }


def overlap(mask: np.ndarray, answer: np.ndarray, floor: np.ndarray) -> float:
    """방 안 빈 바닥에서 두 금지구역이 겹치는 비율(IoU)이에요. 평가용이에요."""
    a, b = mask & floor, answer & floor
    union = (a | b).sum()
    return float((a & b).sum() / union) if union else 1.0
