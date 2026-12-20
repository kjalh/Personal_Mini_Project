"""운영 개선 제안 에이전트예요.

- collect_basics: 코드가 실행마다 처음 한 번 넘기는 기본 자료 (넓고 얕게). 지난 제안과 관리자의 결정도 들어 있어요
- 조회 도구 (get_point_detail, get_detection_stats): LLM이 필요할 때 불러서 더 자세히 봐요 (좁고 깊게)
- 검증 도구 (estimate_patrol, check_schedule_conflicts): 제안을 내기 전에 정말 되는지 확인해요
- 쓰기 도구 (create_proposal): 서버 검사를 통과한 제안만 대기(pending) 상태로 저장해요
- LLM 연결 (TOOLS, _call_tool): 도구 설명서와, 도구 요청을 실행하고 판단 로그에 남기는 공통 래퍼
- 실행 (run_advisor): 기본 자료를 넘기고 LLM과 도구 요청·결과를 주고받다가 finish로 마쳐요

숫자는 모두 코드가 세고, LLM은 이 자료를 보고 판단만 해요.
도구는 잘못된 입력에 예외 대신 {"error": "..."}를 돌려줘요. LLM이 읽고 고쳐서 다시 불러요.
"""

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from math import ceil
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent import llm, logbook, tracing
from app.agent.stats import HOURS, KST, MATERIALS, NEAR_POINT_METERS, PATROL_RESULTS, day_range_kst, utc
from app.core.config import get_settings
from app.models import (
    AgentProposal,
    AgentRun,
    Detection,
    PatrolPoint,
    RecyclingStation,
    Robot,
    RobotError,
    RobotTask,
    RobotTaskPoint,
    Route,
    RoutePoint,
    Schedule,
)
from app.services.parks import distance_meters

MAX_DAYS = 30  # 도구가 볼 수 있는 가장 긴 기간 (설계 4.3)
GROUP_BY = ("point", "hour", "weekday", "material")
WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")
OUTSIDE = "지점 밖"  # 어느 경로 지점에서도 30m 넘게 떨어진 탐지
REPEATS = ("daily", "weekdays", "weekends")
HHMM = re.compile(r"\d{2}:\d{2}")
DAY_MINUTES = 24 * 60
MAX_PROPOSALS = 3  # 실행 한 번에 낼 수 있는 제안 수 (설계 4.3)
# 제안 종류마다 change에 들어갈 키
CHANGE_KEYS = {"check_point": {"point_id"}, "reorder_points": {"order"}, "add_schedule": {"run_at", "repeat"}}
# 앱 제안 카드 글 길이 (title, summary, reason)
TEXT_LIMITS = {"title": 60, "summary": 200, "reason": 500}
MAX_EVIDENCE = 5
FINISH_LIMIT = 200  # 실행 요약 (판단 로그 목록 제목)
BASICS_DAYS = 7  # 기본 자료 기간이에요. 순서 바꾸기 검사도 같은 기간의 탐지로 봐요


def collect_basics(db: Session, robot: Robot, days: int = BASICS_DAYS, today: date | None = None) -> dict:
    """로봇 하나의 최근 days일 기록을 숫자로 모아요.

    기간은 오늘 0시(한국 시간)부터 days일 전까지예요. 오늘은 빼서, 같은 날 몇 번 돌려도 같은 자료가 나와요.
    today는 테스트에서 날짜를 정할 때만 넘겨요.
    """
    today, start, end = _period(days, today)

    route, route_points = _active_route(db, robot)
    point_ids = [rp.point_id for rp in route_points]

    patrols = _patrols(db, robot, start, end)
    detections = _detections(db, robot, start, end)
    errors = db.scalars(
        select(RobotError).where(
            RobotError.robot_id == robot.id,
            RobotError.occurred_at >= start,
            RobotError.occurred_at < end,
        )
    ).all()

    return {
        "today": today.isoformat(),
        "period_days": days,
        "robot": _robot_info(robot),
        "route": _route_info(db, route, route_points),
        "schedules": _schedules(db, robot),
        "point_stats": _point_stats(db, point_ids, patrols, detections),
        "hourly": _hourly(detections),
        "patrol_results": _patrol_results(patrols),
        "errors": [{"code": code, "count": count} for code, count in Counter(e.code for e in errors).most_common()],
        # 지난 제안은 실행마다 꼭 봐서 처음부터 넣어요 (도구로 따로 부르면 LLM 왕복이 한 번 늘어요)
        "past_proposals": get_past_proposals(db, robot, today=today)["proposals"],
    }


def _robot_info(robot: Robot) -> dict:
    state = robot.state  # 한 번도 연결된 적 없는 로봇은 상태가 없어요
    return {
        "id": robot.id,
        "name": robot.name,
        "battery_voltage": state.battery_voltage if state is not None else None,
        "status": state.status if state is not None else "offline",
    }


def _active_route(db: Session, robot: Robot) -> tuple[Route | None, list[RoutePoint]]:
    """로봇의 지금 쓰는 경로와 그 지점들(방문 순서대로)이에요. 경로가 없으면 (None, [])."""
    route = db.scalar(select(Route).where(Route.robot_id == robot.id, Route.is_active.is_(True)))
    if route is None:
        return None, []
    route_points = db.scalars(select(RoutePoint).where(RoutePoint.route_id == route.id).order_by(RoutePoint.seq)).all()
    return route, list(route_points)


def _route_info(db: Session, route: Route | None, route_points: list[RoutePoint]) -> dict | None:
    if route is None:
        return None
    names = {p.id: p.name for p in _points(db, [rp.point_id for rp in route_points])}
    station = db.get(RecyclingStation, route.default_station_id)
    return {
        "station": {"name": station.name if station is not None else None},
        "points": [{"seq": rp.seq, "point_id": rp.point_id, "name": names.get(rp.point_id)} for rp in route_points],
    }


