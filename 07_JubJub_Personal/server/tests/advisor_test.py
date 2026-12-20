"""운영 개선 제안 에이전트를 검증해요: 기본 자료, 도구, 공통 래퍼, 그리고 가짜 LLM으로 실행 흐름 전체.

기록 준비 함수는 일일 보고 테스트의 것을 그대로 써요.
TODAY가 12월 1일(화)이라 기간은 11월 24일(화)~30일(월)이고, 28·29일이 주말이에요.
"""

import json
from datetime import UTC, date, datetime, time, timedelta
from math import ceil
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent import llm, logbook
from app.agent.advisor import (
    ADVISOR_INSTRUCTIONS,
    MAX_TOOL_CALLS,
    STEP_TYPES,
    TOOLS,
    _call_tool,
    check_schedule_conflicts,
    collect_basics,
    create_proposal,
    estimate_patrol,
    get_detection_stats,
    get_past_proposals,
    get_point_detail,
    run_advisor,
)
from app.core.config import get_settings
from app.models import AgentProposal, AgentRun, AgentStep, PatrolPoint, Robot, RobotState, Route, Schedule
from app.services.parks import distance_meters
from tests import patrol_fixtures
from tests.daily_report_test import (
    BENCH,
    DAY,
    GRASS,
    add_detection,
    add_error,
    add_point_record,
    add_task,
    kst,
    near,
    setup_park,
)
from tests.patrol_fixtures import choose, config

setup_client = patrol_fixtures.setup_client

TODAY = date(2026, 12, 1)
SATURDAY = date(2026, 11, 28)


def test_basics_without_records(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, ctx["robot_id"])

    basics = collect_basics(db, robot, today=TODAY)

    assert basics["today"] == "2026-12-01"
    assert basics["period_days"] == 7
    # 한 번도 연결된 적 없는 로봇이에요 (상태는 offline, 배터리 모름)
    assert basics["robot"] == {"id": 1, "name": "로봇 1", "battery_voltage": None, "status": "offline"}
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    assert basics["route"]["points"] == [
        {"seq": 0, "point_id": grass, "name": "잔디광장"},
        {"seq": 1, "point_id": bench, "name": "벤치"},
    ]
    assert basics["route"]["station"]["name"]
    assert basics["schedules"] == [
        {"id": basics["schedules"][0]["id"], "run_at": "10:00", "repeat": "weekdays", "enabled": True}
    ]
    assert basics["point_stats"] == [
        {"point_id": grass, "detections": 0, "arrived": 0, "skipped": 0},
        {"point_id": bench, "detections": 0, "arrived": 0, "skipped": 0},
    ]
    assert len(basics["hourly"]) == 12
    assert basics["hourly"][0] == {"range": "00–02", "weekday": 0, "weekend": 0}
    assert basics["patrol_results"] == {
        "completed": 0,
        "stopped": 0,
        "aborted": 0,
        "missed": 0,
        "running": 0,
        "median_minutes": None,
    }
    assert basics["errors"] == []
    assert basics["past_proposals"] == []


