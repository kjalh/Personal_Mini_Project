"""금지구역 후보를 검토할 때 쓰는 숫자를 계산해요 (에이전트 도구가 불러요). DB 없이 숫자만 다뤄요.

에이전트(LLM)는 좌표를 직접 만들지 않아요. 후보 번호와 고치기 종류만 고르면
이 모듈이 새 사각형과 그 결과(통로 폭, 잃는 점 수, 순찰 지점에 갈 수 있는지)를 계산해요.

고치기 종류 (changes 항목):
- {"op": "open_aisle", "between": [a, b]}: 두 후보 사이 통로를 OPEN_AISLE_WIDTH까지 넓혀요.
  점을 덜 잃는 쪽 후보의 마주 보는 변을 잘라요.
- {"op": "drop", "id": a}: 후보를 빼요 (지도 잡음일 때).
- {"op": "merge", "ids": [a, b]}: 두 후보를 감싸는 사각형 하나로 합쳐요 (좁은 틈을 아예 막을 때).
"""

import math

import numpy as np

from app.services import map_keepout as mk

# 통로를 열 때 맞추는 폭 (m). 로봇 지름 0.32m에 양쪽 여유를 조금 더했어요.
OPEN_AISLE_WIDTH = 0.45
# 이보다 좁은 후보 사이 틈만 에이전트에게 보여줘요 (m).
GAP_REPORT_WIDTH = 1.0
# 순찰 지점이 금지구역 근처면 이 거리(m) 안의 갈 수 있는 칸으로 옮겨 가요 (로봇 patrol_goal과 비슷하게).
GOAL_SNAP = 0.3
OPS = ("open_aisle", "drop", "merge")


def numbered(zones: list[dict]) -> dict[int, dict]:
    """후보에 1부터 번호를 붙여요. 에이전트와 관리자는 이 번호로 후보를 말해요."""
    return {i: dict(zone) for i, zone in enumerate(zones, start=1)}


def _dots_in(grid: mk.Grid, dots: np.ndarray, rect: dict) -> int:
    return int((mk.rasterize([rect], grid.shape, grid.info) & dots).sum())


def candidates(grid: mk.Grid, dots: np.ndarray, zones: dict[int, dict]) -> list[dict]:
    """후보마다 크기와 점 수예요. 점이 적고 작은 후보는 잡음일 수 있어요."""
    out = []
    for i, rect in zones.items():
        width, depth = rect["x1"] - rect["x0"], rect["y1"] - rect["y0"]
        count = _dots_in(grid, dots, rect)
        out.append(
            {
                "id": i,
                **rect,
                "width_m": round(width, 2),
                "depth_m": round(depth, 2),
                "dots": count,
                "dots_per_m2": round(count / (width * depth), 1) if width * depth > 0 else 0,
            }
        )
    return out


def _facing(a: dict, b: dict) -> tuple[str, float] | None:
    """두 사각형이 마주 보는 방향과 틈(m)이에요. 마주 보지 않으면 None이에요. 겹치면 틈이 음수예요."""
    # 좌표가 0.001m 단위라 틈도 그 단위로 반올림해요 (0.45가 0.4499…로 비교되지 않게)
    if min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]) > 0:
        return "위아래", round(max(a["y0"] - b["y1"], b["y0"] - a["y1"]), 3)
    if min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]) > 0:
        return "좌우", round(max(a["x0"] - b["x1"], b["x0"] - a["x1"]), 3)
    return None


def gaps(grid: mk.Grid, dots: np.ndarray, zones: dict[int, dict]) -> list[dict]:
    """GAP_REPORT_WIDTH보다 좁게 마주 보는 후보 쌍이에요. 로봇이 못 지나가는 틈은 넓히기 미리보기도 붙여요."""
    out = []
    ids = sorted(zones)
    for n, a in enumerate(ids):
        for b in ids[n + 1 :]:
            facing = _facing(zones[a], zones[b])
            if facing is None or facing[1] >= GAP_REPORT_WIDTH:
                continue
            direction, width = facing
            item = {
                "between": [a, b],
                "direction": direction,
                "width_m": round(max(width, 0.0), 2),
                "robot_can_pass": width >= mk.ROBOT_DIAMETER,
            }
            if width < OPEN_AISLE_WIDTH:
                item["open_aisle"] = _open(grid, dots, zones, a, b)[1]  # 넓히면 어떻게 되는지 (또는 error)
            out.append(item)
    return out


