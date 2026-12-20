"""금지구역 검토 에이전트예요. 코드가 만든 금지구역 후보를 보고 고칠 곳을 판단해 관리자에게 제안해요.

숫자·좌표는 코드(services/keepout_review)가 계산하고, LLM은 고치기 종류(통로 열기·빼기·합치기)를 고르고
왜 그렇게 하는지 설명만 써요. 결과는 새 금지구역(source=agent, proposed)으로 저장되고,
관리자가 지도에서 보고 적용하거나 무시해요. 실행·단계는 판단 로그(agent_runs·agent_steps)와 Langfuse에 남아요.
"""

import json
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import llm, logbook, tracing
from app.models import AgentRun, KeepoutZone, Park, PatrolPoint, RecyclingStation, Robot, Route, RoutePoint, SlamMap
from app.services import keepout_review as review
from app.services import map_keepout as mk
from app.services.robot_coordinates import to_slam

MAX_TOOL_CALLS = 8  # 실행 한 번에 도구 호출 (finish 제외)
MAX_TURNS = 10  # LLM 왕복
SUMMARY_LIMIT = 300  # 관리자에게 보여 줄 금지구역 설명
FINISH_LIMIT = 200  # 실행 요약 (판단 로그 목록 제목)


@dataclass
class Review:
    """한 번 검토하는 동안 쓰는 자료예요."""

    robot: Robot
    zone: KeepoutZone
    grid: mk.Grid
    dots: np.ndarray
    candidates: dict[int, dict]
    spots: list[dict]
    saved: KeepoutZone | None = None


# ---------- 기본 자료 ----------


def prepare(db: Session, robot: Robot, zone: KeepoutZone) -> Review:
    """검토 자료를 준비해요. 후보 번호는 늘 같은 지도의 자동 후보 순서예요.

    에이전트 제안을 다시 검토할 때도 자동 후보에서 새로 시작해요. 웹 지도에 붙는 번호와 설명 속 번호가 같아야 하고,
    이미 고친 사각형을 또 고치지 않게 하려는 거예요. 저장하면 검토한 제안(zone)이 replaced가 돼요.
    """
    slam_map = db.get(SlamMap, zone.slam_map_id)
    base = zone
    if zone.source != "auto":
        base = (
            db.scalar(
                select(KeepoutZone)
                .where(KeepoutZone.slam_map_id == zone.slam_map_id, KeepoutZone.source == "auto")
                .order_by(KeepoutZone.id.desc())
                .limit(1)
            )
            or zone
        )
    info = mk.MapInfo(
        resolution=slam_map.resolution,
        origin_x=slam_map.origin_x,
        origin_y=slam_map.origin_y,
        negate=slam_map.negate,
        occupied_thresh=slam_map.occupied_thresh,
        free_thresh=slam_map.free_thresh,
    )
    grid = mk.to_grid(mk.read_pgm(slam_map.image), info)
    return Review(robot, zone, grid, mk.small_dots(grid), review.numbered(base.rects), _spots(db, robot))


def _spots(db: Session, robot: Robot) -> list[dict]:
    """분리수거장과 지금 경로 순찰 지점의 SLAM 좌표예요. 좌표 기준점이나 경로가 없으면 빈 목록이에요."""
    park = db.get(Park, robot.park_id) if robot.park_id else None
    route = db.scalar(select(Route).where(Route.robot_id == robot.id, Route.is_active.is_(True)))
    if park is None or route is None or len(park.anchor_points or []) < 2:
        return []
    spots = []
    station = db.get(RecyclingStation, route.default_station_id) if route.default_station_id else None
    if station is not None:
        spots.append({"name": station.name, "kind": "station", **to_slam(park.anchor_points, station.lat, station.lng)})
    ids = list(db.scalars(select(RoutePoint.point_id).where(RoutePoint.route_id == route.id).order_by(RoutePoint.seq)))
    points = {p.id: p for p in db.scalars(select(PatrolPoint).where(PatrolPoint.id.in_(ids)))}
    for point_id in ids:
        point = points[point_id]
        spots.append({"name": point.name, "kind": "point", **to_slam(park.anchor_points, point.lat, point.lng)})
    return spots


def collect_basics(ctx: Review) -> dict:
    height, width = ctx.grid.shape
    resolution = ctx.grid.info.resolution
    return {
        "map": {"width_m": round(width * resolution, 2), "height_m": round(height * resolution, 2)},
        "robot": {"diameter_m": mk.ROBOT_DIAMETER, "open_aisle_m": review.OPEN_AISLE_WIDTH},
        **review.overview(ctx.grid, ctx.dots, ctx.candidates, ctx.spots),
    }