def _schedules(db: Session, robot: Robot) -> list[dict]:
    rows = db.scalars(select(Schedule).where(Schedule.robot_id == robot.id).order_by(Schedule.run_at)).all()
    return [{"id": s.id, "run_at": s.run_at.strftime("%H:%M"), "repeat": s.repeat, "enabled": s.enabled} for s in rows]


def _point_stats(
    db: Session, point_ids: list[int], patrols: list[RobotTask], detections: list[Detection]
) -> list[dict]:
    """경로 지점마다 탐지 수와 도착·건너뜀 수예요. 경로 순서대로 돌려줘요."""
    if not point_ids:
        return []

    points = _points(db, point_ids)
    near_counts = Counter(nearest.id for d in detections if (nearest := _nearest_point(points, d)) is not None)
    # 도착·건너뜀: 기간 안 순찰의 지점 기록을 (지점, 결과)별로 세요
    visits = Counter((r.point_id, r.result) for r in _task_points(db, patrols))

    return [
        {
            "point_id": pid,
            "detections": near_counts[pid],
            "arrived": visits[(pid, "arrived")],
            "skipped": visits[(pid, "skipped")],
        }
        for pid in point_ids
    ]


def _hourly(detections: list[Detection]) -> list[dict]:
    """2시간 칸마다 평일·주말 탐지 수예요 (한국 시간)."""
    counts: Counter[tuple[int, bool]] = Counter()
    for d in detections:
        at = _kst(d.detected_at)
        counts[(at.hour // 2 * 2, at.weekday() >= 5)] += 1
    return [{"range": _hour_range(h), "weekday": counts[(h, False)], "weekend": counts[(h, True)]} for h in HOURS]


def _patrol_results(patrols: list[RobotTask]) -> dict:
    """순찰 결과별 수와, 끝까지 돈 순찰이 걸린 시간(분)의 중앙값이에요."""
    counts = Counter(t.result if t.result is not None else "running" for t in patrols)
    minutes = [
        (utc(t.ended_at) - utc(t.started_at)).total_seconds() / 60
        for t in patrols
        if t.result == "completed" and t.ended_at is not None
    ]
    return {
        **{r: counts[r] for r in PATROL_RESULTS},
        "median_minutes": round(median(minutes)) if minutes else None,
    }


# ---------- 조회 도구 ----------


def get_point_detail(db: Session, robot: Robot, point_id: int, days: int = 7, today: date | None = None) -> dict:
    """경로 지점 하나의 날짜별 도착·건너뜀(사유)·탐지 수예요. 기록 없는 날도 0으로 넣어요."""
    if error := _days_error(days):
        return {"error": error}
    _, route_points = _active_route(db, robot)
    point_ids = [rp.point_id for rp in route_points]
    if point_id not in point_ids:
        return {"error": "이 로봇 경로에 없는 지점이에요"}

    today, start, end = _period(days, today)
    points = _points(db, point_ids)
    by_day = {
        today - timedelta(days=n): {"arrived": 0, "skipped": 0, "skip_reasons": [], "detections": 0}
        for n in range(days, 0, -1)  # 오래된 날부터
    }

    for record in _task_points(db, _patrols(db, robot, start, end)):
        row = by_day.get(_kst_date(record.occurred_at))  # 자정을 넘긴 순찰의 기록은 오늘일 수 있어요
        if record.point_id != point_id or row is None:
            continue
        row[record.result] += 1
        if record.reason:
            row["skip_reasons"].append(record.reason)

    for detection in _detections(db, robot, start, end):
        nearest = _nearest_point(points, detection)
        if nearest is not None and nearest.id == point_id:
            by_day[_kst_date(detection.detected_at)]["detections"] += 1

    return {
        "point_id": point_id,
        "name": next(p.name for p in points if p.id == point_id),
        "days": days,
        "by_day": [{"date": day.isoformat(), **row} for day, row in by_day.items()],
    }


def get_detection_stats(
    db: Session, robot: Robot, days: int = 7, group_by: str = "point", today: date | None = None
) -> dict:
    """탐지를 지점·시간대·요일·재질로 묶어서 탐지·줍기 성공·실패 수를 세요. 0인 묶음도 넣어요."""
    if group_by not in GROUP_BY:
        return {"error": "group_by는 point, hour, weekday, material 중 하나예요"}
    if error := _days_error(days):
        return {"error": error}

    today, start, end = _period(days, today)
    detections = _detections(db, robot, start, end)

    point_of: dict[str, int | None] = {}  # point일 때만 묶음 이름 → 지점 id
    if group_by == "point":
        _, route_points = _active_route(db, robot)
        points = _points(db, [rp.point_id for rp in route_points])
        point_of = {p.name: p.id for p in points} | {OUTSIDE: None}
        keys = list(point_of)

        def key_of(d: Detection) -> str:
            nearest = _nearest_point(points, d)
            return nearest.name if nearest is not None else OUTSIDE

    elif group_by == "hour":
        keys = [_hour_range(h) for h in HOURS]

        def key_of(d: Detection) -> str:
            return _hour_range(_kst(d.detected_at).hour // 2 * 2)

    elif group_by == "weekday":
        keys = list(WEEKDAYS)

        def key_of(d: Detection) -> str:
            return WEEKDAYS[_kst(d.detected_at).weekday()]

    else:
        keys = list(MATERIALS)

        def key_of(d: Detection) -> str:
            return d.material

    totals = Counter(key_of(d) for d in detections)
    results = Counter((key_of(d), d.pickup_result) for d in detections)
    groups = []
    for key in keys:
        group = {"key": key}
        if group_by == "point":
            group["point_id"] = point_of[key]
        group |= {
            "detections": totals[key],
            "collected": results[(key, "collected")],
            "failed": results[(key, "failed")],
        }
        groups.append(group)
    return {"group_by": group_by, "days": days, "groups": groups}


# ---------- 검증 도구 ----------


def estimate_patrol(db: Session, robot: Robot, point_ids: list[int]) -> dict:
    """지점 순서대로 한 바퀴 돌 때 거리·시간을 어림해요. 지금 순서와 비교할 수 있게 둘 다 돌려줘요.

    분리수거장 → 지점들 → 분리수거장 직선거리를 기본 속도로 나누고, 지점마다 머무는 시간을 더해요.
    1차 제안은 순서만 바꾸므로, 지금 경로 지점과 같은 지점들이어야 해요.
    """
    route, route_points = _active_route(db, robot)
    if route is None:
        return {"error": "이 로봇은 아직 순찰 경로가 없어요"}
    if not isinstance(point_ids, list) or not all(isinstance(p, int) and not isinstance(p, bool) for p in point_ids):
        return {"error": "point_ids는 지점 id(정수) 목록이에요"}
    if len(point_ids) != len(set(point_ids)):
        return {"error": "같은 지점이 두 번 들어 있어요"}
    current = [rp.point_id for rp in route_points]
    if set(point_ids) != set(current):
        return {
            "error": "지금 경로 지점과 같은 지점이어야 해요. 순서만 바꿀 수 있어요",
            "missing": [p for p in current if p not in point_ids],  # 빠진 지점
            "unknown": [p for p in point_ids if p not in current],  # 경로에 없는 지점
        }

    station = db.get(RecyclingStation, route.default_station_id)
    proposed = _patrol_length(station, _points(db, point_ids))
    now = _patrol_length(station, _points(db, current))
    return {
        "point_ids": point_ids,
        "points": len(point_ids),
        **proposed,
        "current": now,  # 지금 순서일 때
        # 지금보다 얼마나 늘어나는지. LLM이 계산하지 않게 코드가 넣어요 (지시문: 10% 이하만 제안)
        "extra_minutes": proposed["minutes"] - now["minutes"],
        "extra_percent": round((proposed["minutes"] - now["minutes"]) / now["minutes"] * 100) if now["minutes"] else 0,
        "basis": "기본값",  # 2차에서 기록 기반 예측이 생기면 "기록 n회" 등으로 바뀌어요
    }


def _patrol_length(station: RecyclingStation, points: list[PatrolPoint]) -> dict:
    """분리수거장에서 출발해 지점들을 차례로 들르고 돌아오는 거리(m)와 시간(분, 올림)이에요."""
    settings = get_settings()
    stops = [(station.lat, station.lng), *[(p.lat, p.lng) for p in points], (station.lat, station.lng)]
    distance = sum(distance_meters(a[0], a[1], b[0], b[1]) for a, b in zip(stops, stops[1:], strict=False))
    seconds = distance / settings.patrol_default_speed_mps + len(points) * settings.patrol_default_dwell_seconds
    return {"distance_m": round(distance), "minutes": ceil(seconds / 60)}


def check_schedule_conflicts(db: Session, robot: Robot, run_at: str, repeat: str, today: date | None = None) -> dict:
    """새 시간표(run_at, repeat)가 이 로봇의 켜진 시간표와 겹치는지 봐요.

    요일이 겹치고(daily는 모두와, weekdays·weekends끼리는 안 겹쳐요),
    시작 시각 차이가 순찰 한 번 걸리는 시간보다 짧으면 겹친다고 봐요. 자정을 넘는 차이도 계산해요.
    순찰 시간은 최근 7일 끝까지 돈 순찰의 중앙값이고, 기록이 없으면 지금 경로로 어림한 값이에요.
    """
    if not isinstance(run_at, str) or not HHMM.fullmatch(run_at):
        return {"error": 'run_at은 "14:00"처럼 HH:MM 형식이에요'}
    try:
        start = datetime.strptime(run_at, "%H:%M").time()
    except ValueError:
        return {"error": "run_at은 00:00~23:59 사이 시각이에요"}
    if repeat not in REPEATS:
        return {"error": "repeat는 daily, weekdays, weekends 중 하나예요"}

    _, period_start, period_end = _period(7, today)
    patrol_minutes = _patrol_results(_patrols(db, robot, period_start, period_end))["median_minutes"]
    basis = "최근 7일 기록"
    if patrol_minutes is None:
        _, route_points = _active_route(db, robot)
        estimate = estimate_patrol(db, robot, [rp.point_id for rp in route_points])
        if "error" in estimate:
            return estimate
        patrol_minutes, basis = estimate["minutes"], "기본값"

    schedules = db.scalars(
        select(Schedule).where(Schedule.robot_id == robot.id, Schedule.enabled.is_(True)).order_by(Schedule.run_at)
    ).all()
    new_minutes = start.hour * 60 + start.minute
    conflicts = []
    for schedule in schedules:
        if not _days_overlap(repeat, schedule.repeat):
            continue
        gap = abs(new_minutes - (schedule.run_at.hour * 60 + schedule.run_at.minute))
        gap = min(gap, DAY_MINUTES - gap)  # 23:50과 00:10은 20분 차이예요
        if gap < patrol_minutes:
            conflicts.append(
                {
                    "id": schedule.id,
                    "run_at": schedule.run_at.strftime("%H:%M"),
                    "repeat": schedule.repeat,
                    "gap_minutes": gap,
                }
            )

    return {
        "run_at": run_at,
        "repeat": repeat,
        "ok": not conflicts,
        "conflicts": conflicts,
        "patrol_minutes": patrol_minutes,
        "basis": basis,
    }


def _days_overlap(a: str, b: str) -> bool:
    """두 반복이 같은 요일에 돌 수 있는지예요. weekdays와 weekends만 서로 안 겹쳐요."""
    return "daily" in (a, b) or a == b


# ---------- 기억 도구 ----------


def get_past_proposals(db: Session, robot: Robot, days: int = 30, today: date | None = None) -> dict:
    """이 로봇에 낸 최근 days일 제안과 그 상태예요. 최신순이고, 오늘 낸 것도 넣어요.

    무시된(dismissed) 제안은 사유를 보고 같은 제안을 되풀이하지 않는 데 써요.
    대기 중(pending)인 제안과 같은 대상의 제안은 create_proposal이 막아요.
    """
    if error := _days_error(days):
        return {"error": error}
    today, start, _ = _period(days, today)
    rows = db.scalars(
        select(AgentProposal)
        .where(AgentProposal.robot_id == robot.id, AgentProposal.created_at >= start)
        .order_by(AgentProposal.created_at.desc(), AgentProposal.id.desc())
    ).all()
    return {
        "days": days,
        "proposals": [
            {
                "id": p.id,
                "kind": p.kind,
                "title": p.title,
                "status": p.status,
                "dismiss_reason": p.dismiss_reason,
                "days_ago": (today - _kst_date(p.created_at)).days,
                "change": p.change,
            }
            for p in rows
        ],
    }


# ---------- 쓰기 도구 ----------


def create_proposal(
    db: Session,
    robot: Robot,
    run: AgentRun,
    *,
    kind: str,
    title: str,
    summary: str,
    reason: str,
    evidence: list,
    change: dict,
    today: date | None = None,
) -> dict:
    """제안을 검사하고, 통과하면 대기(pending) 상태로 저장해요.

    robot·run은 코드가 넘기고, 나머지는 LLM이 채워요. LLM이 검증 도구를 건너뛰어도
    서버가 같은 검사(estimate_patrol, check_schedule_conflicts)를 다시 해요.
    무시된 제안을 다시 내는 것은 막지 않아요 (사유를 보고 LLM이 판단해요).
    """
    if kind not in CHANGE_KEYS:
        return {"error": "kind는 check_point, reorder_points, add_schedule 중 하나예요"}
    texts = {"title": title, "summary": summary, "reason": reason}
    for name, value in texts.items():
        limit = TEXT_LIMITS[name]
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            return {"error": f"{name}: 1~{limit}자 글을 넣어요"}
    if error := _evidence_error(evidence):
        return {"error": error}
    if not isinstance(change, dict) or set(change) != CHANGE_KEYS[kind]:
        keys = ", ".join(sorted(CHANGE_KEYS[kind]))
        return {"error": f"{kind}의 change에는 {keys}만 넣어요"}

    made = db.scalar(select(func.count()).select_from(AgentProposal).where(AgentProposal.run_id == run.id))
    if made >= MAX_PROPOSALS:
        return {"error": f"한 번 실행에 제안은 {MAX_PROPOSALS}개까지예요"}

    if error := _change_error(db, robot, kind, change, today):
        return error
    if _has_pending_same(db, robot, kind, change):
        return {"error": "같은 대상에 관리자가 아직 답하지 않은 제안이 있어요"}

    proposal = AgentProposal(
        park_id=run.park_id,
        robot_id=robot.id,
        run_id=run.id,
        kind=kind,
        title=title.strip(),
        summary=summary.strip(),
        reason=reason.strip(),
        evidence=evidence,
        change=change,
        status="pending",
    )
    db.add(proposal)
    db.commit()
    return {"id": proposal.id, "status": "pending"}


def _evidence_error(evidence) -> str | None:
    """근거는 1~5개, 각각 어느 도구 결과인지(tool)가 있어야 해요. 숫자 대조는 아직 안 해요."""
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_EVIDENCE:
        return f"evidence는 근거 1~{MAX_EVIDENCE}개 목록이에요"
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str) or not item["tool"].strip():
            return "evidence 항목마다 어느 도구 결과인지 tool을 적어요"
    return None


def _change_error(db: Session, robot: Robot, kind: str, change: dict, today: date | None) -> dict | None:
    """바뀔 내용이 지금 경로·시간표에서 정말 되는지 봐요. 안 되면 LLM에 돌려줄 결과예요."""
    if kind == "check_point":
        point_id = change["point_id"]
        _, route_points = _active_route(db, robot)
        if isinstance(point_id, bool) or point_id not in [rp.point_id for rp in route_points]:
            return {"error": "point_id는 이 로봇 경로에 있는 지점이에요"}
        return None

    if kind == "reorder_points":
        order = change["order"]
        estimate = estimate_patrol(db, robot, order)
        if "error" in estimate:
            return estimate
        _, route_points = _active_route(db, robot)
        if order == [rp.point_id for rp in route_points]:
            return {"error": "지금 순서와 같아요. 바꿀 순서를 넣어요"}
        return _reorder_gain_error(db, robot, order, route_points, today)

    result = check_schedule_conflicts(db, robot, change["run_at"], change["repeat"], today=today)
    if "error" in result:
        return result
    if not result["ok"]:
        return {"error": "기존 시간표와 겹쳐요", "conflicts": result["conflicts"]}
    return None


def _reorder_gain_error(
    db: Session, robot: Robot, order: list[int], route_points: list[RoutePoint], today: date | None
) -> dict | None:
    """탐지가 많은 지점일수록 더 일찍 가게 되는 순서만 받아요.

    지점마다 (탐지 수 × 방문 순서)를 더한 값이 지금보다 작아야 해요. 탐지 수로 가중한 평균 방문 순서가 앞당겨진다는 뜻이에요.
    거리가 같은 순서(반대로 돌기 등)라도 이 값이 같거나 커지면 바꿀 이유가 없어요. 탐지 1위가 여럿이어도 한 번에 따져요.
    """
    _, start, end = _period(BASICS_DAYS, today)
    point_ids = [rp.point_id for rp in route_points]
    stats = _point_stats(db, point_ids, _patrols(db, robot, start, end), _detections(db, robot, start, end))
    counts = {s["point_id"]: s["detections"] for s in stats}
    total = sum(counts.values())
    if total == 0:
        return {"error": f"최근 {BASICS_DAYS}일 탐지가 없어서 순서를 바꿀 근거가 없어요"}
    now = sum(counts[pid] * (i + 1) for i, pid in enumerate(point_ids))
    new = sum(counts[pid] * (i + 1) for i, pid in enumerate(order))
    if new < now:
        return None
    return {
        "error": "탐지가 많은 지점에 더 일찍 가는 순서가 아니에요 "
        f"(탐지 수로 가중한 평균 방문 순서: 지금 {now / total:.1f}번째, 바꾼 순서 {new / total:.1f}번째). "
        "탐지가 많은 지점을 앞으로 옮긴 순서만 제안해요"
    }


def _has_pending_same(db: Session, robot: Robot, kind: str, change: dict) -> bool:
    """같은 대상에 대기 중인 제안이 있는지예요.

    check_point는 같은 지점, reorder_points는 하나라도(경로가 하나라서), add_schedule은 같은 시각·반복이에요.
    """
    pending = db.scalars(
        select(AgentProposal).where(
            AgentProposal.robot_id == robot.id, AgentProposal.kind == kind, AgentProposal.status == "pending"
        )
    ).all()
    if kind == "reorder_points":
        return bool(pending)
    return any(p.change == change for p in pending)


# ---------- LLM 연결: 도구 설명서와 공통 래퍼 ----------

# 모든 도구에 붙는 인자예요. LLM이 적은 이유가 판단 로그 단계의 reason이 돼요 (앱 A-09에 보여요).
WHY = {"type": "string", "description": "이 도구를 부르는 이유 한 문장 (해요체). 판단 로그에 그대로 보여요"}
DAYS = {"type": "integer", "minimum": 1, "maximum": MAX_DAYS, "description": "어제부터 거슬러 볼 날 수 (기본 7)"}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    """OpenAI Responses API 함수 도구 하나예요. strict는 꺼요 (모양 검사는 도구 함수가 해요)."""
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
        "get_point_detail",
        "경로 지점 하나의 날짜별 도착·건너뜀(사유)·탐지 수를 봐요. 건너뜀이 잦은 지점의 이유를 볼 때 써요.",
        {"point_id": {"type": "integer", "description": "기본 자료 route.points의 point_id"}, "days": DAYS},
        ["point_id"],
    ),
    _tool(
        "get_detection_stats",
        "탐지를 지점(point)·2시간대(hour)·요일(weekday)·재질(material)로 묶어 탐지·주움·실패 수를 봐요.",
        {"group_by": {"type": "string", "enum": list(GROUP_BY)}, "days": DAYS},
        ["group_by"],
    ),
    _tool(
        "estimate_patrol",
        "지점 순서를 바꾸면 한 바퀴 거리·시간이 어떻게 되는지 지금 순서와 비교해요. "
        "지금 경로 지점을 빠짐없이 한 번씩 넣어야 해요. reorder_points 제안 전에 불러요.",
        {"point_ids": {"type": "array", "items": {"type": "integer"}, "description": "새 방문 순서"}},
        ["point_ids"],
    ),
    _tool(
        "check_schedule_conflicts",
        "새 순찰 시간표가 기존 시간표와 겹치는지 봐요. add_schedule 제안 전에 불러요.",
        {
            "run_at": {"type": "string", "description": "시작 시각 HH:MM (한국 시간)"},
            "repeat": {"type": "string", "enum": list(REPEATS)},
        },
        ["run_at", "repeat"],
    ),
    _tool(
        "create_proposal",
        "관리자에게 보낼 제안을 저장해요. 서버가 다시 검사하고, 안 되면 error를 돌려줘요. "
        "change 모양: check_point {point_id}, reorder_points {order: [point_id...]}, "
        "add_schedule {run_at: HH:MM, repeat}.",
        {
            "kind": {"type": "string", "enum": list(CHANGE_KEYS)},
            "title": {"type": "string", "description": f"제안 카드 제목 ({TEXT_LIMITS['title']}자 이내)"},
            "summary": {"type": "string", "description": "무엇을 바꾸자는지 한두 문장"},
            "reason": {"type": "string", "description": "왜 필요한지. 도구 결과의 숫자를 그대로 써요"},
            "evidence": {
                "type": "array",
                "description": "근거 1~5개. 항목마다 어느 도구 결과인지(tool)와 그 숫자를 적어요",
                "items": {"type": "object", "properties": {"tool": {"type": "string"}}, "required": ["tool"]},
            },
            "change": {"type": "object", "description": "적용하면 바뀔 내용 (kind마다 모양이 달라요)"},
        },
        ["kind", "title", "summary", "reason", "evidence", "change"],
    ),
    _tool(
        "finish",
        "실행을 마무리해요. 낸 제안을 한두 문장으로 요약하고, 제안이 없으면 그 이유를 써요. 마지막에 꼭 불러요.",
        {"summary": {"type": "string", "description": f"실행 요약 ({FINISH_LIMIT}자 이내)"}},
        ["summary"],
    ),
]

