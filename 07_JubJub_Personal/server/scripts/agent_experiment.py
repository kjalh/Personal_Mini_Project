"""운영 개선 제안 에이전트의 방식 3가지를 같은 가짜 기록으로 비교하는 실험이에요 (설계 14장).

- all_at_once (①): 코드가 다 모아 한 번에 보내요. 도구는 제안 저장(create_proposal)과 마무리(finish)만 써요.
- mixed (②): 지금 방식이에요. 기본 자료를 먼저 주고, 더 필요한 것은 도구로 봐요.
- tools_only (③): 처음엔 오늘 날짜와 로봇만 줘요. 기본 자료도 get_basics 도구로 하나씩 봐요.

①·③은 이 파일 안에서만 지시문·도구를 바꿔 끼워요 (서버 코드는 그대로예요).
공용 DB는 쓰지 않아요 (테스트처럼 메모리 SQLite). LLM·Langfuse 키는 server/.env에서 읽어요.

실행 (server 폴더에서):
    python -m pytest scripts/agent_experiment.py -p no:cacheprovider -q
    환경 변수: EXPERIMENT_APPROACHES=mixed,tools_only  EXPERIMENT_SCENARIOS=skipped,busy_last
              EXPERIMENT_REPEAT=3  EXPERIMENT_OUT=결과 폴더  EXPERIMENT_ID=이름
결과는 실행마다 한 줄씩 results.jsonl에 쌓여요. 표는 python scripts/agent_experiment.py 결과폴더 로 만들어요.
"""

import json
import os
import sys
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from math import cos, radians, sin
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("EXPERIMENT_OUT", SERVER.parent / "members" / "han-hyewon" / "agent-experiment"))

if __name__ != "__main__":
    # app을 import 하기 전에: DB 주소는 가짜로 둬요. 실제로는 메모리 SQLite만 써요
    os.environ["DATABASE_URL"] = "postgresql://experiment:experiment@localhost:5432/experiment"
    os.environ.setdefault("LLM_TIMEOUT_SECONDS", "60")
    sys.path.insert(0, str(SERVER))

    import pytest
    from sqlalchemy import select

    from app.agent import advisor, llm, tracing
    from app.core.config import get_settings
    from app.models import AgentProposal, AgentRun, AgentStep, PatrolPoint, Robot, Route
    from tests import patrol_fixtures
    from tests.daily_report_test import add_detection, add_error, add_point_record, add_task, kst, near
    from tests.patrol_fixtures import choose

    setup_client = patrol_fixtures.setup_client

TODAY = date(2026, 12, 1)  # 화요일. 기간은 11/24(화)~11/30(월)
DAYS = [TODAY - timedelta(days=n) for n in range(7, 0, -1)]
WEEKDAYS = [d for d in DAYS if d.weekday() < 5]
WEEKEND = [d for d in DAYS if d.weekday() >= 5]
EXPERIMENT_ID = os.environ.get("EXPERIMENT_ID", datetime.now().strftime("%Y%m%d-%H%M"))
REPEAT = int(os.environ.get("EXPERIMENT_REPEAT", "3"))


# ---------- 가짜 기록: 설계 14장 1차 상황 4가지 ----------


def make_route(client, db, points: dict[str, tuple[float, float]], schedule: list[dict]) -> dict:
    """로봇 1대·경로·시간표를 저장하고 기록 준비 함수들이 쓰는 ctx를 돌려줘요."""
    park_id = int(choose(client)["id"])
    db.add(Robot(id=1, name="JUBI-01", serial_no="robot-1", park_id=park_id, assigned_at=datetime.now(UTC)))
    db.commit()
    body = {
        "station": {"latitude": 37.5, "longitude": 127.0},
        "points": [
            {"id": f"local-{i}", "name": name, "position": {"latitude": lat, "longitude": lng}}
            for i, (name, (lat, lng)) in enumerate(points.items())
        ],
        "schedule": schedule,
    }
    response = client.put("/route?robotId=1", json=body)
    assert response.status_code == 200, response.text
    route_id = db.scalar(select(Route.id).where(Route.robot_id == 1, Route.is_active.is_(True)))
    ids = {p.name: p.id for p in db.scalars(select(PatrolPoint).where(PatrolPoint.park_id == park_id))}
    return {"park_id": park_id, "robot_id": 1, "route_id": route_id, "points": ids, "pos": points}