def test_basics_counts_only_this_robot_in_period(setup_client):
    """기간 안·이 로봇 기록만 세고, 오늘·8일 전·다른 로봇 기록은 빼요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    state = db.get(RobotState, 1)  # 로봇을 만들면 offline 상태가 같이 생겨요
    state.status, state.battery_voltage = "idle", 11.4
    db.commit()

    # 순찰: 월 10:00 완료(30분), 토 14:00 완료(50분), 월 15:00 진행 중, 월 16:00 중지(30분)
    monday = add_task(db, ctx, kst(10))
    saturday = add_task(db, ctx, kst(14, day=SATURDAY))
    saturday.ended_at = saturday.started_at + timedelta(minutes=50)
    add_task(db, ctx, kst(15), result=None)
    add_task(db, ctx, kst(16), result="stopped")  # 중앙값에는 안 들어가요
    db.commit()
    # 기간 밖: 오늘, 8일 전
    today_task = add_task(db, ctx, kst(10, day=TODAY))
    add_task(db, ctx, kst(10, day=date(2026, 11, 23)))

    # 지점 기록: 월요일에 잔디광장 도착, 벤치 건너뜀
    add_point_record(db, monday, grass, kst(10, 5))
    add_point_record(db, monday, bench, kst(10, 10), seq=1, reason="사람이 많아요")

    # 탐지: 잔디광장(평일 10시), 벤치 10m(토요일 14시), 잔디광장 100m(어느 지점도 아님, 평일 10시)
    add_detection(db, ctx, monday, kst(10, 1), GRASS)
    add_detection(db, ctx, saturday, kst(14, 30, day=SATURDAY), near(BENCH, 10))
    add_detection(db, ctx, monday, kst(11), near(GRASS, 100), result="failed", reason="놓쳤어요")
    add_detection(db, ctx, today_task, kst(10, 1, day=TODAY), GRASS)  # 기간 밖

    # 오류: 길 막힘 2번, 배터리 1번, 오늘 1번(기간 밖)
    add_error(db, ctx, monday, kst(10, 20))
    add_error(db, ctx, saturday, kst(14, 40, day=SATURDAY))
    add_error(db, ctx, None, kst(9), code="low_battery", action="stopped")
    add_error(db, ctx, None, kst(9, day=TODAY))

    # 다른 로봇의 기록은 섞이면 안 돼요
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()
    other = {**ctx, "robot_id": 2}
    other_task = add_task(db, other, kst(12))
    add_detection(db, other, other_task, kst(12, 1), GRASS)
    add_error(db, other, other_task, kst(12, 2))

    basics = collect_basics(db, db.get(Robot, 1), today=TODAY)

    assert basics["robot"]["status"] == "idle"
    assert basics["robot"]["battery_voltage"] == 11.4
    assert basics["point_stats"] == [
        {"point_id": grass, "detections": 1, "arrived": 1, "skipped": 0},
        {"point_id": bench, "detections": 1, "arrived": 0, "skipped": 1},
    ]
    hourly = {h["range"]: h for h in basics["hourly"]}
    assert hourly["10–12"] == {"range": "10–12", "weekday": 2, "weekend": 0}
    assert hourly["14–16"] == {"range": "14–16", "weekday": 0, "weekend": 1}
    assert sum(h["weekday"] + h["weekend"] for h in basics["hourly"]) == 3
    assert basics["patrol_results"] == {
        "completed": 2,
        "stopped": 1,
        "aborted": 0,
        "missed": 0,
        "running": 1,
        "median_minutes": 40,  # 완료한 30분과 50분의 중앙값
    }
    assert basics["errors"] == [{"code": "path_blocked", "count": 2}, {"code": "low_battery", "count": 1}]
    assert DAY < TODAY  # DAY(11월 30일)가 기간 안이라는 전제예요


def test_basics_robot_without_route(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()

    basics = collect_basics(db, db.get(Robot, 2), today=TODAY)

    assert basics["route"] is None
    assert basics["schedules"] == []
    assert basics["point_stats"] == []


# ---------- 조회 도구 ----------


def test_basics_include_past_proposals(setup_client):
    """지난 제안은 도구로 따로 보지 않고 기본 자료에 처음부터 들어 있어요 (최근 30일, 최신순)."""
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    add_proposal(db, ctx, kst(9, day=TODAY - timedelta(days=3)), status="dismissed", dismiss_reason="공사 중이에요")
    add_proposal(db, ctx, kst(9, day=TODAY - timedelta(days=40)))  # 30일보다 오래돼서 빠져요

    basics = collect_basics(db, robot, today=TODAY)

    assert basics["past_proposals"] == get_past_proposals(db, robot, today=TODAY)["proposals"]
    assert [(p["status"], p["dismiss_reason"], p["days_ago"]) for p in basics["past_proposals"]] == [
        ("dismissed", "공사 중이에요", 3)
    ]


def add_week(db, ctx: dict) -> None:
    """조회 도구 테스트용 일주일 기록이에요.

    - 월(11/30) 10:00 순찰: 잔디광장 도착, 벤치 건너뜀(사람이 많아요)
    - 토(11/28) 14:00 순찰: 벤치 건너뜀(길이 막혀요)
    - 탐지 4개: 잔디광장 월 10:01 캔 주움 / 벤치 10m 토 14:30 페트 주움 /
      잔디광장 100m(지점 밖) 월 11:00 캔 실패 / 잔디광장 월 08:00 유리 시도 안 함 (UTC로는 일요일 23시)
    """
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    monday = add_task(db, ctx, kst(10))
    saturday = add_task(db, ctx, kst(14, day=SATURDAY))
    add_point_record(db, monday, grass, kst(10, 5))
    add_point_record(db, monday, bench, kst(10, 10), seq=1, reason="사람이 많아요")
    add_point_record(db, saturday, bench, kst(14, 10, day=SATURDAY), seq=1, reason="길이 막혀요")
    add_detection(db, ctx, monday, kst(10, 1), GRASS, material="can")
    add_detection(db, ctx, saturday, kst(14, 30, day=SATURDAY), near(BENCH, 10), material="plastic")
    add_detection(db, ctx, monday, kst(11), near(GRASS, 100), material="can", result="failed", reason="놓쳤어요")
    add_detection(db, ctx, monday, kst(8), GRASS, material="glass", result=None)


def test_point_detail_by_day(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    bench = ctx["points"]["벤치"]

    detail = get_point_detail(db, db.get(Robot, 1), bench, today=TODAY)

    assert (detail["point_id"], detail["name"], detail["days"]) == (bench, "벤치", 7)
    by_day = {row["date"]: row for row in detail["by_day"]}
    assert list(by_day) == [f"2026-11-{d}" for d in range(24, 31)]  # 기록 없는 날도 오래된 순으로 7줄
    assert by_day["2026-11-28"] == {
        "date": "2026-11-28",
        "arrived": 0,
        "skipped": 1,
        "skip_reasons": ["길이 막혀요"],
        "detections": 1,
    }
    assert by_day["2026-11-30"] == {
        "date": "2026-11-30",
        "arrived": 0,
        "skipped": 1,
        "skip_reasons": ["사람이 많아요"],
        "detections": 0,  # 그날 탐지는 잔디광장 근처예요
    }
    assert by_day["2026-11-24"] == {
        "date": "2026-11-24",
        "arrived": 0,
        "skipped": 0,
        "skip_reasons": [],
        "detections": 0,
    }

    # 2일이면 29·30일만 봐요 (토요일 기록은 빠져요)
    short = get_point_detail(db, db.get(Robot, 1), bench, days=2, today=TODAY)
    assert [row["date"] for row in short["by_day"]] == ["2026-11-29", "2026-11-30"]
    assert sum(row["skipped"] for row in short["by_day"]) == 1


def test_point_detail_rejects_bad_input(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    grass = ctx["points"]["잔디광장"]

    assert get_point_detail(db, robot, 9999, today=TODAY) == {"error": "이 로봇 경로에 없는 지점이에요"}
    for days in (0, 31, True, "7"):
        assert get_point_detail(db, robot, grass, days=days, today=TODAY) == {"error": "days는 1~30 사이 정수예요"}


def test_detection_stats_groups(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    robot = db.get(Robot, 1)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    by_point = get_detection_stats(db, robot, group_by="point", today=TODAY)
    assert by_point == {
        "group_by": "point",
        "days": 7,
        "groups": [
            {"key": "잔디광장", "point_id": grass, "detections": 2, "collected": 1, "failed": 0},
            {"key": "벤치", "point_id": bench, "detections": 1, "collected": 1, "failed": 0},
            {"key": "지점 밖", "point_id": None, "detections": 1, "collected": 0, "failed": 1},
        ],
    }

    hours = {g["key"]: g for g in get_detection_stats(db, robot, group_by="hour", today=TODAY)["groups"]}
    assert len(hours) == 12
    assert hours["10–12"] == {"key": "10–12", "detections": 2, "collected": 1, "failed": 1}
    assert hours["08–10"]["detections"] == 1
    assert hours["14–16"]["detections"] == 1
    assert hours["00–02"]["detections"] == 0

    weekdays = get_detection_stats(db, robot, group_by="weekday", today=TODAY)["groups"]
    assert [g["key"] for g in weekdays] == ["월", "화", "수", "목", "금", "토", "일"]
    assert [g["detections"] for g in weekdays] == [3, 0, 0, 0, 0, 1, 0]

    materials = get_detection_stats(db, robot, group_by="material", today=TODAY)["groups"]
    assert [(g["key"], g["detections"]) for g in materials] == [
        ("plastic", 1),
        ("can", 2),
        ("glass", 1),
        ("general", 0),
    ]


def test_detection_stats_rejects_bad_input(setup_client):
    client, db = setup_client
    setup_park(client, db)
    robot = db.get(Robot, 1)

    assert get_detection_stats(db, robot, group_by="day", today=TODAY) == {
        "error": "group_by는 point, hour, weekday, material 중 하나예요"
    }
    assert "error" in get_detection_stats(db, robot, days=31, today=TODAY)


# ---------- 검증 도구 ----------

# 분리수거장과 지점 셋이 직사각형 모서리에 있어서, 순서에 따라 거리가 달라져요.
#   A(북서) ── B(북동)
#   │           │
#   S(남서) ── C(남동)
STATION = (37.5, 127.0)
CORNERS = {"A": (37.501, 127.0), "B": (37.501, 127.002), "C": (37.5, 127.002)}


def setup_square_route(client, db) -> dict[str, int]:
    """로봇 1대에 경로 S → A → B → C → S를 저장하고 지점 이름 → id를 돌려줘요."""
    park_id = int(choose(client)["id"])
    db.add(Robot(id=1, name="로봇 1", serial_no="robot-1", park_id=park_id, assigned_at=datetime.now(UTC)))
    db.commit()
    body = {
        "station": {"latitude": STATION[0], "longitude": STATION[1]},
        "points": [
            {"id": f"local-{name}", "name": name, "position": {"latitude": lat, "longitude": lng}}
            for name, (lat, lng) in CORNERS.items()
        ],
        "schedule": config()["schedule"],  # 시간표는 하나 이상 있어야 저장돼요
    }
    response = client.put("/route?robotId=1", json=body)
    assert response.status_code == 200, response.text
    return {p.name: p.id for p in db.scalars(select(PatrolPoint).where(PatrolPoint.park_id == park_id))}


def expected(names: str) -> dict:
    """테스트가 따로 계산한 거리·시간이에요. 기본값: 0.3m/s, 지점마다 10초."""
    stops = [STATION, *[CORNERS[n] for n in names], STATION]
    meters = sum(distance_meters(*a, *b) for a, b in zip(stops, stops[1:], strict=False))
    return {"distance_m": round(meters), "minutes": ceil((meters / 0.3 + len(names) * 10) / 60)}


def test_estimate_patrol_compares_with_current_order(setup_client):
    client, db = setup_client
    ids = setup_square_route(client, db)
    robot = db.get(Robot, 1)

    result = estimate_patrol(db, robot, [ids["A"], ids["C"], ids["B"]])  # 대각선으로 두 번 가로질러요

    assert result == {
        "point_ids": [ids["A"], ids["C"], ids["B"]],
        "points": 3,
        **expected("ACB"),
        "current": expected("ABC"),
        "extra_minutes": expected("ACB")["minutes"] - expected("ABC")["minutes"],
        "extra_percent": round(
            (expected("ACB")["minutes"] - expected("ABC")["minutes"]) / expected("ABC")["minutes"] * 100
        ),
        "basis": "기본값",
    }
    assert result["distance_m"] > result["current"]["distance_m"]
    assert result["extra_percent"] > 10  # 이 순서는 지시문 기준(10% 이하)에 안 맞아요

    # 반대 방향으로 돌면 거리가 같아요
    reverse = estimate_patrol(db, robot, [ids["C"], ids["B"], ids["A"]])
    assert (reverse["extra_minutes"], reverse["extra_percent"]) == (0, 0)


def test_estimate_patrol_uses_speed_setting(setup_client, monkeypatch):
    client, db = setup_client
    ids = setup_square_route(client, db)
    monkeypatch.setenv("PATROL_DEFAULT_SPEED_MPS", "1.0")
    monkeypatch.setenv("PATROL_DEFAULT_DWELL_SECONDS", "0")
    get_settings.cache_clear()
    try:
        result = estimate_patrol(db, db.get(Robot, 1), [ids["A"], ids["B"], ids["C"]])
    finally:
        get_settings.cache_clear()  # 다른 테스트는 기본값을 써야 해요

    assert result["minutes"] == ceil(expected("ABC")["distance_m"] / 60)  # 1m/s, 머무는 시간 없음


def test_estimate_patrol_rejects_other_points(setup_client):
    client, db = setup_client
    ids = setup_square_route(client, db)
    robot = db.get(Robot, 1)
    a, b, c = ids["A"], ids["B"], ids["C"]

    assert estimate_patrol(db, robot, [a, a, b, c]) == {"error": "같은 지점이 두 번 들어 있어요"}
    # 지점을 빼는 것도 안 돼요 (지점 삭제 제안은 2차)
    assert estimate_patrol(db, robot, [a, b])["missing"] == [c]
    assert estimate_patrol(db, robot, [a, b, 9999]) == {
        "error": "지금 경로 지점과 같은 지점이어야 해요. 순서만 바꿀 수 있어요",
        "missing": [c],
        "unknown": [9999],
    }
    for bad in ([str(a), b, c], [True, b, c], "1,2,3"):
        assert estimate_patrol(db, robot, bad) == {"error": "point_ids는 지점 id(정수) 목록이에요"}

    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=robot.park_id, assigned_at=datetime.now(UTC)))
    db.commit()
    assert estimate_patrol(db, db.get(Robot, 2), [a, b, c]) == {"error": "이 로봇은 아직 순찰 경로가 없어요"}


def test_schedule_conflicts_with_default_estimate(setup_client):
    """기록이 없으면 지금 경로로 어림한 시간으로 봐요. 기존 시간표는 평일 10:00 하나예요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    minutes = estimate_patrol(db, robot, list(ctx["points"].values()))["minutes"]
    assert 20 < minutes < 60  # 아래 시각들이 이 범위를 전제로 해요

    result = check_schedule_conflicts(db, robot, "10:10", "weekdays", today=TODAY)
    assert result == {
        "run_at": "10:10",
        "repeat": "weekdays",
        "ok": False,
        "conflicts": [{"id": result["conflicts"][0]["id"], "run_at": "10:00", "repeat": "weekdays", "gap_minutes": 10}],
        "patrol_minutes": minutes,
        "basis": "기본값",
    }

    def ok(run_at: str, repeat: str) -> bool:
        return check_schedule_conflicts(db, robot, run_at, repeat, today=TODAY)["ok"]

    assert ok("10:10", "weekends")  # 평일과 주말은 안 겹쳐요
    assert not ok("10:10", "daily")  # 매일은 평일과 겹쳐요
    assert not ok("09:40", "weekdays")  # 기존보다 먼저 시작해도 겹쳐요
    assert ok("11:00", "weekdays")  # 60분 차이