STEP_TYPES = {
    "get_point_detail": "query",
    "get_detection_stats": "query",
    "estimate_patrol": "validate",
    "check_schedule_conflicts": "validate",
    "create_proposal": "propose",
    "finish": "decide",
}
TOOL_LABELS = {
    "get_point_detail": "지점 기록 보기",
    "get_detection_stats": "탐지 묶어 보기",
    "estimate_patrol": "순찰 시간 어림",
    "check_schedule_conflicts": "시간표 겹침 확인",
    "create_proposal": "제안 저장",
    "finish": "마무리",
}
GROUP_LABELS = {"point": "지점", "hour": "시간대", "weekday": "요일", "material": "재질"}
REPEAT_LABELS = {"daily": "매일", "weekdays": "평일", "weekends": "주말"}


def _call_tool(db: Session, robot: Robot, run: AgentRun, name: str, arguments: str, today: date | None = None) -> dict:
    """LLM의 도구 요청 하나를 실행하고 판단 로그에 단계로 남겨요. 결과(dict)는 LLM에 그대로 돌려줘요.

    인자를 못 읽거나 모르는 도구여도 예외 없이 error를 돌려줘서 LLM이 고칠 수 있게 해요.
    """
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = None
    if not isinstance(args, dict):
        result = {"error": "도구 인자는 JSON 객체여야 해요"}
        args = {}
    elif name not in STEP_TYPES:
        result = {"error": f"없는 도구예요. 쓸 수 있는 도구: {', '.join(STEP_TYPES)}"}
    else:
        with tracing.tool_span(name, args) as span:
            result = _run_tool(db, robot, run, name, args, today)
            span.update(output=result)

    why = args.pop("why", None)
    logbook.add_step(
        db,
        run,
        step_type=STEP_TYPES.get(name, "decide"),
        title=_step_title(name, args, result),
        reason=why.strip() if isinstance(why, str) and why.strip() else None,
        tool=name,
        input=args,
        output=result,
    )
    return result