def patrol(db, ctx, day: date, hour: int, *, skip: dict[str, str] | None = None, minutes=30):
    """그날 hour시 순찰 한 번. 경로 순서대로 도착하고, skip에 있는 지점은 사유와 함께 건너뛰어요."""
    task = add_task(db, ctx, kst(hour, day=day))
    task.ended_at = task.started_at + timedelta(minutes=minutes)
    db.commit()
    for seq, name in enumerate(ctx["pos"]):
        reason = (skip or {}).get(name)
        add_point_record(db, task, ctx["points"][name], kst(hour, 3 + seq * 5, day=day), seq=seq, reason=reason)
    return task


def detect(db, ctx, task, day: date, hour: int, minute: int, name: str, n: int = 1, material="plastic"):
    """hour시 minute분부터 1분 간격으로 n개 탐지해요 (60분을 넘으면 다음 시간으로 넘어가요)."""
    for i in range(n):
        at = kst(hour, day=day) + timedelta(minutes=minute + i)
        add_detection(db, ctx, task, at, near(ctx["pos"][name], 3), material=material)


WEEKDAY_10 = [{"id": "s1", "time": "10:00", "label": "오전 순찰", "on": True, "repeat": "weekdays"}]
TWO_POINTS = {"정문": (37.501, 127.001), "벤치": (37.502, 127.002)}


def scenario_skipped(client, db) -> dict:
    """벤치를 최근 3번 연속 '길이 막혀서' 건너뜀 → 벤치 check_point 기대."""
    ctx = make_route(client, db, TWO_POINTS, WEEKDAY_10)
    for i, day in enumerate(WEEKDAYS):
        blocked = i >= len(WEEKDAYS) - 3
        task = patrol(db, ctx, day, 10, skip={"벤치": "길이 막혀서 지나갈 수 없어요"} if blocked else None)
        detect(db, ctx, task, day, 10, 4, "정문", 2)
        if blocked:
            add_error(db, ctx, task, kst(10, 9, day=day), code="path_blocked", detail="벤치 앞 통로 막힘")
        else:
            detect(db, ctx, task, day, 10, 9, "벤치", 1, material="can")
    return ctx


def scenario_weekend(client, db) -> dict:
    """평일 오전엔 적고, 주말 14시 순찰에서 13~15시에 몰림 → 주말 13~15시 add_schedule 기대."""
    ctx = make_route(client, db, TWO_POINTS, WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10)
        detect(db, ctx, task, day, 10, 4, "정문", 1)
    for day in WEEKEND:
        task = patrol(db, ctx, day, 14)
        detect(db, ctx, task, day, 14, 4, "정문", 6)
        detect(db, ctx, task, day, 14, 12, "벤치", 5, material="can")
    return ctx


def scenario_busy_last(client, db) -> dict:
    """탐지 1위(공연장)가 경로 맨 끝 → 공연장을 더 일찍 가는 reorder_points 기대."""
    points = {"정문": (37.501, 127.0), "놀이터": (37.501, 127.002), "공연장": (37.5, 127.002)}
    ctx = make_route(client, db, points, WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10)
        detect(db, ctx, task, day, 10, 4, "정문", 1)
        detect(db, ctx, task, day, 10, 9, "놀이터", 1, material="can")
        detect(db, ctx, task, day, 10, 14, "공연장", 7)
    return ctx


def scenario_all_good(client, db) -> dict:
    """모두 정상: 다 도착, 탐지 고르게 조금, 오류 없음 → 제안 없음 기대."""
    ctx = make_route(client, db, TWO_POINTS, WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10)
        detect(db, ctx, task, day, 10, 4, "정문", 1)
        detect(db, ctx, task, day, 10, 9, "벤치", 1, material="can")
    return ctx


def expect_skipped(ctx, p) -> bool:
    return p.kind == "check_point" and p.change.get("point_id") == ctx["points"]["벤치"]


def expect_weekend(ctx, p) -> bool:
    return (
        p.kind == "add_schedule" and p.change.get("repeat") == "weekends" and "13:00" <= p.change["run_at"] <= "15:00"
    )


