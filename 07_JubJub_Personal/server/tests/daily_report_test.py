"""일일 보고(GET /reports/{day})와 하루 집계(collect_day)를 검증해요.

준비 함수(아래 "테스트 데이터 준비")가 공원·로봇·경로·기록을 만들고,
각 테스트는 그 기록으로 나온 숫자와 문장을 확인해요.
"""

from datetime import UTC, date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.agent.stats import collect_day
from app.core.security import create_access_token
from app.models import (
    AgentRun,
    AgentStep,
    DailyReport,
    Detection,
    PatrolPoint,
    Robot,
    RobotError,
    RobotTask,
    RobotTaskPoint,
)
from app.models.patrol import Route
from tests import patrol_fixtures
from tests.patrol_fixtures import choose, config

setup_client = patrol_fixtures.setup_client

KST = timezone(timedelta(hours=9))
DAY = date(2026, 11, 30)

# patrol_fixtures.config()의 두 지점 (잔디광장 37.501, 127.001 / 벤치 37.502, 127.002)
GRASS = (37.501, 127.001)
BENCH = (37.502, 127.002)


# ---------- 테스트 데이터 준비 ----------


def kst(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    """한국 시간으로 적고 UTC로 바꿔서 돌려줘요.

    서버는 시각을 UTC로 저장해요(Postgres가 바꿔 줘요). SQLite는 시간대를 버리고 적힌 숫자만 저장해서,
    한국 시간 그대로 넣으면 9시간 틀어져요. 그래서 넣기 전에 UTC로 바꿔요.
    """
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST).astimezone(UTC)


def near(position: tuple[float, float], meters: float) -> tuple[float, float]:
    """지점에서 북쪽으로 meters만큼 떨어진 좌표예요. 위도 1도는 약 111km예요."""
    return position[0] + meters / 111_000, position[1]


def setup_park(client, db) -> dict:
    """공원 승인 → 로봇 1대 배정 → 경로(지점 2개) 저장까지 해 두고, id들을 돌려줘요."""
    park_id = int(choose(client)["id"])
    db.add(Robot(id=1, name="로봇 1", serial_no="robot-1", park_id=park_id, assigned_at=datetime.now(UTC)))
    db.commit()
    response = client.put("/route?robotId=1", json=config())
    assert response.status_code == 200, response.text

    route_id = db.scalar(select(Route.id).where(Route.robot_id == 1, Route.is_active.is_(True)))
    points = {p.name: p.id for p in db.scalars(select(PatrolPoint).where(PatrolPoint.park_id == park_id))}
    return {"park_id": park_id, "robot_id": 1, "route_id": route_id, "points": points}


def add_task(db, ctx: dict, started_at: datetime, *, task_type="patrol", result="completed") -> RobotTask:
    """순찰(patrol) 또는 분리수거장 이동(station_move) 작업 하나. result=None이면 진행 중이에요."""
    patrol = task_type == "patrol"
    task = RobotTask(
        park_id=ctx["park_id"],
        robot_id=ctx["robot_id"],
        task_type=task_type,
        route_id=ctx["route_id"] if patrol else None,
        trigger="schedule" if patrol else None,
        started_at=started_at,
        ended_at=started_at + timedelta(minutes=30) if result else None,
        result=result,
    )
    db.add(task)
    db.commit()
    return task


def add_detection(
    db,
    ctx: dict,
    task: RobotTask,
    at: datetime,
    position: tuple[float, float] = GRASS,
    *,
    material="can",
    result="collected",
    reason=None,
) -> Detection:
    """탐지 하나. result는 'collected'(주움) / 'failed'(실패) / None(시도 안 함)이에요."""
    detection = Detection(
        park_id=ctx["park_id"],
        robot_id=ctx["robot_id"],
        task_id=task.id,
        client_detection_id=uuid4(),
        confidence=0.9,
        material=material,
        slam_x=0.0,
        slam_y=0.0,
        lat=position[0],
        lng=position[1],
        image_path="test/detection.jpg",
        detected_at=at,
        pickup_result=result,
        pickup_fail_reason=reason,
    )
    db.add(detection)
    db.commit()
    return detection


def add_point_record(db, task: RobotTask, point_id: int, at: datetime, *, seq=0, reason=None) -> RobotTaskPoint:
    """순찰 중 지점 기록. reason이 있으면 건너뜀(skipped), 없으면 도착(arrived)이에요."""
    record = RobotTaskPoint(
        task_id=task.id,
        seq=seq,
        point_id=point_id,
        result="skipped" if reason else "arrived",
        reason=reason,
        occurred_at=at,
    )
    db.add(record)
    db.commit()
    return record