def _run_tool(db: Session, robot: Robot, run: AgentRun, name: str, args: dict, today: date | None) -> dict:
    """이름에 맞는 도구 함수를 불러요. LLM이 넘긴 인자 중 아는 것만 꺼내요."""
    if name == "get_point_detail":
        return get_point_detail(db, robot, args.get("point_id"), _days_arg(args, 7), today=today)
    if name == "get_detection_stats":
        return get_detection_stats(db, robot, _days_arg(args, 7), args.get("group_by"), today=today)
    if name == "estimate_patrol":
        return estimate_patrol(db, robot, args.get("point_ids"))
    if name == "check_schedule_conflicts":
        return check_schedule_conflicts(db, robot, args.get("run_at"), args.get("repeat"), today=today)
    if name == "create_proposal":
        fields = {key: args.get(key) for key in ("kind", "title", "summary", "reason", "evidence", "change")}
        return create_proposal(db, robot, run, **fields, today=today)
    # finish: 실행 마무리는 루프가 해요. 여기서는 요약만 검사해요.
    summary = args.get("summary")
    if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= FINISH_LIMIT:
        return {"error": f"summary: 1~{FINISH_LIMIT}자 글을 넣어요"}
    return {"finished": True, "summary": summary.strip()}


def _days_arg(args: dict, default: int):
    """days를 안 넣었거나 null이면 기본값이에요. 0·음수 같은 잘못된 값은 그대로 넘겨서 도구가 error를 돌려줘요."""
    days = args.get("days")
    return default if days is None else days