def expect_busy_last(ctx, p) -> bool:
    return p.kind == "reorder_points" and p.change["order"].index(ctx["points"]["공연장"]) < 2


# ---------- 큰 공원: 지점 12개를 둥글게 돌아요. 모든 지점에 날마다 탐지가 조금씩 있어요 ----------

BIG_NAMES = (
    "정문",
    "분수대",
    "놀이터",
    "산책로 입구",
    "잔디광장",
    "벤치",
    "매점",
    "연못",
    "체육시설",
    "공연장",
    "화장실 앞",
    "후문",
)
BIG_CENTER, BIG_RADIUS_M = (37.5035, 127.0045), 200


def _big_points() -> dict[str, tuple[float, float]]:
    """분리수거장(37.5, 127.0) 쪽에서 시작해 원을 따라 도는 지점 12개예요. 이웃 지점끼리 약 100m예요."""
    points = {}
    for i, name in enumerate(BIG_NAMES):
        angle = radians(225 - i * 30)  # 남서쪽(분리수거장 쪽)에서 시작해 시계 방향
        lat = BIG_CENTER[0] + BIG_RADIUS_M / 111_000 * sin(angle)
        lng = BIG_CENTER[1] + BIG_RADIUS_M / (111_000 * cos(radians(BIG_CENTER[0]))) * cos(angle)
        points[name] = (lat, lng)
    return points


BIG_NOISE = (1, 0, 2, 1, 0, 1, 2, 0, 1, 1, 0, 1)  # 지점마다 평소 하루 탐지 수


def _big_day(db, ctx, task, day: date, hour: int, extra: dict[str, int] | None = None, skip=()) -> None:
    """그날 순찰에서 지점마다 평소만큼(+extra) 탐지해요. 건너뛴 지점은 탐지하지 않아요."""
    for seq, name in enumerate(BIG_NAMES):
        n = BIG_NOISE[seq] + (extra or {}).get(name, 0)
        if n and name not in skip:
            detect(db, ctx, task, day, hour, 4 + seq * 5, name, n, material="can" if seq % 2 else "plastic")


def scenario_big_skipped(client, db) -> dict:
    """체육시설을 최근 3번 연속 '길이 막혀서' 건너뜀 → 체육시설 check_point 기대."""
    ctx = make_route(client, db, _big_points(), WEEKDAY_10)
    for i, day in enumerate(WEEKDAYS):
        blocked = i >= len(WEEKDAYS) - 3
        skip = {"체육시설": "길이 막혀서 지나갈 수 없어요"} if blocked else {}
        task = patrol(db, ctx, day, 10, skip=skip, minutes=70)
        _big_day(db, ctx, task, day, 10, skip=skip)
        if blocked:
            add_error(db, ctx, task, kst(10, 44, day=day), code="path_blocked", detail="체육시설 앞 통로 막힘")
    return ctx


def scenario_big_weekend(client, db) -> dict:
    """평일 10시는 평소만큼, 주말 14시 순찰에서는 지점마다 3~5개 더 → 주말 13~15시 add_schedule 기대."""
    ctx = make_route(client, db, _big_points(), WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10, minutes=70)
        _big_day(db, ctx, task, day, 10)
    for day in WEEKEND:
        task = patrol(db, ctx, day, 14, minutes=70)
        _big_day(db, ctx, task, day, 14, extra={name: 3 + i % 3 for i, name in enumerate(BIG_NAMES)})
    return ctx


def scenario_big_busy_late(client, db) -> dict:
    """탐지 1위(공연장)가 12개 중 10번째, 2위(화장실 앞)가 11번째 → 공연장을 더 일찍 가는 reorder_points 기대."""
    ctx = make_route(client, db, _big_points(), WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10, minutes=70)
        _big_day(db, ctx, task, day, 10, extra={"공연장": 7, "화장실 앞": 3})
    return ctx


def scenario_big_all_good(client, db) -> dict:
    """모두 정상: 다 도착, 지점마다 평소만큼 탐지, 오류 없음 → 제안 없음 기대."""
    ctx = make_route(client, db, _big_points(), WEEKDAY_10)
    for day in WEEKDAYS:
        task = patrol(db, ctx, day, 10, minutes=70)
        _big_day(db, ctx, task, day, 10)
    return ctx