def _open(grid: mk.Grid, dots: np.ndarray, zones: dict[int, dict], a: int, b: int) -> tuple[dict, dict]:
    """a, b 사이 통로를 OPEN_AISLE_WIDTH로 넓힌 (새 후보들, 설명)이에요. 안 되면 설명에 error가 있어요."""
    facing = _facing(zones[a], zones[b])
    if facing is None:
        return zones, {"error": f"{a}번과 {b}번은 마주 보지 않아요"}
    direction, width = facing
    if width >= OPEN_AISLE_WIDTH:
        return zones, {"error": f"{a}번과 {b}번 사이는 이미 {width:.2f}m라 넓힐 필요가 없어요"}
    res = grid.info.resolution
    trim = math.ceil((OPEN_AISLE_WIDTH - width) / res - 1e-9) * res

    options = []
    for cut, other in ((a, b), (b, a)):
        rect = dict(zones[cut])
        if direction == "위아래":
            above = rect["y0"] + rect["y1"] > zones[other]["y0"] + zones[other]["y1"]
            side, key, sign = ("아래", "y0", 1) if above else ("위", "y1", -1)
        else:
            right = rect["x0"] + rect["x1"] > zones[other]["x0"] + zones[other]["x1"]
            side, key, sign = ("왼쪽", "x0", 1) if right else ("오른쪽", "x1", -1)
        rect[key] = round(rect[key] + sign * trim, 3)
        span = rect["y1"] - rect["y0"] if direction == "위아래" else rect["x1"] - rect["x0"]
        if span < 2 * res:
            continue
        lost = _dots_in(grid, dots, zones[cut]) - _dots_in(grid, dots, rect)
        options.append((lost, -span, cut, side, rect))
    if not options:
        return zones, {"error": f"{a}번과 {b}번을 잘라도 통로를 {OPEN_AISLE_WIDTH}m로 넓힐 수 없어요"}
    lost, _, cut, side, rect = min(options)
    new = {**zones, cut: rect}
    return new, {
        "old_width_m": round(max(width, 0.0), 2),
        "trimmed": cut,
        "side": side,
        "trim_m": round(trim, 2),
        "lost_dots": lost,
        "dots_left": _dots_in(grid, dots, rect),
        # 잘리는 후보의 점 중 몇 %가 금지구역 밖으로 빠지는지예요. LLM이 나눗셈을 하지 않게 코드가 계산해요.
        "lost_percent": round(100 * lost / max(1, _dots_in(grid, dots, zones[cut])), 1),
        "new_width_m": round(_facing(new[a], new[b])[1], 2),
    }