def _step_title(name: str, args: dict, result: dict) -> str:
    """앱 판단 로그에 보일 한 줄이에요. 숫자가 틀리지 않게 LLM이 아니라 코드가 결과로 만들어요."""
    if "error" in result:
        return f"{TOOL_LABELS.get(name, '도구 요청')}: {result['error']}"
    if name == "get_point_detail":
        return f"{result['name']} 지점의 최근 {result['days']}일 기록을 봤어요"
    if name == "get_detection_stats":
        return f"최근 {result['days']}일 탐지를 {GROUP_LABELS[result['group_by']]}별로 봤어요"
    if name == "estimate_patrol":
        return f"바꾼 순서는 {result['minutes']}분, 지금 순서는 {result['current']['minutes']}분 걸려요"
    if name == "check_schedule_conflicts":
        when = f"{REPEAT_LABELS[result['repeat']]} {result['run_at']} 순찰은"
        if result["ok"]:
            return f"{when} 기존 시간표와 안 겹쳐요"
        return f"{when} 기존 시간표 {len(result['conflicts'])}개와 겹쳐요"
    if name == "create_proposal":
        return f"제안을 저장했어요: {args['title'].strip()}"
    return result["summary"]  # finish


# ---------- 실행: 지시문과 반복 루프 ----------