def add_error(
    db, ctx: dict, task: RobotTask | None, at: datetime, *, code="path_blocked", action="returning", detail=None
) -> RobotError:
    """로봇 오류 하나."""
    error = RobotError(
        park_id=ctx["park_id"],
        robot_id=ctx["robot_id"],
        task_id=task.id if task else None,
        code=code,
        action=action,
        slam_x=0.0,
        slam_y=0.0,
        lat=GRASS[0],
        lng=GRASS[1],
        detail=detail,
        occurred_at=at,
    )
    db.add(error)
    db.commit()
    return error


def get_report(client, day: date | str = DAY):
    return client.get(f"/reports/{day}")


# ---------- 테스트 (assert는 직접 채워요) ----------


def test_empty_day(setup_client):
    """기록이 하나도 없는 날."""
    client, db = setup_client
    setup_park(client, db)

    response = get_report(client)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["date"] == "2026-11-30"
    assert body["summary"] == "오늘은 순찰 기록이 없어요."
    assert body["pickups"] == 0
    assert body["pickSuccessRate"] == 0.0
    assert body["patrols"] == 0
    assert body["stationVisits"] == 0
    # 0인 재질·시간대도 빠지지 않아야 화면 막대 자리가 고정돼요
    assert body["byMaterial"] == [
        {"material": "plastic", "count": 0},
        {"material": "can", "count": 0},
        {"material": "glass", "count": 0},
        {"material": "general", "count": 0},
    ]
    assert len(body["hourly"]) == 12
    assert body["hourly"][0] == {"range": "00–02", "count": 0}
    assert body["hourly"][-1] == {"range": "22–24", "count": 0}
    assert all(h["count"] == 0 for h in body["hourly"])
    assert body["unresolved"] == []
    assert body["checkPoints"] == []


def test_mixed_day(setup_client):
    """여러 기록이 섞인 날.

    - 순찰 2번: 10:00 완료, 14:00 시작 못 함(missed)
    - 분리수거장 이동 1번
    - 탐지 4개 (10:30 캔 주움, 11:00 페트 주움, 11:30 유리 실패 '너무 무거움', 12:00 시도 안 함)
    - 10:00 순찰에서 벤치 건너뜀 '사람이 많아요'
    - 10:40 오류 path_blocked (detail '나뭇가지')
    """
    client, db = setup_client
    ctx = setup_park(client, db)
    morning = add_task(db, ctx, kst(10))
    add_task(db, ctx, kst(14), result="missed")
    add_task(db, ctx, kst(12), task_type="station_move")
    add_detection(db, ctx, morning, kst(10, 30), material="can")
    add_detection(db, ctx, morning, kst(11), material="plastic")
    add_detection(db, ctx, morning, kst(11, 30), material="glass", result="failed", reason="너무 무거움")
    add_detection(db, ctx, morning, kst(12), result=None)
    add_point_record(db, morning, ctx["points"]["벤치"], kst(10, 20), seq=1, reason="사람이 많아요")
    add_error(db, ctx, morning, kst(10, 40), detail="나뭇가지")

    response = get_report(client)
    assert response.status_code == 200, response.text
    body = response.json()

    # 시도 안 한 12:00 탐지는 성공률 분모에서 빠져요 → 2 / (2 + 1)
    assert body["pickups"] == 2
    assert body["pickSuccessRate"] == 66.7
    # 순찰은 시작 못 한(missed) 것도 세요. 분리수거장 이동은 따로 세요
    assert body["patrols"] == 2
    assert body["stationVisits"] == 1
    # 재질·시간대는 주운 것만 세요
    assert {m["material"]: m["count"] for m in body["byMaterial"]} == {
        "plastic": 1,
        "can": 1,
        "glass": 0,
        "general": 0,
    }
    hourly = {h["range"]: h["count"] for h in body["hourly"]}
    assert hourly["10–12"] == 2
    assert sum(hourly.values()) == 2
    # 탐지 4개가 모두 잔디광장 위치라 가장 많은 지점은 4개예요 (지점별은 못 주운 것도 세요)
    assert body["summary"] == (
        "오늘은 2번 순찰하며 쓰레기 2개를 주웠어요(성공률 66.7%). "
        "분리수거장에 1번 다녀왔어요. "
        "잔디광장에서 쓰레기가 가장 많았어요(4개)."
    )
    assert body["unresolved"] == [
        {"kind": "unpickable", "title": "줍지 못한 쓰레기 1개", "body": "11:30:00 유리 · 너무 무거움"},
        {"kind": "robotError", "title": "로봇 오류 1번", "body": "10:40:00 길이 막힘 · 나뭇가지"},
        {"kind": "missedPoint", "title": "돌지 못한 순찰 지점 1곳", "body": "10:20:00 벤치 · 사람이 많아요"},
    ]