def test_schedule_conflicts_use_recorded_patrol_time(setup_client):
    """최근 7일 끝까지 돈 순찰이 있으면 그 중앙값(여기선 30분)으로 봐요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    add_task(db, ctx, kst(10))  # 30분
    add_task(db, ctx, kst(10, day=SATURDAY))  # 30분

    result = check_schedule_conflicts(db, robot, "10:30", "weekdays", today=TODAY)
    assert (result["patrol_minutes"], result["basis"], result["ok"]) == (
        30,
        "최근 7일 기록",
        True,
    )  # 딱 30분이면 안 겹쳐요
    assert check_schedule_conflicts(db, robot, "10:29", "weekdays", today=TODAY)["ok"] is False


def test_schedule_conflicts_skip_disabled_and_wrap_midnight(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    morning = db.scalar(select(Schedule).where(Schedule.robot_id == 1))
    morning.enabled = False  # 꺼진 시간표는 안 봐요
    db.add(Schedule(park_id=ctx["park_id"], robot_id=1, run_at=time(23, 50), enabled=True, label="밤", repeat="daily"))
    db.commit()

    assert check_schedule_conflicts(db, robot, "10:00", "weekdays", today=TODAY)["ok"] is True
    night = check_schedule_conflicts(db, robot, "00:10", "weekends", today=TODAY)
    assert night["ok"] is False
    assert night["conflicts"][0]["run_at"] == "23:50"
    assert night["conflicts"][0]["gap_minutes"] == 20


def test_schedule_conflicts_reject_bad_input(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)

    for run_at in ("9:00", "14시", "", None, "14:00:00"):
        assert check_schedule_conflicts(db, robot, run_at, "daily", today=TODAY) == {
            "error": 'run_at은 "14:00"처럼 HH:MM 형식이에요'
        }
    assert check_schedule_conflicts(db, robot, "25:00", "daily", today=TODAY) == {
        "error": "run_at은 00:00~23:59 사이 시각이에요"
    }
    assert check_schedule_conflicts(db, robot, "14:00", "monthly", today=TODAY) == {
        "error": "repeat는 daily, weekdays, weekends 중 하나예요"
    }

    # 기록도 경로도 없으면 시간을 어림할 수 없어요
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()
    assert check_schedule_conflicts(db, db.get(Robot, 2), "14:00", "daily", today=TODAY) == {
        "error": "이 로봇은 아직 순찰 경로가 없어요"
    }


# ---------- 기억 도구 ----------


def add_proposal(db, ctx: dict, created_at: datetime, *, robot_id=1, kind="check_point", status="pending", **fields):
    """제안 하나. 실행(agent_runs)도 같이 만들어요 (run_id가 꼭 있어야 해요)."""
    run = logbook.start_run(db, kind="advisor", trigger="manual", park_id=ctx["park_id"], robot_id=robot_id)
    proposal = AgentProposal(
        park_id=ctx["park_id"],
        robot_id=robot_id,
        run_id=run.id,
        kind=kind,
        title=fields.get("title", "제안"),
        summary="요약",
        reason="이유",
        evidence=[{"tool": "get_point_detail"}],
        change=fields.get("change", {"point_id": 1}),
        status=status,
        dismiss_reason=fields.get("dismiss_reason"),
        created_at=created_at,
    )
    db.add(proposal)
    db.commit()
    return proposal


def test_past_proposals_newest_first(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()

    dismissed = add_proposal(
        db,
        ctx,
        kst(10, day=TODAY - timedelta(days=7)),
        kind="reorder_points",
        status="dismissed",
        title="벤치를 먼저 들러요",
        change={"order": [2, 1]},
        dismiss_reason="공사 중이라 그대로 둘게요",
    )
    today_one = add_proposal(db, ctx, kst(8, day=TODAY))  # 오늘 낸 것도 넣어요 (UTC로는 어제 23시)
    applied = add_proposal(db, ctx, kst(9, day=TODAY - timedelta(days=30)), kind="add_schedule", status="applied")
    add_proposal(db, ctx, kst(23, day=TODAY - timedelta(days=31)))  # 기간 밖
    add_proposal(db, ctx, kst(9, day=TODAY), robot_id=2)  # 다른 로봇

    result = get_past_proposals(db, robot, today=TODAY)

    assert result["days"] == 30
    assert [p["id"] for p in result["proposals"]] == [today_one.id, dismissed.id, applied.id]
    assert result["proposals"][0]["days_ago"] == 0
    assert result["proposals"][1] == {
        "id": dismissed.id,
        "kind": "reorder_points",
        "title": "벤치를 먼저 들러요",
        "status": "dismissed",
        "dismiss_reason": "공사 중이라 그대로 둘게요",
        "days_ago": 7,
        "change": {"order": [2, 1]},
    }
    assert (result["proposals"][2]["status"], result["proposals"][2]["days_ago"]) == ("applied", 30)

    week = get_past_proposals(db, robot, days=7, today=TODAY)
    assert [p["id"] for p in week["proposals"]] == [today_one.id, dismissed.id]


def test_past_proposals_reject_bad_days(setup_client):
    client, db = setup_client
    setup_park(client, db)

    assert get_past_proposals(db, db.get(Robot, 1), days=0, today=TODAY) == {"error": "days는 1~30 사이 정수예요"}


# ---------- 쓰기 도구 ----------


def advisor_run(db, ctx: dict):
    return logbook.start_run(db, kind="advisor", trigger="manual", park_id=ctx["park_id"], robot_id=1)


def propose(db, run, **overrides) -> dict:
    """기본은 벤치 현장 확인(check_point) 제안이에요. 바꿀 칸만 넘겨요."""
    fields = {
        "kind": "check_point",
        "title": "벤치를 확인해 주세요",
        "summary": "벤치를 3번 연속 건너뛰었어요",
        "reason": "길이 막혀서 건너뛰었다는 기록이 이어져요",
        "evidence": [{"tool": "get_point_detail", "point_id": 2, "skipped": 3}],
        "change": {"point_id": 0},  # 테스트마다 채워요
    }
    return create_proposal(db, db.get(Robot, 1), run, **(fields | overrides), today=TODAY)


def test_create_proposal_saves_pending(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    bench = ctx["points"]["벤치"]

    result = propose(db, run, change={"point_id": bench}, title="  벤치를 확인해 주세요  ")

    saved = db.get(AgentProposal, result["id"])
    assert result == {"id": saved.id, "status": "pending"}
    assert (saved.park_id, saved.robot_id, saved.run_id, saved.kind) == (ctx["park_id"], 1, run.id, "check_point")
    assert saved.title == "벤치를 확인해 주세요"  # 앞뒤 공백은 지워요
    assert saved.evidence == [{"tool": "get_point_detail", "point_id": 2, "skipped": 3}]
    assert saved.change == {"point_id": bench}
    assert (saved.status, saved.decided_at) == ("pending", None)


def busy_bench(db, ctx: dict, n: int = 1) -> None:
    """벤치(경로 2번째)를 탐지 1위로 만들어요. 순서 바꾸기는 탐지 1위 지점이 앞당겨져야 저장돼요."""
    task = add_task(db, ctx, kst(10))
    for i in range(n):
        add_detection(db, ctx, task, kst(10, 1 + i), BENCH)


def test_create_proposal_checks_reorder_and_schedule(setup_client):
    """순서 변경·시간표 추가는 검증 도구와 같은 검사를 서버가 다시 해요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    busy_bench(db, ctx)
    run = advisor_run(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    assert propose(db, run, kind="reorder_points", change={"order": [grass, bench]}) == {
        "error": "지금 순서와 같아요. 바꿀 순서를 넣어요"
    }
    assert propose(db, run, kind="reorder_points", change={"order": [bench]})["missing"] == [grass]
    assert propose(db, run, kind="reorder_points", change={"order": [bench, grass]})["status"] == "pending"

    conflict = propose(db, run, kind="add_schedule", change={"run_at": "10:10", "repeat": "weekdays"})
    assert conflict["error"] == "기존 시간표와 겹쳐요"
    assert conflict["conflicts"][0]["run_at"] == "10:00"
    assert propose(db, run, kind="add_schedule", change={"run_at": "1400", "repeat": "weekends"}) == {
        "error": 'run_at은 "14:00"처럼 HH:MM 형식이에요'
    }
    assert (
        propose(db, run, kind="add_schedule", change={"run_at": "14:00", "repeat": "weekends"})["status"] == "pending"
    )


def test_create_proposal_reorder_must_bring_busy_points_earlier(setup_client):
    """탐지 수로 가중한 평균 방문 순서가 앞당겨져야 해요. 거리가 같은 반대로 돌기라도 같거나 늦어지면 막아요."""
    client, db = setup_client
    ctx = setup_park(client, db)  # 경로: 잔디광장 → 벤치
    run = advisor_run(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    reverse = {"order": [bench, grass]}

    assert propose(db, run, kind="reorder_points", change=reverse) == {
        "error": "최근 7일 탐지가 없어서 순서를 바꿀 근거가 없어요"
    }

    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 1), GRASS)
    add_detection(db, ctx, task, kst(10, 2), GRASS)
    add_detection(db, ctx, task, kst(10, 3, day=TODAY), BENCH)  # 오늘 것은 기간 밖이라 안 세요
    assert propose(db, run, kind="reorder_points", change=reverse) == {
        "error": "탐지가 많은 지점에 더 일찍 가는 순서가 아니에요 "
        "(탐지 수로 가중한 평균 방문 순서: 지금 1.0번째, 바꾼 순서 2.0번째). 탐지가 많은 지점을 앞으로 옮긴 순서만 제안해요"
    }

    busy_bench(db, ctx, n=2)  # 잔디광장 2 · 벤치 2: 바꿔도 평균이 같아요
    assert "지금 1.5번째, 바꾼 순서 1.5번째" in propose(db, run, kind="reorder_points", change=reverse)["error"]

    busy_bench(db, ctx)  # 벤치가 3개로 더 많아져요
    assert propose(db, run, kind="reorder_points", change=reverse)["status"] == "pending"