def expect_big_skipped(ctx, p) -> bool:
    return p.kind == "check_point" and p.change.get("point_id") == ctx["points"]["체육시설"]


def expect_big_busy_late(ctx, p) -> bool:
    return p.kind == "reorder_points" and p.change["order"].index(ctx["points"]["공연장"]) < BIG_NAMES.index("공연장")


SCENARIOS = {
    "skipped": (scenario_skipped, expect_skipped, "지점 연속 건너뜀 → 벤치 확인"),
    "weekend": (scenario_weekend, expect_weekend, "주말 오후 탐지 집중 → 주말 13~15시 추가"),
    "busy_last": (scenario_busy_last, expect_busy_last, "탐지 1위가 경로 끝 → 공연장 먼저"),
    "all_good": (scenario_all_good, None, "문제 없음 → 제안 없음"),
    "big_skipped": (scenario_big_skipped, expect_big_skipped, "큰 공원: 체육시설 연속 건너뜀"),
    "big_weekend": (scenario_big_weekend, expect_weekend, "큰 공원: 주말 오후 집중"),
    "big_busy_late": (scenario_big_busy_late, expect_big_busy_late, "큰 공원: 탐지 1위가 10번째"),
    "big_all_good": (scenario_big_all_good, None, "큰 공원: 문제 없음"),
}


# ---------- 방식 ①·③: 지시문·도구를 바꿔 끼워요 ----------