def test_kst_day_boundary(setup_client):
    """한국 날짜 경계.

    - 11/30 23:30 (KST) 탐지 → 11/30 보고서에 들어가야 해요
    - 12/1 00:00 (KST) 탐지 → 11/30에는 없고 12/1 보고서에 들어가야 해요
    """
    client, db = setup_client
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(23))
    add_detection(db, ctx, task, kst(23, 30))
    add_detection(db, ctx, task, kst(0, day=date(2026, 12, 1)))

    nov30 = get_report(client, DAY)
    dec1 = get_report(client, date(2026, 12, 1))
    assert nov30.status_code == 200, nov30.text
    assert dec1.status_code == 200, dec1.text
    nov30, dec1 = nov30.json(), dec1.json()

    assert nov30["pickups"] == 1
    assert {h["range"]: h["count"] for h in nov30["hourly"]}["22–24"] == 1
    assert nov30["patrols"] == 1  # 11/30 23:00에 시작한 순찰
    assert dec1["pickups"] == 1
    assert {h["range"]: h["count"] for h in dec1["hourly"]}["00–02"] == 1
    assert dec1["patrols"] == 0  # 순찰은 시작한 날(11/30)에만 세요


def test_points_within_30m(setup_client):
    """지점 배정 (API 응답에는 없어서 collect_day를 직접 불러요).

    - 잔디광장에서 10m, 29m → 잔디광장 2개
    - 벤치에서 20m → 벤치 1개
    - 벤치에서 31m, 잔디광장에서 남쪽 100m → 어느 지점과도 30m 넘게 떨어져서 바깥 2개
    """
    client, db = setup_client
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 10), near(GRASS, 10))
    add_detection(db, ctx, task, kst(10, 15), near(GRASS, 29))
    add_detection(db, ctx, task, kst(10, 20), near(BENCH, 20))
    add_detection(db, ctx, task, kst(10, 25), near(BENCH, 31))
    add_detection(db, ctx, task, kst(10, 30), near(GRASS, -100))

    stats = collect_day(db, ctx["park_id"], DAY)

    assert [(p["name"], p["count"]) for p in stats["by_point"]] == [("잔디광장", 2), ("벤치", 1)]
    assert stats["outside_points"] == 2


# ---------- 권한·입력 ----------


def test_report_requires_approved_registration(setup_client):
    """가입(공원 포함) 승인 전이면 로그인 확인 단계(services/auth.py)에서 403이에요."""
    client, _ = setup_client

    response = get_report(client)

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "registration_pending"