def test_create_proposal_reorder_weighs_tied_busy_points_together(setup_client):
    """탐지 1위가 둘이면 하나가 앞당겨져도 다른 하나가 그만큼 늦어지면 막아요 (큰 공원 실험에서 나온 반대로 돌기)."""
    client, db = setup_client
    ids = setup_square_route(client, db)  # 경로: A → B → C
    robot = db.get(Robot, 1)
    route_id = db.scalar(select(Route.id).where(Route.robot_id == 1, Route.is_active.is_(True)))
    ctx = {"park_id": robot.park_id, "robot_id": 1, "route_id": route_id}
    task = add_task(db, ctx, kst(10))
    for minute, corner in enumerate(["A", "A", "C", "C"]):  # A 2 · B 0 · C 2
        add_detection(db, ctx, task, kst(10, minute), CORNERS[corner])
    run = advisor_run(db, ctx)
    a, b, c = ids["A"], ids["B"], ids["C"]

    # 반대로 돌면 C는 앞당겨지지만 A가 같은 만큼 늦어져요
    assert (
        "지금 2.0번째, 바꾼 순서 2.0번째"
        in propose(db, run, kind="reorder_points", change={"order": [c, b, a]})["error"]
    )
    # 탐지 없는 B를 맨 뒤로 보내면 A·C가 둘 다 일찍 가요
    assert propose(db, run, kind="reorder_points", change={"order": [c, a, b]})["status"] == "pending"