def apply_changes(
    grid: mk.Grid, dots: np.ndarray, zones: dict[int, dict], changes
) -> tuple[dict[int, dict], list[dict]] | dict:
    """고치기 목록을 차례로 적용해요. (새 후보들, 항목별 결과) 또는 {"error"}를 돌려줘요."""
    if not isinstance(changes, list) or len(changes) > 30:
        return {"error": "changes는 30개 이하의 목록이어야 해요"}
    current, done = dict(zones), []
    for n, change in enumerate(changes, start=1):
        op = change.get("op") if isinstance(change, dict) else None
        if op not in OPS:
            return {"error": f"changes {n}번째: op는 {', '.join(OPS)} 중 하나예요"}
        ids = (
            change.get("between") if op == "open_aisle" else change.get("ids") if op == "merge" else [change.get("id")]
        )
        if (
            not isinstance(ids, list)
            or len(ids) != (1 if op == "drop" else 2)
            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            shape = {"open_aisle": '"between": [a, b]', "drop": '"id": a', "merge": '"ids": [a, b]'}[op]
            return {"error": f"changes {n}번째: {op}는 {shape} 모양이에요"}
        missing = [i for i in ids if i not in current]
        if missing:
            return {"error": f"changes {n}번째: {missing[0]}번 후보가 없어요 (없는 번호이거나 이미 빼거나 합쳤어요)"}
        if op == "drop":
            done.append({"op": op, "id": ids[0], "dots": _dots_in(grid, dots, current.pop(ids[0]))})
        elif op == "merge":
            a, b = ids
            ra, rb = current[a], current[b]
            current[a] = {k: (min if k.endswith("0") else max)(ra[k], rb[k]) for k in ("x0", "x1", "y0", "y1")}
            del current[b]
            done.append({"op": op, "ids": ids, "into": a})
        else:
            current, info = _open(grid, dots, current, *ids)
            if "error" in info:
                return {"error": f"changes {n}번째: {info['error']}"}
            done.append({"op": op, "between": ids, **info})
    return current, done


def describe(done: list[dict]) -> str:
    """적용한 고치기를 관리자에게 보일 문장으로 써요. 숫자가 틀리지 않게 LLM이 아니라 코드가 써요."""
    if not done:
        return "자동 후보를 고치지 않았어요."
    parts = []
    for item in done:
        if item["op"] == "open_aisle":
            a, b = item["between"]
            parts.append(
                f"{a}·{b}번 사이 통로를 {item['old_width_m']}m에서 {item['new_width_m']}m로 넓혔어요 "
                f"({item['trimmed']}번 {item['side']}쪽 {item['trim_m']}m를 줄여 점 {item['lost_dots']}개, "
                f"{item['lost_percent']}%가 빠져요)."
            )
        elif item["op"] == "drop":
            parts.append(f"{item['id']}번 후보(점 {item['dots']}개)를 뺐어요.")
        else:
            parts.append(f"{item['ids'][0]}·{item['ids'][1]}번을 하나로 합쳤어요.")
    return " ".join(parts)


def _flood(seed: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    region = seed & allowed
    while True:
        grown = region.copy()
        grown[1:] |= region[:-1]
        grown[:-1] |= region[1:]
        grown[:, 1:] |= region[:, :-1]
        grown[:, :-1] |= region[:, 1:]
        grown &= allowed
        if (grown == region).all():
            return region
        region = grown


def places(grid: mk.Grid, zones: dict[int, dict], spots: list[dict]) -> list[dict]:
    """분리수거장·순찰 지점마다 금지구역 안인지, 분리수거장에서 갈 수 있는지예요.

    spots: [{"name", "kind": "station"|"point", "x", "y"}]. 분리수거장이 없으면 첫 지점에서 출발해요.
    로봇 반지름만큼 벽·금지구역에서 떨어진 칸으로만 다녀요.
    """
    if not spots:
        return []
    info, (height, _) = grid.info, grid.shape
    mask = mk.rasterize(list(zones.values()), grid.shape, info)
    floor = mk.room_floor(grid)
    radius = max(0, round(mk.ROBOT_DIAMETER / 2 / info.resolution))
    passable = floor & ~mask & ~mk._grow(~floor | mask, radius)
    rows, cols = np.nonzero(passable)
    snap = GOAL_SNAP / info.resolution

    def cell(spot: dict) -> tuple[int, int] | None:
        r = height - 1 - math.floor((spot["y"] - info.origin_y) / info.resolution)
        c = math.floor((spot["x"] - info.origin_x) / info.resolution)
        if not len(rows):
            return None
        d = (rows - r) ** 2 + (cols - c) ** 2
        k = int(np.argmin(d))
        return (int(rows[k]), int(cols[k])) if d[k] <= snap**2 else None

    start = next((s for s in spots if s["kind"] == "station"), spots[0])
    seed = np.zeros_like(passable)
    start_cell = cell(start)
    if start_cell is not None:
        seed[start_cell] = True
    reachable = _flood(seed, passable)

    out = []
    for spot in spots:
        inside = next(
            (i for i, z in zones.items() if z["x0"] <= spot["x"] <= z["x1"] and z["y0"] <= spot["y"] <= z["y1"]), None
        )
        here = cell(spot)
        out.append(
            {
                "name": spot["name"],
                "kind": spot["kind"],
                "x": round(spot["x"], 2),
                "y": round(spot["y"], 2),
                "inside": inside,
                "reachable": bool(here is not None and reachable[here]),
            }
        )
    return out


def overview(grid: mk.Grid, dots: np.ndarray, zones: dict[int, dict], spots: list[dict]) -> dict:
    """후보 목록·좁은 틈·지점 상태·막히는 바닥 넓이를 한 번에 봐요. 기본 자료와 미리보기 도구가 써요."""
    mask = mk.rasterize(list(zones.values()), grid.shape, grid.info)
    floor = mk.room_floor(grid)
    return {
        "candidates": candidates(grid, dots, zones),
        "gaps": gaps(grid, dots, zones),
        "places": places(grid, zones, spots),
        "blocked_floor_m2": round(float((mask & floor).sum()) * grid.info.resolution**2, 2),
    }