def test_report_requires_park(setup_client):
    """공원 없이 만들어진 관리자는 로그인 확인 단계에서 403이에요."""
    client, _ = setup_client
    token, _ = create_access_token(2)

    response = client.get(f"/reports/{DAY}", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "registration_incomplete"


def test_report_rejects_bad_date(setup_client):
    """날짜 형식이 틀리면 422예요."""
    client, db = setup_client
    setup_park(client, db)

    assert get_report(client, "abc").status_code == 422
    assert get_report(client, "2026-13-01").status_code == 422


def test_report_requires_login(setup_client):
    """토큰이 없으면 401이에요."""
    client, _ = setup_client
    client.headers.pop("Authorization")

    response = get_report(client)

    assert response.status_code == 401, response.text


# ---------- 저장·재사용 (daily_reports) ----------


def today_kst() -> date:
    return datetime.now(KST).date()


def saved_reports(db) -> list[DailyReport]:
    db.expire_all()  # API가 같은 세션으로 커밋한 최신 값을 다시 읽어요
    return list(db.scalars(select(DailyReport)))


def test_past_day_is_saved_once(setup_client):
    """지난 날은 처음 조회할 때 저장하고, 다시 조회해도 새로 만들지 않아요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 30))

    first = get_report(client)
    assert first.status_code == 200, first.text
    rows = saved_reports(db)
    assert len(rows) == 1
    row = rows[0]
    assert (row.park_id, row.report_date, row.source) == (ctx["park_id"], DAY, "template")
    assert row.summary == first.json()["summary"]
    assert row.metrics["pickups"] == 1
    assert row.check_points == []

    second = get_report(client)
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert db.scalar(select(func.count()).select_from(DailyReport)) == 1


def test_saved_summary_is_reused_when_numbers_match(setup_client):
    """숫자가 그대로면 저장된 문장을 그대로 돌려줘요 (나중에 LLM 문장을 다시 만들지 않게)."""
    client, db = setup_client
    ctx = setup_park(client, db)
    add_task(db, ctx, kst(10))
    assert get_report(client).status_code == 200

    row = saved_reports(db)[0]
    row.summary = "저장된 문장이에요."
    db.commit()

    assert get_report(client).json()["summary"] == "저장된 문장이에요."


def test_late_records_update_saved_report(setup_client):
    """저장한 뒤 그날 기록이 늦게 들어오면(로봇 재연결 등) 같은 줄을 새 숫자·문장으로 고쳐요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 30))
    before = get_report(client).json()

    add_detection(db, ctx, task, kst(11), material="plastic")
    after = get_report(client)

    assert after.status_code == 200, after.text
    assert after.json()["pickups"] == before["pickups"] + 1
    rows = saved_reports(db)
    assert len(rows) == 1
    assert rows[0].metrics["pickups"] == 2
    assert rows[0].summary == after.json()["summary"] != before["summary"]


def test_today_is_not_saved(setup_client):
    """오늘은 기록이 계속 쌓이는 중이라 계산만 하고 저장하지 않아요."""
    client, db = setup_client
    setup_park(client, db)

    response = get_report(client, today_kst())

    assert response.status_code == 200, response.text
    assert response.json()["date"] == today_kst().isoformat()
    assert saved_reports(db) == []


def test_future_day_is_rejected(setup_client):
    """아직 오지 않은 날은 400이에요."""
    client, db = setup_client
    setup_park(client, db)

    response = get_report(client, today_kst() + timedelta(days=1))

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "report_date_in_future"
    assert saved_reports(db) == []


# ---------- GPT 요약 (진짜 LLM 대신 가짜 함수) ----------
# conftest가 LLM_API_KEY를 비워서 기본은 템플릿이에요. 여기서는 daily_report가 가져간 ask_json만 바꿔 끼워요.


def fake_llm(monkeypatch, summary: str | None, check_points: list[str] | None = None) -> list[str]:
    """ask_json을 정해진 답으로 바꿔요. summary=None이면 실패(None)를 흉내 내요. 받은 자료를 calls에 모아요."""
    calls: list[str] = []

    def fake_ask_json(instructions, data, schema):
        calls.append(data)
        return None if summary is None else schema(summary=summary, check_points=check_points or [])

    monkeypatch.setattr("app.agent.daily_report.ask_json", fake_ask_json)
    return calls


def add_one_pickup(client, db) -> dict:
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 30))  # 잔디광장, 캔 1개 주움
    return ctx


def test_llm_summary_is_saved(setup_client, monkeypatch):
    """GPT가 성공하면 그 문장과 확인할 것을 source=llm으로 저장해요."""
    client, db = setup_client
    add_one_pickup(client, db)
    calls = fake_llm(monkeypatch, "오늘 1번 순찰하며 1개를 주웠어요.", ["잔디광장 주변을 확인해 주세요."])

    response = get_report(client)

    assert response.status_code == 200, response.text
    assert response.json()["summary"] == "오늘 1번 순찰하며 1개를 주웠어요."
    row = saved_reports(db)[0]
    assert row.source == "llm"
    assert row.summary == "오늘 1번 순찰하며 1개를 주웠어요."
    assert row.check_points == ["잔디광장 주변을 확인해 주세요."]
    # 확인할 것은 응답에도 실려 나가요 (앱 화면용)
    assert response.json()["checkPoints"] == ["잔디광장 주변을 확인해 주세요."]
    # GPT에는 그날 집계(stats)를 넘겨요
    assert len(calls) == 1 and '"pickups": 1' in calls[0]