def test_create_proposal_rejects_bad_fields(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    bench = ctx["points"]["벤치"]
    ok_change = {"point_id": bench}

    def error(**overrides) -> str:
        return propose(db, run, **({"change": ok_change} | overrides))["error"]

    assert error(kind="remove_point") == "kind는 check_point, reorder_points, add_schedule 중 하나예요"
    assert error(title="   ") == "title: 1~60자 글을 넣어요"
    assert error(title="가" * 61) == "title: 1~60자 글을 넣어요"
    assert error(summary=None) == "summary: 1~200자 글을 넣어요"
    assert error(reason="가" * 501) == "reason: 1~500자 글을 넣어요"
    assert error(evidence=[]) == "evidence는 근거 1~5개 목록이에요"
    assert error(evidence=[{"tool": "x"}] * 6) == "evidence는 근거 1~5개 목록이에요"
    assert error(evidence=[{"point_id": 2}]) == "evidence 항목마다 어느 도구 결과인지 tool을 적어요"
    for bad_tool in ("  ", 3, None):
        assert error(evidence=[{"tool": bad_tool}]) == "evidence 항목마다 어느 도구 결과인지 tool을 적어요"
    assert error(evidence="벤치") == "evidence는 근거 1~5개 목록이에요"
    assert error(change={"point_id": bench, "note": "x"}) == "check_point의 change에는 point_id만 넣어요"
    assert error(change={"order": [bench]}) == "check_point의 change에는 point_id만 넣어요"
    assert error(change={"point_id": 9999}) == "point_id는 이 로봇 경로에 있는 지점이에요"
    assert error(change={"point_id": True}) == "point_id는 이 로봇 경로에 있는 지점이에요"
    assert db.scalar(select(AgentProposal.id)) is None  # 하나도 저장되지 않았어요


def test_create_proposal_blocks_pending_duplicate_but_not_dismissed(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    first = propose(db, run, change={"point_id": bench})
    assert propose(db, advisor_run(db, ctx), change={"point_id": bench}) == {
        "error": "같은 대상에 관리자가 아직 답하지 않은 제안이 있어요"
    }
    assert propose(db, run, change={"point_id": grass})["status"] == "pending"  # 다른 지점은 괜찮아요

    db.get(AgentProposal, first["id"]).status = "dismissed"  # 관리자가 무시하면
    db.commit()
    assert propose(db, advisor_run(db, ctx), change={"point_id": bench})["status"] == "pending"  # 다시 낼 수 있어요

    busy_bench(db, ctx)
    assert propose(db, run, kind="reorder_points", change={"order": [bench, grass]})["status"] == "pending"
    other_order = propose(db, advisor_run(db, ctx), kind="reorder_points", change={"order": [bench, grass]})
    assert other_order["error"] == "같은 대상에 관리자가 아직 답하지 않은 제안이 있어요"  # 경로는 하나라서


def test_create_proposal_limits_three_per_run(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    assert propose(db, run, change={"point_id": grass})["status"] == "pending"
    assert propose(db, run, change={"point_id": bench})["status"] == "pending"
    assert (
        propose(db, run, kind="add_schedule", change={"run_at": "14:00", "repeat": "weekends"})["status"] == "pending"
    )
    fourth = propose(db, run, kind="add_schedule", change={"run_at": "16:00", "repeat": "weekends"})
    assert fourth == {"error": "한 번 실행에 제안은 3개까지예요"}
    # 다른 실행은 따로 세요
    assert (
        propose(db, advisor_run(db, ctx), kind="add_schedule", change={"run_at": "16:00", "repeat": "weekends"})[
            "status"
        ]
        == "pending"
    )


# ---------- LLM 연결: 도구 설명서와 공통 래퍼 ----------


def call(db, run, name: str, **args):
    """LLM이 보낸 것처럼 인자를 JSON 글로 바꿔서 _call_tool을 불러요."""
    return _call_tool(db, db.get(Robot, 1), run, name, json.dumps(args, ensure_ascii=False), today=TODAY)


def steps_of(db, run) -> list[AgentStep]:
    return list(db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq)))


def test_tools_are_described_for_llm():
    assert sorted(t["name"] for t in TOOLS) == sorted(STEP_TYPES)  # 설명서와 실행표가 같은 도구를 가져요
    for tool in TOOLS:
        assert tool["type"] == "function"
        assert tool["strict"] is False
        assert tool["description"]
        assert tool["parameters"]["required"][0] == "why"  # 모든 도구가 이유를 받아요
        assert set(tool["parameters"]["required"]) <= set(tool["parameters"]["properties"])


def test_call_tool_runs_and_logs_step(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    run = advisor_run(db, ctx)
    bench = ctx["points"]["벤치"]

    result = call(db, run, "get_point_detail", why="  벤치를 자주 건너뛰어서요 ", point_id=bench, days=None)

    assert result == get_point_detail(db, db.get(Robot, 1), bench, today=TODAY)  # days=null이면 기본 7일
    [step] = steps_of(db, run)
    assert (step.seq, step.step_type, step.tool) == (0, "query", "get_point_detail")
    assert step.title == "벤치 지점의 최근 7일 기록을 봤어요"
    assert step.reason == "벤치를 자주 건너뛰어서요"
    assert step.input == {"point_id": bench, "days": None}  # why는 reason으로 옮겨요
    assert step.output == result


def test_call_tool_titles_come_from_results(setup_client):
    """앱에 보일 한 줄은 코드가 결과 숫자로 만들어요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    call(db, run, "get_detection_stats", why="w", group_by="hour")
    estimate = call(db, run, "estimate_patrol", why="w", point_ids=[bench, grass])
    call(db, run, "check_schedule_conflicts", why="w", run_at="14:00", repeat="weekends")
    call(db, run, "check_schedule_conflicts", why="w", run_at="10:10", repeat="weekdays")
    proposal = call(
        db,
        run,
        "create_proposal",
        why="w",
        kind="check_point",
        title="벤치를 확인해 주세요",
        summary="요약",
        reason="이유",
        evidence=[{"tool": "get_point_detail", "skipped": 3}],
        change={"point_id": bench},
    )
    finished = call(db, run, "finish", why="w", summary=" 제안 1개를 만들었어요 ")

    assert proposal["status"] == "pending"
    assert finished == {"finished": True, "summary": "제안 1개를 만들었어요"}
    assert [(s.step_type, s.title) for s in steps_of(db, run)] == [
        ("query", "최근 7일 탐지를 시간대별로 봤어요"),
        ("validate", f"바꾼 순서는 {estimate['minutes']}분, 지금 순서는 {estimate['current']['minutes']}분 걸려요"),
        ("validate", "주말 14:00 순찰은 기존 시간표와 안 겹쳐요"),
        ("validate", "평일 10:10 순찰은 기존 시간표 1개와 겹쳐요"),
        ("propose", "제안을 저장했어요: 벤치를 확인해 주세요"),
        ("decide", "제안 1개를 만들었어요"),
    ]


def test_call_tool_turns_bad_requests_into_errors(setup_client):
    """깨진 인자·모르는 도구·도구 error도 예외 없이 LLM에 돌려주고, 단계로 남겨요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    run = advisor_run(db, ctx)
    robot = db.get(Robot, 1)

    assert _call_tool(db, robot, run, "get_point_detail", "{point_id: 1", today=TODAY) == {
        "error": "도구 인자는 JSON 객체여야 해요"
    }
    assert _call_tool(db, robot, run, "estimate_patrol", "[1, 2]", today=TODAY) == {
        "error": "도구 인자는 JSON 객체여야 해요"
    }
    unknown = call(db, run, "delete_route", why="w")
    assert unknown["error"].startswith("없는 도구예요")
    assert call(db, run, "get_point_detail", why="w", point_id=9999) == {"error": "이 로봇 경로에 없는 지점이에요"}
    assert call(db, run, "finish", why="w", summary="") == {"error": "summary: 1~200자 글을 넣어요"}
    # days=0은 기본값으로 바꾸지 않고 그대로 넘겨서 error예요 (null만 기본값)
    assert call(db, run, "get_detection_stats", why="w", group_by="point", days=0) == {
        "error": "days는 1~30 사이 정수예요"
    }
    # 지난 제안은 기본 자료에 있어서 도구가 아니에요
    assert call(db, run, "get_past_proposals", why="w")["error"].startswith("없는 도구예요")

    steps = steps_of(db, run)
    assert [s.seq for s in steps] == [0, 1, 2, 3, 4, 5, 6]
    assert steps[0].title == "지점 기록 보기: 도구 인자는 JSON 객체여야 해요"
    assert (steps[2].step_type, steps[2].tool) == ("decide", "delete_route")
    assert steps[2].title.startswith("도구 요청: 없는 도구예요")
    assert steps[3].title == "지점 기록 보기: 이 로봇 경로에 없는 지점이에요"
    assert steps[4].title == "마무리: summary: 1~200자 글을 넣어요"
    assert all(s.reason in (None, "w") for s in steps)


# ---------- 실행: 가짜 LLM으로 흐름 전체 ----------


def tool_call(name: str, call_id: str = "", **args):
    """LLM 응답 속 도구 요청 하나를 흉내 내요 (Responses API의 function_call 항목)."""
    return SimpleNamespace(type="function_call", name=name, call_id=call_id or name, arguments=json.dumps(args))


class FakeLLM:
    """정해 둔 응답을 차례로 돌려주는 가짜 llm.respond예요. None이면 실패(키 없음·오류)를 흉내 내요.

    받은 대화(input)는 그때그때 복사해서 seen에 모아요.
    """

    def __init__(self, monkeypatch, *turns):
        self.turns = list(turns)
        self.seen: list[list] = []
        monkeypatch.setattr(llm, "respond", self)

    def __call__(self, instructions, input_items, tools):
        assert instructions == ADVISOR_INSTRUCTIONS
        assert tools is TOOLS
        self.seen.append(list(input_items))
        turn = self.turns.pop(0)
        if turn is None:
            return None
        if isinstance(turn, str):  # 도구 없이 말로만 답해요
            return SimpleNamespace(output=[SimpleNamespace(type="message")], output_text=turn)
        return SimpleNamespace(output=list(turn), output_text="")


def test_run_advisor_full_flow(setup_client, monkeypatch):
    """조회 → 검증 → 제안 → 마무리. 단계가 순서대로 남고 제안이 대기 상태로 저장돼요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    fake = FakeLLM(
        monkeypatch,
        [
            tool_call("get_point_detail", "c1", why="벤치를 건너뛴 이유를 보려고요", point_id=bench),
            tool_call("get_detection_stats", "c2", why="지점별 탐지를 보려고요", group_by="point"),
        ],
        [
            tool_call(
                "create_proposal",
                "c3",
                why="벤치를 2번 건너뛰었어요",
                kind="check_point",
                title="벤치를 확인해 주세요",
                summary="벤치 주변 길을 확인해 주세요",
                reason="최근 7일 동안 벤치를 2번 건너뛰었어요",
                evidence=[{"tool": "get_point_detail", "point_id": bench, "skipped": 2}],
                change={"point_id": bench},
            )
        ],
        [tool_call("finish", "c4", why="마무리해요", summary="벤치 현장 확인 제안 1개를 만들었어요")],
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    saved = db.get(AgentRun, run.id)
    assert (saved.kind, saved.trigger, saved.robot_id, saved.status) == ("advisor", "manual", 1, "done")
    assert saved.summary == "벤치 현장 확인 제안 1개를 만들었어요"
    assert saved.ended_at is not None
    assert [(s.step_type, s.tool) for s in steps_of(db, run)] == [
        ("collect", None),
        ("query", "get_point_detail"),
        ("query", "get_detection_stats"),
        ("propose", "create_proposal"),
        ("decide", "finish"),
    ]
    collect = steps_of(db, run)[0]
    assert collect.title == "최근 7일 기록을 모았어요"
    assert collect.output == {
        "patrols": 2,
        "detections": 4,
        "skipped": 2,
        "errors": 0,
        "points": 2,
        "schedules": 1,
        "past_proposals": 0,
    }
    [proposal] = db.scalars(select(AgentProposal).where(AgentProposal.run_id == run.id))
    assert (proposal.kind, proposal.change, proposal.status) == ("check_point", {"point_id": bench}, "pending")

    # 처음엔 기본 자료만, 다음부터는 도구 요청과 그 결과가 call_id로 짝지어 붙어요
    first = fake.seen[0]
    assert len(first) == 1 and first[0]["role"] == "user"
    # 지난 제안은 실행 전 상태(없음)예요. 지금 다시 모으면 이번 실행에서 저장한 제안이 들어 있어요
    assert json.loads(first[0]["content"]) == {
        **collect_basics(db, db.get(Robot, 1), today=TODAY),
        "past_proposals": [],
    }
    second = fake.seen[1]
    outputs = [item for item in second if isinstance(item, dict) and item.get("type") == "function_call_output"]
    assert [o["call_id"] for o in outputs] == ["c1", "c2"]
    # OpenAI는 결과 앞에 그 도구 요청이 대화에 있어야 해요: 기본 자료 → 요청 c1·c2 → 결과 c1·c2
    order = [
        getattr(item, "call_id", None) or (item.get("call_id") if isinstance(item, dict) else None) for item in second
    ]
    assert order == [None, "c1", "c2", "c1", "c2"]
    assert [getattr(item, "type", None) for item in second[1:3]] == ["function_call", "function_call"]
    assert json.loads(outputs[0]["output"])["name"] == "벤치"
    assert grass  # 잔디광장은 이 시나리오에서 안 써요


def test_run_advisor_fails_without_llm(setup_client, monkeypatch):
    client, db = setup_client
    setup_park(client, db)
    FakeLLM(monkeypatch, None)

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert (run.status, run.summary) == ("failed", "LLM을 쓸 수 없어서 제안을 만들지 못했어요")
    assert [s.step_type for s in steps_of(db, run)] == ["collect"]


def test_run_advisor_keeps_proposals_when_llm_drops_midway(setup_client, monkeypatch):
    client, db = setup_client
    ctx = setup_park(client, db)
    bench = ctx["points"]["벤치"]
    FakeLLM(
        monkeypatch,
        [
            tool_call(
                "create_proposal",
                why="w",
                kind="check_point",
                title="벤치를 확인해 주세요",
                summary="요약",
                reason="이유",
                evidence=[{"tool": "get_point_detail"}],
                change={"point_id": bench},
            )
        ],
        None,
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert (run.status, run.summary) == ("failed", "LLM 응답이 끊겨 중간에 멈췄어요. 제안 1개를 만들었어요")
    assert db.scalar(select(AgentProposal.status)) == "pending"  # 저장된 제안은 그대로예요


def test_run_advisor_without_finish_uses_closing_text(setup_client, monkeypatch):
    client, db = setup_client
    setup_park(client, db)
    FakeLLM(monkeypatch, "기록이 적어서 이번에는 제안하지 않을게요")

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert (run.status, run.summary) == ("done", "기록이 적어서 이번에는 제안하지 않을게요")


def test_run_advisor_stops_at_tool_call_limit(setup_client, monkeypatch):
    """도구를 12번 넘게 부르면 거기서 마무리해요. finish는 한도에 안 세요."""
    client, db = setup_client
    setup_park(client, db)
    FakeLLM(
        monkeypatch,
        [
            tool_call("get_detection_stats", f"c{i}", why="w", group_by="point", days=i + 1)
            for i in range(MAX_TOOL_CALLS)
        ],
        [
            tool_call("get_detection_stats", "over", why="w", group_by="hour"),
            tool_call("finish", "end", why="w", summary="끝"),
        ],
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert run.status == "done"
    assert run.summary == "도구 호출 한도(12회)에 닿아 마무리했어요. 제안은 없어요"
    assert len(steps_of(db, run)) == 1 + MAX_TOOL_CALLS  # 기본 자료 + 12번


def test_run_advisor_finish_does_not_count_toward_limit(setup_client, monkeypatch):
    client, db = setup_client
    setup_park(client, db)
    FakeLLM(
        monkeypatch,
        [
            tool_call("get_detection_stats", f"c{i}", why="w", group_by="point", days=i + 1)
            for i in range(MAX_TOOL_CALLS)
        ],
        [tool_call("finish", "end", why="w", summary="탐지만 봤어요")],
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert (run.status, run.summary) == ("done", "탐지만 봤어요")


def test_run_advisor_marks_failed_on_unexpected_error(setup_client, monkeypatch):
    client, db = setup_client
    setup_park(client, db)

    def broken(*args, **kwargs):
        raise RuntimeError("집계 실패")

    monkeypatch.setattr("app.agent.advisor.collect_basics", broken)

    with pytest.raises(RuntimeError):
        run_advisor(db, db.get(Robot, 1), today=TODAY)

    run = db.scalar(select(AgentRun).where(AgentRun.kind == "advisor"))
    assert (run.status, run.summary) == ("failed", "운영 개선 제안을 만들다 실패했어요")


def test_run_advisor_answers_repeated_calls_without_running_again(setup_client, monkeypatch):
    """같은 도구를 같은 인자로 또 부르면 앞 결과를 돌려주고, 실행·기록·한도에 안 세요. why가 달라도 같아요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    fake = FakeLLM(
        monkeypatch,
        [tool_call("estimate_patrol", "e1", why="반대 방향을 봐요", point_ids=[bench, grass])],
        [tool_call("estimate_patrol", "e2", why="한 번 더 봐요", point_ids=[bench, grass])],
        [tool_call("finish", "end", why="w", summary="끝")],
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert run.status == "done"
    assert [s.tool for s in steps_of(db, run)] == [None, "estimate_patrol", "finish"]  # 두 번째는 안 남겨요
    outputs = {
        item["call_id"]: json.loads(item["output"])
        for item in fake.seen[2]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    }
    assert outputs["e2"]["note"] == "같은 인자로 이미 부른 도구라 앞 결과를 그대로 돌려줘요"
    assert {k: v for k, v in outputs["e2"].items() if k != "note"} == outputs["e1"]


def test_run_advisor_does_not_reuse_create_proposal_results(setup_client, monkeypatch):
    """제안 저장은 같은 인자여도 매번 서버가 다시 검사해요. 두 번째는 대기 중인 같은 제안이라 막혀요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    proposal = {
        "why": "w",
        "kind": "check_point",
        "title": "벤치를 확인해 주세요",
        "summary": "요약",
        "reason": "이유",
        "evidence": [{"tool": "get_point_detail"}],
        "change": {"point_id": ctx["points"]["벤치"]},
    }
    fake = FakeLLM(
        monkeypatch,
        [tool_call("create_proposal", "c1", **proposal)],
        [tool_call("create_proposal", "c2", **proposal)],
        [tool_call("finish", "end", why="w", summary="끝")],
    )

    run_advisor(db, db.get(Robot, 1), today=TODAY)

    outputs = {
        item["call_id"]: json.loads(item["output"])
        for item in fake.seen[2]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    }
    assert outputs["c1"]["status"] == "pending"
    assert outputs["c2"] == {"error": "같은 대상에 관리자가 아직 답하지 않은 제안이 있어요"}