def _replace(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"지시문에서 바꿀 곳을 못 찾았어요: {old[:30]}"
    return text.replace(old, new)


ERRORS_LINE = "- errors: 로봇 오류 코드별 수 (path_blocked 길 막힘, low_battery 배터리 부족 등)\n"
REORDER_LINES = (
    "  탐지가 많은 지점에 더 일찍 가는 순서를 estimate_patrol로 여러 개 비교해요.\n"
    "  지금 경로를 반대 방향으로 도는 순서도 꼭 비교해요 (거리가 같을 때가 많아요).\n"
    "  그중 extra_percent가 10 이하인 순서가 있으면 가장 짧은 것을 제안해요. 모두 10을 넘으면 제안하지 않아요.\n"
    "  바꾼 순서에서 탐지가 많은 지점들에 지금보다 일찍 가야 해요 (탐지 수로 가중한 평균 방문 순서가 앞당겨져야 해요).\n"
    "  모든 지점을 탐지 순으로 줄 세울 필요는 없어요. 반대로 돌기도 탐지 많은 지점이 앞당겨지면 돼요.\n"
    "  거리가 같아도 탐지 많은 지점이 늦어지면 바꿀 이유가 없어요. 아니면 create_proposal이 error를 돌려줘요.\n"
    "  지금 순서의 거리·시간은 결과의 current에 늘 있으니 지금 순서는 따로 확인하지 않아요.\n"
)
SCHEDULE_LINE = "  먼저 check_schedule_conflicts로 겹치지 않는지 확인해요.\n"


def _all_at_once_instructions() -> str:
    text = advisor.ADVISOR_INSTRUCTIONS
    text = _replace(
        text,
        ERRORS_LINE,
        ERRORS_LINE + "- point_details: 경로 지점마다 날짜별 도착·건너뜀(사유)·탐지 수\n"
        "- detection_stats: 탐지를 지점(point)·2시간대(hour)·요일(weekday)·재질(material)로 묶은 탐지·주움·실패 수\n"
        "- reverse_estimate: 지금 경로를 반대로 돌 때의 거리·시간. current는 지금 순서예요\n",
    )
    text = _replace(
        text,
        REORDER_LINES,
        "  reverse_estimate에 지금 경로를 반대로 도는 순서의 extra_percent가 있어요.\n"
        "  extra_percent가 10을 넘는 순서는 제안하지 않아요.\n"
        "  바꾼 순서에서 탐지가 많은 지점들에 지금보다 일찍 가야 해요 (탐지 수로 가중한 평균 방문 순서가 앞당겨져야 해요).\n",
    )
    text = _replace(text, SCHEDULE_LINE, "  schedules를 보고 기존 순찰과 겹치지 않는 시각을 골라요.\n")
    start, end = text.index("일하는 순서:\n"), text.index("규칙:\n")
    steps = (
        "일하는 순서:\n"
        "1. 입력 자료를 보고 눈에 띄는 점을 찾아요. 조회·검증 도구는 없어요. 입력에 있는 자료만 써요.\n"
        "2. past_proposals에서 대기 중(pending)인 것과 같은 제안은 내지 않아요.\n"
        "   무시된(dismissed) 제안은 무시 사유가 해결됐다는 근거가 기록에 있을 때만 다시 내요.\n"
        "3. create_proposal로 저장해요. 실행 한 번에 많아야 3개, 중요한 것부터예요. error가 오면 읽고 고쳐요.\n"
        "4. 마지막에 finish를 불러요. 낸 제안을 요약하고, 제안이 없으면 왜 없는지 써요.\n\n"
    )
    return text[:start] + steps + text[end:]


def use_all_at_once(monkeypatch) -> None:
    """① 코드가 조회 도구 결과까지 다 모아 처음에 보내요. LLM은 제안 저장·마무리만 해요."""
    original = advisor.collect_basics

    def basics_plus(db, robot, days=7, today=None):
        basics = original(db, robot, days, today)
        ids = [p["point_id"] for p in basics["route"]["points"]] if basics["route"] else []
        basics["point_details"] = [advisor.get_point_detail(db, robot, pid, days, today=today) for pid in ids]
        basics["detection_stats"] = {
            group: advisor.get_detection_stats(db, robot, days, group, today=today) for group in advisor.GROUP_BY
        }
        basics["reverse_estimate"] = advisor.estimate_patrol(db, robot, list(reversed(ids))) if ids else None
        return basics

    monkeypatch.setattr(advisor, "collect_basics", basics_plus)
    monkeypatch.setattr(advisor, "ADVISOR_INSTRUCTIONS", _all_at_once_instructions())
    monkeypatch.setattr(advisor, "TOOLS", [t for t in advisor.TOOLS if t["name"] in ("create_proposal", "finish")])


BASIC_PARTS = ("route", "schedules", "point_stats", "hourly", "patrol_results", "errors", "past_proposals")
TOOLS_ONLY_EXTRA_CALLS = len(BASIC_PARTS)  # get_basics를 다 불러도 다른 도구 한도(12회)는 그대로 남게 해요


def _tools_only_instructions() -> str:
    text = advisor.ADVISOR_INSTRUCTIONS
    text = _replace(
        text,
        "처음 입력은 이 로봇의 최근 기록을 코드가 집계한 JSON이에요. 키의 뜻:\n",
        "처음 입력에는 today, period_days, robot만 있어요. 나머지 기본 자료는 get_basics(part)로 하나씩 봐요. "
        "키(part)의 뜻:\n",
    )
    text = _replace(
        text,
        "1. 기본 자료를 보고 눈에 띄는 점을 찾아요.\n",
        "1. get_basics로 필요한 기본 자료를 보고 눈에 띄는 점을 찾아요. 필요한 것만 불러요.\n",
    )
    return _replace(
        text, '기본 자료에서 가져온 근거는 tool을 "basics"로', '기본 자료에서 가져온 근거는 tool을 "get_basics"로'
    )


def use_tools_only(monkeypatch) -> None:
    """③ 처음엔 날짜·로봇만 주고, 기본 자료도 get_basics 도구로 보게 해요."""
    original = advisor.collect_basics
    run_tool, step_title = advisor._run_tool, advisor._step_title

    def minimal(db, robot, days=7, today=None):
        basics = original(db, robot, days, today)
        return {key: basics[key] for key in ("today", "period_days", "robot")}

    def run_tool_plus(db, robot, run, name, args, today):
        if name != "get_basics":
            return run_tool(db, robot, run, name, args, today)
        part = args.get("part")
        if part not in BASIC_PARTS:
            return {"error": f"part는 {', '.join(BASIC_PARTS)} 중 하나예요"}
        return {"part": part, part: original(db, robot, today=today)[part]}

    def step_title_plus(name, args, result):
        if name == "get_basics" and "error" not in result:
            return f"기본 자료 {result['part']}를 봤어요"
        return step_title(name, args, result)

    basics_tool = advisor._tool(
        "get_basics",
        "이 로봇의 최근 7일 기본 자료 중 한 부분을 봐요. route 경로, schedules 시간표, "
        "point_stats 지점별 탐지·도착·건너뜀, hourly 2시간대별 탐지, patrol_results 순찰 결과, errors 오류, past_proposals 지난 제안.",
        {"part": {"type": "string", "enum": list(BASIC_PARTS)}},
        ["part"],
    )
    monkeypatch.setattr(advisor, "collect_basics", minimal)
    monkeypatch.setattr(advisor, "_basics_summary", lambda basics: {})
    monkeypatch.setattr(advisor, "_run_tool", run_tool_plus)
    monkeypatch.setattr(advisor, "_step_title", step_title_plus)
    monkeypatch.setattr(advisor, "STEP_TYPES", {"get_basics": "query", **advisor.STEP_TYPES})
    monkeypatch.setattr(advisor, "TOOLS", [basics_tool, *advisor.TOOLS])
    monkeypatch.setattr(advisor, "ADVISOR_INSTRUCTIONS", _tools_only_instructions())
    monkeypatch.setattr(advisor, "MAX_TOOL_CALLS", advisor.MAX_TOOL_CALLS + TOOLS_ONLY_EXTRA_CALLS)


APPROACHES = {"all_at_once": use_all_at_once, "mixed": None, "tools_only": use_tools_only}


# ---------- 실행과 기록 ----------


def _selected(name: str, options) -> list[str]:
    chosen = os.environ.get(name)
    return [c for c in chosen.split(",") if c] if chosen else list(options)


CASES = (
    [
        (approach, scenario, rep)
        for approach in _selected("EXPERIMENT_APPROACHES", APPROACHES)
        for scenario in _selected("EXPERIMENT_SCENARIOS", SCENARIOS)
        for rep in range(1, REPEAT + 1)
    ]
    if __name__ != "__main__"
    else []
)


if __name__ != "__main__":

    @pytest.fixture(autouse=True)
    def real_llm():
        get_settings.cache_clear()
        settings = get_settings()
        assert settings.llm_api_key.get_secret_value() and settings.llm_model, "server/.env에 LLM 키·모델이 필요해요"
        yield
        get_settings.cache_clear()

    @pytest.mark.parametrize("approach,scenario,rep", CASES, ids=[f"{a}-{s}-{r}" for a, s, r in CASES])
    def test_experiment(setup_client, monkeypatch, approach, scenario, rep):
        client, db = setup_client
        build, expect, _ = SCENARIOS[scenario]
        ctx = build(client, db)
        if APPROACHES[approach]:
            APPROACHES[approach](monkeypatch)

        usage = {"turns": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
        respond = llm.respond

        def counted(instructions, input_items, tools):
            response = respond(instructions, input_items, tools)
            if response is not None and response.usage is not None:
                usage["turns"] += 1
                usage["input_tokens"] += response.usage.input_tokens
                usage["output_tokens"] += response.usage.output_tokens
                details = response.usage.input_tokens_details
                usage["cached_tokens"] += (details.cached_tokens or 0) if details else 0
            return response

        monkeypatch.setattr(llm, "respond", counted)
        trace_run = tracing.trace_run
        tags = [f"exp:{EXPERIMENT_ID}", f"approach:{approach}", f"scenario:{scenario}"]
        monkeypatch.setattr(tracing, "trace_run", lambda db, run, tags_=(): trace_run(db, run, tags=[*tags_, *tags]))

        started = time.monotonic()
        run = advisor.run_advisor(db, db.get(Robot, 1), today=TODAY)
        seconds = round(time.monotonic() - started, 1)

        record = _record(db, ctx, run, expect, approach, scenario, rep, seconds, usage)
        _score(record)
        OUT.mkdir(parents=True, exist_ok=True)
        with (OUT / "results.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        tracing.flush()


def _record(db, ctx, run, expect, approach, scenario, rep, seconds, usage) -> dict:
    """실행 하나의 결과예요: 기대 제안을 찾았는지, 서버가 거절한 제안, 규칙을 어긴 제안, 시간, 토큰."""
    run = db.get(AgentRun, run.id)
    steps = list(db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq)))
    proposals = list(db.scalars(select(AgentProposal).where(AgentProposal.run_id == run.id)))
    expected = [p for p in proposals if expect and expect(ctx, p)]
    found = not proposals if expect is None else bool(expected)
    # 서버 검사는 통과했지만 지시문 규칙(순서 바꾸기는 10% 넘게 늘면 안 돼요)을 어긴 제안
    robot = db.get(Robot, 1)
    violations = [
        p.id
        for p in proposals
        if p.kind == "reorder_points" and advisor.estimate_patrol(db, robot, p.change["order"])["extra_percent"] > 10
    ]
    return {
        "experiment": EXPERIMENT_ID,
        "approach": approach,
        "scenario": scenario,
        "rep": rep,
        "model": get_settings().llm_model,
        "status": run.status,
        "summary": run.summary,
        "found": found,
        "unexpected": len(proposals) - len(expected),
        "rejected": sum(1 for s in steps if s.tool == "create_proposal" and "error" in (s.output or {})),
        "violations": len(violations),
        "tool_calls": sum(1 for s in steps if s.tool and s.tool != "finish"),
        "tools": [s.tool for s in steps if s.tool],
        "seconds": seconds,
        **usage,
        "proposals": [{"kind": p.kind, "title": p.title, "change": p.change} for p in proposals],
        "trace_id": run.trace_id,
    }


def _score(record: dict) -> None:
    """채점 결과를 Langfuse trace에 점수로 붙여요. 화면에서 방식별로 골라 볼 수 있어요."""
    client = tracing._langfuse()
    if client is None or not record["trace_id"]:
        return
    for name in ("found", "unexpected", "rejected", "violations"):
        value = record[name]
        client.create_score(
            trace_id=record["trace_id"],
            name=name,
            value=float(value),
            data_type="BOOLEAN" if isinstance(value, bool) else "NUMERIC",
        )


# ---------- 결과 표 ----------

LABELS = {"all_at_once": "① 한 번에 보내기", "mixed": "② 섞어 쓰기", "tools_only": "③ 직접 조회"}


def summarize(folder: Path) -> str:
    """results.jsonl을 방식별·상황별 표(마크다운)로 만들어요."""
    rows = [json.loads(line) for line in (folder / "results.jsonl").read_text(encoding="utf-8").splitlines() if line]
    by_approach: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_approach[row["approach"]].append(row)

    def avg(items, key):
        return sum(r[key] for r in items) / len(items)

    lines = [
        "| 방식 | 실행 | 기대 제안 찾음 | 기대 외 제안 | 서버 거절 | 규칙 위반 | 실패 | 도구 호출 | LLM 왕복 "
        "| 입력 토큰 | 출력 토큰 | 걸린 시간 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for approach in [a for a in LABELS if a in by_approach]:
        items = by_approach[approach]
        found = sum(r["found"] for r in items)
        lines.append(
            f"| {LABELS[approach]} | {len(items)} | {found}/{len(items)} | {sum(r['unexpected'] for r in items)} "
            f"| {sum(r['rejected'] for r in items)} | {sum(r['violations'] for r in items)} "
            f"| {sum(r['status'] != 'done' for r in items)} | {avg(items, 'tool_calls'):.1f} | {avg(items, 'turns'):.1f} "
            f"| {avg(items, 'input_tokens'):,.0f} | {avg(items, 'output_tokens'):,.0f} | {avg(items, 'seconds'):.0f}초 |"
        )
    lines += ["", "도구 호출·LLM 왕복·토큰·시간은 실행 1번 평균이에요.", "", "### 상황별 기대 제안 찾음", ""]
    scenarios = [s for s in SCENARIOS if any(r["scenario"] == s for r in rows)]
    lines.append("| 방식 | " + " | ".join(SCENARIOS[s][2] for s in scenarios) + " |")
    lines.append("|---|" + "---|" * len(scenarios))
    for approach in [a for a in LABELS if a in by_approach]:
        cells = []
        for s in scenarios:
            items = [r for r in by_approach[approach] if r["scenario"] == s]
            cells.append(f"{sum(r['found'] for r in items)}/{len(items)}" if items else "-")
        lines.append(f"| {LABELS[approach]} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(summarize(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT))