MAX_TOOL_CALLS = 12  # 실행 한 번에 도구 호출 (finish 제외, 설계 4.3)
MAX_TURNS = 15  # LLM 왕복. 끝없이 도는 것을 막아요
ADVISOR_INSTRUCTIONS = """\
당신은 공원 쓰레기 수거 로봇의 순찰 운영을 살펴보고, 공원 관리자에게 개선 제안을 하는 운영 도우미예요.
제안은 관리자가 앱에서 보고 적용하거나 무시해요. 당신은 경로·시간표를 직접 바꾸지 않아요.

처음 입력은 이 로봇의 최근 기록을 코드가 집계한 JSON이에요. 키의 뜻:
- today: 오늘(한국 시간). period_days: 집계 기간(오늘 제외, 어제부터 거슬러)
- robot: 로봇 이름과 지금 이 순간의 상태·배터리 전압. 참고만 하고 제안 근거나 요약에 쓰지 않아요
- route: 지금 순찰 경로. station은 출발·도착 분리수거장, points는 방문 순서(seq 0부터)와 point_id
- schedules: 순찰 시간표 (run_at 한국 시간, repeat: daily 매일, weekdays 평일, weekends 주말, enabled 켜짐)
- point_stats: 경로 지점마다 탐지 수(지점 30m 안), 도착 수, 건너뜀 수
- hourly: 2시간대마다 평일·주말 탐지 수
- patrol_results: 순찰 결과별 수 (completed 끝까지 돎, stopped 관리자 중지, aborted 로봇 중단,
  missed 시작 못 함, running 진행 중)와 끝까지 돈 순찰이 걸린 시간 중앙값(median_minutes)
- errors: 로봇 오류 코드별 수 (path_blocked 길 막힘, low_battery 배터리 부족 등)
- past_proposals: 최근 30일 이 로봇에 낸 제안과 관리자의 결정 (최신순. pending 대기, applied 적용,
  dismissed 무시와 사유 dismiss_reason, days_ago 며칠 전)

할 수 있는 제안 (create_proposal의 kind):
- check_point: 경로는 그대로 두고 지점 현장 확인을 부탁해요. 같은 지점을 자주 건너뛰거나 오류가 몰릴 때.
- reorder_points: 방문 순서를 바꿔요. 탐지가 많은 지점이 경로 뒤쪽이라 늦게 도착할 때.
  탐지가 많은 지점에 더 일찍 가는 순서를 estimate_patrol로 여러 개 비교해요.
  지금 경로를 반대 방향으로 도는 순서도 꼭 비교해요 (거리가 같을 때가 많아요).
  그중 extra_percent가 10 이하인 순서가 있으면 가장 짧은 것을 제안해요. 모두 10을 넘으면 제안하지 않아요.
  바꾼 순서에서 탐지가 많은 지점들에 지금보다 일찍 가야 해요 (탐지 수로 가중한 평균 방문 순서가 앞당겨져야 해요).
  모든 지점을 탐지 순으로 줄 세울 필요는 없어요. 반대로 돌기도 탐지 많은 지점이 앞당겨지면 돼요.
  거리가 같아도 탐지 많은 지점이 늦어지면 바꿀 이유가 없어요. 아니면 create_proposal이 error를 돌려줘요.
  지금 순서의 거리·시간은 결과의 current에 늘 있으니 지금 순서는 따로 확인하지 않아요.
- add_schedule: 순찰 시간표를 더해요. 기존 순찰이 없는 시간대에 탐지가 몰릴 때.
  먼저 check_schedule_conflicts로 겹치지 않는지 확인해요.

일하는 순서:
1. 기본 자료를 보고 눈에 띄는 점을 찾아요.
2. 이유가 더 필요하면 조회 도구(get_point_detail, get_detection_stats)를 불러요. 필요한 것만 불러요.
3. past_proposals로 지난 제안을 봐요. 대기 중(pending)인 것과 같은 제안은 내지 않아요.
   무시된(dismissed) 제안은 무시 사유가 해결됐다는 근거가 기록에 있을 때만 다시 내요.
4. 제안 전에 검증 도구로 확인하고, 안 되면 고쳐서 다시 확인해요. 이미 확인한 인자로는 다시 부르지 않아요.
5. create_proposal로 저장해요. 실행 한 번에 많아야 3개, 중요한 것부터예요. error가 오면 읽고 고쳐요.
6. 마지막에 finish를 불러요. 낸 제안을 요약하고, 제안이 없으면 왜 없는지 써요.

규칙:
- 숫자는 도구 결과와 기본 자료에 있는 값만 그대로 써요. 새로 계산하거나 추측하지 않아요.
- 기록이 적어(예: 순찰 몇 번) 판단하기 어려우면 제안하지 말고 finish에 그렇게 써요.
- 글은 해요체로, 관리자가 바로 이해할 수 있게 짧게 써요. 마크다운, 이모지, 영어 키 이름은 쓰지 않아요.
- 도구마다 why에 그 도구를 부르는 이유를 한 문장으로 써요.
- evidence 항목에는 tool(어느 도구 결과인지)과 근거 숫자를 넣어요. tool은 도구 이름 그대로 쓰고,
  기본 자료에서 가져온 근거는 tool을 "basics"로, 어느 키인지는 key에 적어요.
  예: {"tool": "get_point_detail", "point_id": 15, "skipped": 3, "reason": "길이 막혀요"}
  예: {"tool": "basics", "key": "hourly", "range": "14–16", "weekend": 22}
"""