# ---------- 도구 ----------

WHY = {"type": "string", "description": "이 도구를 부르는 이유 한 문장 (해요체). 판단 로그에 그대로 보여요"}
CHANGES = {
    "type": "array",
    "description": (
        '고치기 목록. 항목 모양: {"op": "open_aisle", "between": [a, b]} 통로 넓히기, '
        '{"op": "drop", "id": a} 후보 빼기, {"op": "merge", "ids": [a, b]} 두 후보 합치기. '
        "번호는 기본 자료 candidates의 id예요. 고칠 게 없으면 빈 목록이에요."
    ),
    "items": {"type": "object"},
}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": {"why": WHY, **properties},
            "required": ["why", *required],
        },
        "strict": False,
    }


TOOLS = [
    _tool(
        "check_changes",
        "고치기 목록을 적용하면 후보·좁은 틈·지점 상태·막히는 바닥이 어떻게 되는지 미리 봐요. 저장 전에 불러요.",
        {"changes": CHANGES},
        ["changes"],
    ),
    _tool(
        "save_keepout",
        "고친 금지구역을 관리자에게 보낼 제안으로 저장해요. 한 번만 부를 수 있어요. 고칠 게 없어도 빈 목록으로 저장해요.",
        {
            "changes": CHANGES,
            "summary": {
                "type": "string",
                "description": (
                    f"왜 그렇게 판단했는지와 관리자가 확인할 점 ({SUMMARY_LIMIT}자 이내). "
                    "무엇을 고쳤는지와 그 숫자는 코드가 앞에 붙이니 다시 쓰지 않아요"
                ),
            },
        },
        ["changes", "summary"],
    ),
    _tool(
        "finish",
        "검토를 마무리해요. 마지막에 꼭 불러요.",
        {"summary": {"type": "string", "description": f"실행 요약 ({FINISH_LIMIT}자 이내)"}},
        ["summary"],
    ),
]
STEP_TYPES = {"check_changes": "validate", "save_keepout": "propose", "finish": "decide"}
TOOL_LABELS = {"check_changes": "고치기 미리보기", "save_keepout": "금지구역 제안 저장", "finish": "마무리"}


def check_changes(ctx: Review, changes) -> dict:
    applied = review.apply_changes(ctx.grid, ctx.dots, ctx.candidates, changes)
    if isinstance(applied, dict):
        return applied
    zones, done = applied
    return {"applied": done, **review.overview(ctx.grid, ctx.dots, zones, ctx.spots)}


def save_keepout(db: Session, ctx: Review, run: AgentRun, changes, summary) -> dict:
    """새 금지구역(source=agent)을 저장하고, 검토한 후보는 replaced로 바꿔요."""
    if ctx.saved is not None:
        return {"error": "이번 실행에서 이미 저장했어요. finish로 마무리해요"}
    if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= SUMMARY_LIMIT:
        return {"error": f"summary: 1~{SUMMARY_LIMIT}자 글을 넣어요"}
    applied = review.apply_changes(ctx.grid, ctx.dots, ctx.candidates, changes)
    if isinstance(applied, dict):
        return applied
    zones, done = applied
    db.refresh(ctx.zone)
    if ctx.zone.status != "proposed":
        return {"error": "그사이 관리자가 이 후보를 처리했어요. 저장하지 말고 finish로 마무리해요"}

    rects = sorted(zones.values(), key=lambda z: (-z["y1"], z["x0"]))
    floor = mk.room_floor(ctx.grid)
    blocked = int((mk.rasterize(rects, ctx.grid.shape, ctx.grid.info) & floor).sum())
    saved = KeepoutZone(
        slam_map_id=ctx.zone.slam_map_id,
        robot_id=ctx.robot.id,
        source="agent",
        status="proposed",
        rects=rects,
        blocked_cells=blocked,
        agent_run_id=run.id,
        summary=f"{review.describe(done)} {summary.strip()}",
    )
    db.add(saved)
    ctx.zone.status = "replaced"
    db.commit()
    ctx.saved = saved
    return {"saved": saved.id, "applied": done, "zones": len(rects), "summary": saved.summary}


def _run_tool(db: Session, ctx: Review, run: AgentRun, name: str, args: dict) -> dict:
    if name == "check_changes":
        return check_changes(ctx, args.get("changes"))
    if name == "save_keepout":
        return save_keepout(db, ctx, run, args.get("changes"), args.get("summary"))
    summary = args.get("summary")
    if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= FINISH_LIMIT:
        return {"error": f"summary: 1~{FINISH_LIMIT}자 글을 넣어요"}
    return {"finished": True, "summary": summary.strip()}