def test_llm_is_not_called_again_when_numbers_match(setup_client, monkeypatch):
    """저장된 보고서의 숫자가 그대로면 GPT를 다시 부르지 않아요 (비용이 한 번만 들어요)."""
    client, db = setup_client
    add_one_pickup(client, db)
    calls = fake_llm(monkeypatch, "오늘 1번 순찰하며 1개를 주웠어요.", ["잔디광장 주변을 확인해 주세요."])

    first = get_report(client).json()
    second = get_report(client).json()

    assert len(calls) == 1
    assert second["summary"] == first["summary"] == "오늘 1번 순찰하며 1개를 주웠어요."
    assert second["checkPoints"] == first["checkPoints"] == ["잔디광장 주변을 확인해 주세요."]


def test_llm_failure_falls_back_to_template(setup_client, monkeypatch):
    """GPT가 실패하면(None) 템플릿 문장으로 저장해요."""
    client, db = setup_client
    add_one_pickup(client, db)
    fake_llm(monkeypatch, None)

    response = get_report(client)

    assert response.status_code == 200, response.text
    assert response.json()["summary"].startswith("오늘은 1번 순찰하며 쓰레기 1개를 주웠어요")
    row = saved_reports(db)[0]
    assert (row.source, row.check_points) == ("template", [])


def test_llm_made_up_number_falls_back_to_template(setup_client, monkeypatch):
    """GPT 문장에 집계에 없는 숫자가 있으면 버리고 템플릿을 써요 (숫자는 코드가 책임져요)."""
    client, db = setup_client
    add_one_pickup(client, db)
    fake_llm(monkeypatch, "오늘 쓰레기 99개를 주웠어요.", ["확인할 것 없음"])

    response = get_report(client)

    assert response.status_code == 200, response.text
    assert "99" not in response.json()["summary"]
    row = saved_reports(db)[0]
    assert (row.source, row.check_points) == ("template", [])


def test_today_never_calls_llm(setup_client, monkeypatch):
    """오늘은 조회할 때마다 숫자가 바뀌어서 GPT를 부르지 않아요."""
    client, db = setup_client
    setup_park(client, db)
    calls = fake_llm(monkeypatch, "부르면 안 되는 문장이에요.")

    assert get_report(client, today_kst()).status_code == 200
    assert calls == []


# ---------- 판단 로그 (agent_runs·agent_steps) ----------
# 새 문장을 만들 때만 실행(run) 하나와 단계 두 개(collect → report)를 남겨요. 조회(오늘·재사용)는 남기지 않아요.


def saved_runs(db) -> list[AgentRun]:
    db.expire_all()
    return list(db.scalars(select(AgentRun).order_by(AgentRun.id)))


def saved_steps(db, run_id: int) -> list[AgentStep]:
    db.expire_all()
    return list(db.scalars(select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)))


def test_new_report_is_logged_as_run(setup_client):
    """지난 날 보고서를 처음 만들면 done 실행 하나와 단계 두 개를 남기고, 보고서가 그 실행을 가리켜요."""
    client, db = setup_client
    ctx = add_one_pickup(client, db)

    assert get_report(client).status_code == 200

    runs = saved_runs(db)
    assert len(runs) == 1
    run = runs[0]
    assert (run.kind, run.trigger, run.status) == ("daily_report", "manual", "done")
    assert run.park_id == ctx["park_id"]
    assert run.robot_id is None  # 일일 보고는 공원 단위예요
    assert run.summary == f"{DAY} 일일 보고를 만들었어요"
    assert run.ended_at is not None

    steps = saved_steps(db, run.id)
    assert [(s.seq, s.step_type) for s in steps] == [(0, "collect"), (1, "report")]
    assert steps[0].title == f"{DAY} 기록을 모았어요"
    assert steps[0].output == {"pickups": 1, "failed": 0, "patrols": 1, "errors": 0}
    assert steps[1].title == "템플릿으로 요약 문장을 만들었어요"
    assert steps[1].output == {"source": "template", "check_points": 0}

    assert saved_reports(db)[0].run_id == run.id


def test_llm_report_step_says_gpt(setup_client, monkeypatch):
    """GPT로 만들면 문장 단계 제목과 결과에 그게 드러나요."""
    client, db = setup_client
    add_one_pickup(client, db)
    fake_llm(monkeypatch, "오늘 1번 순찰하며 1개를 주웠어요.", ["잔디광장 주변을 확인해 주세요."])

    assert get_report(client).status_code == 200

    report_step = saved_steps(db, saved_runs(db)[0].id)[1]
    assert report_step.title == "GPT로 요약 문장을 만들었어요"
    assert report_step.output == {"source": "llm", "check_points": 1}