def run_advisor(
    db: Session, robot: Robot, trigger: str = "manual", today: date | None = None, run: AgentRun | None = None
) -> AgentRun:
    """운영 개선 제안을 한 번 실행해요. 실행·단계·제안이 판단 로그에 남아요.

    run을 주면 이미 시작해 둔 실행을 이어서 써요 ("제안 받기" API가 실행 id를 먼저 돌려줄 때).
    LLM을 쓸 수 없거나 중간에 끊기면 실행을 failed로 남겨요 (그때까지 저장된 제안은 그대로 둬요).
    예상 못 한 오류도 failed로 남긴 뒤 다시 던져요.
    """
    if run is None:
        run = logbook.start_run(db, kind="advisor", trigger=trigger, park_id=robot.park_id, robot_id=robot.id)
    with tracing.trace_run(db, run):
        try:
            basics = collect_basics(db, robot, today=today)
            logbook.add_step(
                db,
                run,
                step_type="collect",
                title=f"최근 {basics['period_days']}일 기록을 모았어요",
                input={"days": basics["period_days"]},
                output=_basics_summary(basics),
            )
            ended, summary = _agent_loop(db, robot, run, basics, today)
        except Exception:
            logbook.fail_run(db, run, "운영 개선 제안을 만들다 실패했어요")
            raise

        if ended:
            logbook.finish_run(db, run, summary)
        else:
            logbook.fail_run(db, run, summary)
    return run


def _agent_loop(db: Session, robot: Robot, run: AgentRun, basics: dict, today: date | None) -> tuple[bool, str]:
    """LLM과 도구 요청·결과를 주고받아요. (제대로 끝났는지, 실행 요약)을 돌려줘요."""
    items: list = [{"role": "user", "content": json.dumps(basics, ensure_ascii=False)}]
    tool_calls = 0
    answered: dict[tuple[str, str], dict] = {}  # 조회·검증 도구의 (이름, 인자) → 결과

    for turn in range(MAX_TURNS):
        response = llm.respond(ADVISOR_INSTRUCTIONS, items, TOOLS)
        if response is None:
            if turn == 0:
                return False, "LLM을 쓸 수 없어서 제안을 만들지 못했어요"
            return False, f"LLM 응답이 끊겨 중간에 멈췄어요. {_proposal_count_text(db, run)}"

        items.extend(response.output)  # LLM의 도구 요청을 대화에 붙여요 (다음 요청에 같이 보내요)
        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:  # finish 없이 말로 끝냈어요
            return True, _closing_summary(db, run, getattr(response, "output_text", ""))

        for call in calls:
            key = _repeat_key(call.name, call.arguments)
            if key in answered:  # 같은 도구를 같은 인자로 또 불렀어요: 다시 실행하지 않고 한도에도 안 세요
                result = {**answered[key], "note": "같은 인자로 이미 부른 도구라 앞 결과를 그대로 돌려줘요"}
            else:
                if call.name != "finish" and tool_calls >= MAX_TOOL_CALLS:
                    return (
                        True,
                        f"도구 호출 한도({MAX_TOOL_CALLS}회)에 닿아 마무리했어요. {_proposal_count_text(db, run)}",
                    )
                if call.name != "finish":
                    tool_calls += 1
                result = _call_tool(db, robot, run, call.name, call.arguments, today)
                if key is not None:  # 조회·검증 결과만 기억해요 (제안 저장은 매번 서버가 다시 검사해요)
                    answered[key] = result
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": json.dumps(result, ensure_ascii=False),
                }
            )
            if result.get("finished"):
                return True, result["summary"]

    return True, f"LLM 왕복 한도({MAX_TURNS}회)에 닿아 마무리했어요. {_proposal_count_text(db, run)}"