def _call_tool(db: Session, ctx: Review, run: AgentRun, name: str, arguments: str) -> dict:
    """도구 요청 하나를 실행하고 판단 로그에 남겨요. 잘못된 요청도 error로 돌려줘서 LLM이 고치게 해요."""
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = None
    if not isinstance(args, dict):
        result, args = {"error": "도구 인자는 JSON 객체여야 해요"}, {}
    elif name not in STEP_TYPES:
        result = {"error": f"없는 도구예요. 쓸 수 있는 도구: {', '.join(STEP_TYPES)}"}
    else:
        with tracing.tool_span(name, args) as span:
            result = _run_tool(db, ctx, run, name, args)
            span.update(output=result)
    why = args.pop("why", None)
    logbook.add_step(
        db,
        run,
        step_type=STEP_TYPES.get(name, "decide"),
        title=_step_title(name, result),
        reason=why.strip() if isinstance(why, str) and why.strip() else None,
        tool=name,
        input=args,
        output=result,
    )
    return result


def _step_title(name: str, result: dict) -> str:
    """판단 로그에 보일 한 줄이에요. 숫자가 틀리지 않게 코드가 결과로 만들어요."""
    if "error" in result:
        return f"{TOOL_LABELS.get(name, '도구 요청')}: {result['error']}"
    if name == "check_changes":
        narrow = sum(1 for g in result["gaps"] if not g["robot_can_pass"])
        what = "고치기 없이" if not result["applied"] else f"고치기 {len(result['applied'])}개를 적용해"
        return f"{what} 보면 후보 {len(result['candidates'])}개, 로봇이 못 지나가는 틈 {narrow}개예요"
    if name == "save_keepout":
        return f"금지구역 {result['zones']}개를 제안으로 저장했어요. {review.describe(result['applied'])}"
    return result["summary"]


# ---------- 실행 ----------

INSTRUCTIONS = """\
당신은 실내 순찰 로봇의 지도에서 금지구역(keepout)을 검토하는 도우미예요.
로봇 라이다는 낮게 달려 책상·의자는 다리만 점처럼 찍혀요. 코드가 점들을 묶어 금지구역 후보(사각형)를 만들었어요.
당신은 후보를 고칠지 판단하고, 관리자에게 보낼 금지구역 제안과 설명을 저장해요. 관리자가 적용해야 로봇이 써요.

처음 입력은 코드가 계산한 JSON이에요. 키의 뜻:
- map: 지도 크기(m). robot: 로봇 지름 diameter_m, 통로를 넓힐 때 맞추는 폭 open_aisle_m
- candidates: 후보 목록. id 번호, 좌표(x0~x1, y0~y1, m), 폭 width_m, 깊이 depth_m, 안에 있는 점 수 dots, 밀도 dots_per_m2
- gaps: 1m보다 좁게 마주 보는 후보 쌍. between 번호, direction(위아래/좌우), 틈 width_m,
  robot_can_pass(로봇 지름보다 넓은지). open_aisle_m보다 좁으면 open_aisle에 넓혔을 때 미리보기가 있어요
  (trimmed 잘리는 후보, side 잘리는 변, trim_m, lost_dots 금지구역 밖으로 빠지는 점 수, dots_left 남는 점 수,
  lost_percent 잘리는 후보의 점 중 빠지는 비율 %)
- places: 분리수거장·순찰 지점. inside 들어가 있는 후보 번호(없으면 null), reachable 분리수거장에서 갈 수 있는지.
  빈 목록이면 공원 좌표 기준점이나 순찰 경로가 없어서 확인하지 못한 거예요
- blocked_floor_m2: 금지구역 때문에 막히는 방 안 바닥 넓이

판단 기준:
1. 로봇이 못 지나가는 틈(robot_can_pass false)을 봐요.
   - open_aisle의 lost_percent가 10 이하면 통로를 열어요(open_aisle).
     통로 쪽으로 삐져나온 의자 다리 몇 개 때문에 책상 줄이 커진 경우가 많아요.
   - lost_percent가 10보다 크면 실제 가구가 이어진 것이라 그대로 둬요.
2. 로봇이 지나갈 수 있는 틈은 그대로 둬요. Nav2가 알아서 피해 가요.
3. 점이 아주 적고(20개 미만) 작은 후보(폭·깊이 모두 0.7m 미만)는 지도 잡음일 수 있어요. 빼요(drop).
4. 순찰 지점이나 분리수거장이 후보 안에 있거나(inside) 갈 수 없으면(reachable false), 그 원인이 된 후보를
   고칠 수 있으면 고치고, 아니면 설명에 관리자가 확인할 점으로 적어요.
5. 두 후보 사이가 좁은데 둘 다 점이 빽빽하면 합쳐도(merge) 돼요. 꼭 필요할 때만 해요.

일하는 순서:
1. 기본 자료를 보고 고칠 곳을 찾아요.
2. check_changes로 고친 결과를 미리 봐요. 새로 못 지나가는 틈이 생기거나 지점에 못 가게 되면 고쳐서 다시 봐요.
3. save_keepout으로 저장해요. 고칠 게 없어도 빈 목록과 설명으로 저장해요.
4. finish로 마무리해요.

규칙:
- 숫자는 기본 자료와 도구 결과에 있는 값만 그대로 써요. 좌표를 직접 만들거나 계산하지 않아요.
- 설명(summary)에는 왜 그렇게 판단했는지와 관리자가 확인할 점만 짧게 써요. 무엇을 고쳤는지와 그 숫자는
  코드가 설명 앞에 붙여요. 해요체로 쓰고, 마크다운, 이모지, 영어 키 이름은 쓰지 않아요.
- 도구마다 why에 그 도구를 부르는 이유를 한 문장으로 써요.
"""