def test_reused_and_today_reports_are_not_logged(setup_client):
    """저장본을 그대로 쓰거나 오늘 보고를 볼 때는 판단이 없어서 실행을 남기지 않아요."""
    client, db = setup_client
    add_one_pickup(client, db)

    assert get_report(client).status_code == 200  # 새로 만듦 → 실행 1개
    assert get_report(client).status_code == 200  # 재사용
    assert get_report(client, today_kst()).status_code == 200  # 오늘

    assert len(saved_runs(db)) == 1


def test_late_records_log_new_run_and_point_report_to_it(setup_client):
    """늦게 들어온 기록으로 보고서를 다시 만들면 새 실행을 남기고, 보고서는 가장 최근 실행을 가리켜요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    task = add_task(db, ctx, kst(10))
    add_detection(db, ctx, task, kst(10, 30))
    assert get_report(client).status_code == 200

    add_detection(db, ctx, task, kst(11), material="plastic")
    assert get_report(client).status_code == 200

    first, second = saved_runs(db)
    assert first.status == second.status == "done"
    assert saved_reports(db)[0].run_id == second.id
    assert saved_steps(db, second.id)[0].output["pickups"] == 2


def test_report_bug_marks_run_failed(setup_client, monkeypatch):
    """DB 말고 다른 오류(코드 버그 등)는 실행을 failed로 남기고 오류를 그대로 올려요 (500)."""
    client, db = setup_client
    add_one_pickup(client, db)

    def broken_template(stats):
        raise RuntimeError("템플릿 버그")

    monkeypatch.setattr("app.agent.daily_report.template_summary", broken_template)

    with pytest.raises(RuntimeError, match="템플릿 버그"):
        get_report(client)

    run = saved_runs(db)[0]
    assert (run.status, run.summary) == ("failed", "일일 보고를 만들다 실패했어요")
    assert run.ended_at is not None
    # 실패 전에 남긴 집계 단계는 그대로 있어요
    assert [s.step_type for s in saved_steps(db, run.id)] == ["collect"]
    assert saved_reports(db) == []


def test_report_db_error_returns_503_and_marks_run_failed(setup_client, monkeypatch):
    """저장하다 DB 오류가 나면 503이고, 실행은 failed로 남고, 보고서는 저장되지 않아요."""
    client, db = setup_client
    add_one_pickup(client, db)

    def db_down(*args, **kwargs):
        raise OperationalError("COMMIT", {}, Exception("연결이 끊겼어요"))

    monkeypatch.setattr("app.agent.logbook.finish_run", db_down)

    response = get_report(client)

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "report_unavailable"
    run = saved_runs(db)[0]
    assert run.status == "failed"
    assert run.ended_at is not None
    assert saved_reports(db) == []


def test_unresolved_translates_robot_codes():
    """로봇이 보낸 영어 사유·오류 설명은 한글로 바꾸고, 모르는 영어는 화면에 그대로 내보내지 않아요."""
    from app.agent.daily_report import build_unresolved, detail_label, reason_label

    stats = {
        "failed_pickups": [{"time": "11:30:00", "material": "can", "reason": "grasp_failed"}],
        "errors": [{"time": "10:40:00", "code": "device_failure", "detail": "No data: lidar, camera"}],
        "skipped_points": [{"time": "10:20:00", "name": "벤치", "reason": "navigation_failed"}],
    }
    assert build_unresolved(stats) == [
        {"kind": "unpickable", "title": "줍지 못한 쓰레기 1개", "body": "11:30:00 캔 · 집지 못함"},
        {"kind": "robotError", "title": "로봇 오류 1번", "body": "10:40:00 장치 고장 · 신호 없음: 라이다·카메라"},
        {"kind": "missedPoint", "title": "돌지 못한 순찰 지점 1곳", "body": "10:20:00 벤치 · 길을 찾지 못함"},
    ]
    assert reason_label(None) == "사유 없음"
    assert reason_label("사람이 많아요") == "사람이 많아요"
    assert reason_label("something_new") == "사유 미상"
    assert detail_label("Navigation to home failed twice") == "분리수거장 복귀 2번 실패"
    assert detail_label("battery_voltage=10.6") == "배터리 10.6V"
    assert detail_label("No data: ") == "센서 신호 없음"
    assert detail_label("Unexpected stack trace") is None
    assert detail_label("나뭇가지") == "나뭇가지"