def _repeat_key(name: str, arguments: str) -> tuple[str, str] | None:
    """같은 요청인지 비교할 열쇠예요. 조회·검증 도구만 쓰고, why는 빼요 (이유가 달라도 결과는 같아요).

    인자를 못 읽으면 None이라 비교하지 않아요 (_call_tool이 error를 돌려줘요).
    """
    if STEP_TYPES.get(name) not in ("query", "validate"):
        return None
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(args, dict):
        return None
    args.pop("why", None)
    return name, json.dumps(args, sort_keys=True, ensure_ascii=False)


def _basics_summary(basics: dict) -> dict:
    """판단 로그에 남길 기본 자료 요약이에요. 전체는 길어서 숫자 몇 개만 남겨요."""
    results = basics["patrol_results"]
    return {
        "patrols": sum(results[r] for r in PATROL_RESULTS),
        "detections": sum(h["weekday"] + h["weekend"] for h in basics["hourly"]),
        "skipped": sum(p["skipped"] for p in basics["point_stats"]),
        "errors": sum(e["count"] for e in basics["errors"]),
        "points": len(basics["point_stats"]),
        "schedules": len(basics["schedules"]),
        "past_proposals": len(basics["past_proposals"]),
    }


def _proposal_count_text(db: Session, run: AgentRun) -> str:
    made = db.scalar(select(func.count()).select_from(AgentProposal).where(AgentProposal.run_id == run.id))
    return f"제안 {made}개를 만들었어요" if made else "제안은 없어요"


def _closing_summary(db: Session, run: AgentRun, text: str) -> str:
    """finish 없이 끝났을 때의 요약이에요. LLM이 남긴 말이 짧으면 그대로, 아니면 제안 수로 써요."""
    text = (text or "").strip()
    if 1 <= len(text) <= FINISH_LIMIT:
        return text
    return _proposal_count_text(db, run)


# ---------- 공통 ----------


def _period(days: int, today: date | None) -> tuple[date, datetime, datetime]:
    """(오늘, 시작, 끝)이에요. 오늘 0시(한국 시간)부터 days일 전까지라 오늘은 빠져요."""
    today = today or datetime.now(KST).date()
    start, _ = day_range_kst(today - timedelta(days=days))
    end, _ = day_range_kst(today)  # 오늘 0시
    return today, start, end


def _days_error(days) -> str | None:
    """LLM이 넘긴 days가 1~30 정수가 아니면 고칠 문장을 돌려줘요."""
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        return f"days는 1~{MAX_DAYS} 사이 정수예요"
    return None


def _patrols(db: Session, robot: Robot, start: datetime, end: datetime) -> list[RobotTask]:
    """기간 안에 시작한 이 로봇의 순찰이에요."""
    return list(
        db.scalars(
            select(RobotTask).where(
                RobotTask.robot_id == robot.id,
                RobotTask.task_type == "patrol",
                RobotTask.started_at >= start,
                RobotTask.started_at < end,
            )
        ).all()
    )


def _detections(db: Session, robot: Robot, start: datetime, end: datetime) -> list[Detection]:
    """기간 안 이 로봇의 탐지예요."""
    return list(
        db.scalars(
            select(Detection).where(
                Detection.robot_id == robot.id,
                Detection.detected_at >= start,
                Detection.detected_at < end,
            )
        ).all()
    )


def _task_points(db: Session, patrols: list[RobotTask]) -> list[RobotTaskPoint]:
    """순찰들의 지점 기록(도착·건너뜀)이에요. 시각 순서예요."""
    patrol_ids = [t.id for t in patrols]
    if not patrol_ids:
        return []
    return list(
        db.scalars(
            select(RobotTaskPoint)
            .where(RobotTaskPoint.task_id.in_(patrol_ids))
            .order_by(RobotTaskPoint.occurred_at, RobotTaskPoint.id)
        ).all()
    )


def _points(db: Session, point_ids: list[int]) -> list[PatrolPoint]:
    """지점들을 point_ids 순서(경로 순서)대로 돌려줘요."""
    if not point_ids:
        return []
    by_id = {p.id: p for p in db.scalars(select(PatrolPoint).where(PatrolPoint.id.in_(point_ids)))}
    return [by_id[pid] for pid in point_ids if pid in by_id]


def _nearest_point(points: list[PatrolPoint], detection: Detection) -> PatrolPoint | None:
    """탐지에서 가장 가까운 지점이에요. 30m보다 멀거나 지점이 없으면 None."""
    if not points:
        return None
    nearest = min(points, key=lambda p: distance_meters(detection.lat, detection.lng, p.lat, p.lng))
    if distance_meters(detection.lat, detection.lng, nearest.lat, nearest.lng) > NEAR_POINT_METERS:
        return None
    return nearest


def _kst(value: datetime) -> datetime:
    return utc(value).astimezone(KST)


def _kst_date(value: datetime) -> date:
    return _kst(value).date()


def _hour_range(hour: int) -> str:
    return f"{hour:02d}–{hour + 2:02d}"