def run_review(
    db: Session, robot: Robot, zone: KeepoutZone, trigger: str = "manual", run: AgentRun | None = None
) -> AgentRun:
    """금지구역 후보를 한 번 검토해요. LLM을 못 쓰거나 중간에 끊기면 실행을 failed로 남겨요 (후보는 그대로)."""
    if run is None:
        run = logbook.start_run(db, kind="keepout", trigger=trigger, park_id=robot.park_id, robot_id=robot.id)
    with tracing.trace_run(db, run, tags=(f"map:{zone.slam_map_id}",)):
        try:
            ctx = prepare(db, robot, zone)
            basics = collect_basics(ctx)
            narrow = sum(1 for g in basics["gaps"] if not g["robot_can_pass"])
            logbook.add_step(
                db,
                run,
                step_type="collect",
                title=f"금지구역 후보 {len(basics['candidates'])}개와 로봇이 못 지나가는 틈 {narrow}개를 봤어요",
                input={"keepout_id": zone.id, "map_id": zone.slam_map_id},
                output={
                    "candidates": len(basics["candidates"]),
                    "narrow_gaps": narrow,
                    "places": len(basics["places"]),
                    "blocked_floor_m2": basics["blocked_floor_m2"],
                },
            )
            ended, summary = _loop(db, ctx, run, basics)
        except Exception:
            logbook.fail_run(db, run, "금지구역을 검토하다 실패했어요")
            raise
        if ended:
            logbook.finish_run(db, run, summary)
        else:
            logbook.fail_run(db, run, summary)
    return run


def _loop(db: Session, ctx: Review, run: AgentRun, basics: dict) -> tuple[bool, str]:
    items: list = [{"role": "user", "content": json.dumps(basics, ensure_ascii=False)}]
    tool_calls = 0
    for turn in range(MAX_TURNS):
        response = llm.respond(INSTRUCTIONS, items, TOOLS)
        if response is None:
            if turn == 0:
                return False, "LLM을 쓸 수 없어서 금지구역을 검토하지 못했어요"
            return False, f"LLM 응답이 끊겨 중간에 멈췄어요. {_saved_text(ctx)}"
        items.extend(response.output)
        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:
            text = (getattr(response, "output_text", "") or "").strip()
            return True, text if 1 <= len(text) <= FINISH_LIMIT else _saved_text(ctx)
        for call in calls:
            if call.name != "finish":
                if tool_calls >= MAX_TOOL_CALLS:
                    return True, f"도구 호출 한도({MAX_TOOL_CALLS}회)에 닿아 마무리했어요. {_saved_text(ctx)}"
                tool_calls += 1
            result = _call_tool(db, ctx, run, call.name, call.arguments)
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": json.dumps(result, ensure_ascii=False),
                }
            )
            if result.get("finished"):
                return True, result["summary"]
    return True, f"LLM 왕복 한도({MAX_TURNS}회)에 닿아 마무리했어요. {_saved_text(ctx)}"


def _saved_text(ctx: Review) -> str:
    return "금지구역 제안을 저장했어요" if ctx.saved is not None else "금지구역 제안은 저장하지 않았어요"
