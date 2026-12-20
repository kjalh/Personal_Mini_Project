"""총관리자 공원별 일일 보고, 일일 보고 수동 실행, 에이전트 주기 실행, 일일 보고 비교·알림을 검증해요.

준비는 일일 보고 테스트의 setup_park(공원 승인, 로봇 1대, 경로 저장)를 써요.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.agent.stats import KST, MATERIALS, collect_report, compare_day
from app.core.config import get_settings
from app.core.security import create_access_token
from app.models import AgentRun, DailyReport, Notification, Robot, Route
from app.services import agent_scheduler, reports
from tests import patrol_fixtures
from tests.daily_report_test import DAY, add_detection, add_task, fake_llm, kst, setup_park

setup_client = patrol_fixtures.setup_client
WEEKDAYS = agent_scheduler.WEEKDAYS


def super_admin() -> dict:
    """총관리자 토큰 헤더예요 (JWT 비밀값이 정해진 뒤에 만들어야 해요)."""
    return {"Authorization": f"Bearer {create_access_token(10)[0]}"}


def today() -> datetime:
    return datetime.now(KST)


def runs(db, kind: str) -> list[AgentRun]:
    return list(db.scalars(select(AgentRun).where(AgentRun.kind == kind).order_by(AgentRun.id)))


# ---------- 총관리자 공원별 보고 ----------


def test_super_admin_sees_park_report(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    day = today().date() - timedelta(days=1)
    add_task(db, ctx, kst(10, day=day))

    response = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day}", headers=super_admin())

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["date"], body["patrols"]) == (day.isoformat(), 1)
    # 하위관리자가 보는 보고와 같아요 (저장된 문장을 같이 써요)
    assert client.get(f"/reports/{day}").json() == body
    assert len(runs(db, "daily_report")) == 1


def test_park_report_checks_role_and_park(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    day = today().date()

    manager = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day}")
    assert (manager.status_code, manager.json()["code"]) == (403, "super_admin_required")
    missing = client.get(f"/admin/parks/999/reports?date={day}", headers=super_admin())
    assert (missing.status_code, missing.json()["code"]) == (404, "park_not_found")
    assert client.get(f"/admin/parks/{ctx['park_id']}/reports", headers=super_admin()).status_code == 422
    future = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day + timedelta(days=1)}", headers=super_admin())
    assert (future.status_code, future.json()["code"]) == (400, "report_date_in_future")


# ---------- 수동 실행 ----------


def test_manual_run_makes_today_report_and_remakes(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)

    first = client.post(f"/admin/agent/daily-report?parkId={ctx['park_id']}", headers=super_admin())

    assert first.status_code == 200, first.text
    assert first.json()["date"] == today().date().isoformat()
    saved = db.scalar(select(DailyReport).where(DailyReport.park_id == ctx["park_id"]))
    assert saved.report_date == today().date()

    # 저장돼 있어도 다시 만들어요 (같은 행을 고쳐요)
    again = client.post(f"/admin/agent/daily-report?parkId={ctx['park_id']}", headers=super_admin())
    assert again.status_code == 200
    assert [(r.trigger, r.status) for r in runs(db, "daily_report")] == [("manual", "done"), ("manual", "done")]
    assert len(list(db.scalars(select(DailyReport)))) == 1


def test_manual_run_checks_input(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    url = f"/admin/agent/daily-report?parkId={ctx['park_id']}"

    assert client.post(url).status_code == 403  # 하위관리자
    future = client.post(f"{url}&date={today().date() + timedelta(days=1)}", headers=super_admin())
    assert future.json()["code"] == "report_date_in_future"
    assert client.post("/admin/agent/daily-report?parkId=999", headers=super_admin()).status_code == 404
    assert client.post("/admin/agent/daily-report", headers=super_admin()).status_code == 422


def test_today_view_uses_saved_report_until_numbers_change(setup_client, monkeypatch):
    client, db = setup_client
    ctx = setup_park(client, db)
    reports.make_report(db, ctx["park_id"], today().date(), trigger="schedule")
    saved = db.scalar(select(DailyReport))
    saved.summary = "저장된 오늘 요약이에요"
    db.commit()

    assert client.get(f"/reports/{today().date()}").json()["summary"] == "저장된 오늘 요약이에요"

    # 기록이 더 들어오면 오늘은 조회만으로 다시 만들지 않고 템플릿 문장이에요
    add_task(db, ctx, datetime.now(UTC) - timedelta(minutes=1))
    body = client.get(f"/reports/{today().date()}").json()
    assert body["summary"] != "저장된 오늘 요약이에요"
    assert body["patrols"] == 1
    assert len(runs(db, "daily_report")) == 1


# ---------- 주기 실행 ----------


@pytest.fixture
def scheduler(setup_client, monkeypatch):
    """주기 실행이 테스트 DB를 쓰게 하고, 정한 시각에 run_due_jobs를 부르는 함수를 돌려줘요."""
    _, db = setup_client

    @contextmanager
    def same_session():
        yield db

    def at(hour: int, minute: int = 0, weekday: str | None = None):
        if weekday is not None:
            monkeypatch.setenv("AGENT_ADVISOR_WEEKDAY", weekday)
            get_settings.cache_clear()
        now = today().replace(hour=hour, minute=minute, second=0, microsecond=0)
        agent_scheduler.run_due_jobs(now=now.astimezone(UTC), session_factory=same_session)

    return at


def test_daily_report_runs_once_after_time(setup_client, scheduler):
    client, db = setup_client
    ctx = setup_park(client, db)
    other_day = WEEKDAYS[(today().weekday() + 1) % 7]  # 운영 개선 제안은 오늘이 아니에요
    reports.make_report(db, ctx["park_id"], today().date(), trigger="manual")  # 수동 실행은 세지 않아요

    scheduler(21, 59, other_day)
    assert len(runs(db, "daily_report")) == 1

    scheduler(22, 0)
    scheduler(23, 30)  # 이미 했으면 다시 안 해요

    assert [(r.trigger, r.status) for r in runs(db, "daily_report")] == [("manual", "done"), ("schedule", "done")]
    assert db.scalar(select(DailyReport.report_date)) == today().date()
    assert runs(db, "advisor") == []


def test_advisor_runs_on_weekday_for_robots_with_route(setup_client, scheduler):
    client, db = setup_client
    ctx = setup_park(client, db)
    db.add(Robot(id=2, name="경로 없음", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()
    station_id = db.get(Route, ctx["route_id"]).default_station_id
    db.add(Route(park_id=ctx["park_id"], robot_id=2, default_station_id=station_id, is_active=False))  # 꺼진 경로
    db.commit()
    this_day = WEEKDAYS[today().weekday()]

    scheduler(8, 59, this_day)
    assert runs(db, "advisor") == []

    scheduler(9, 0)
    scheduler(9, 1)

    # 키가 없어서 실패로 남지만 실행은 한 번이에요. 경로 없는 로봇 2는 건너뛰어요
    assert [(r.robot_id, r.trigger, r.status) for r in runs(db, "advisor")] == [(1, "schedule", "failed")]

    scheduler(9, 0, WEEKDAYS[(today().weekday() + 1) % 7])
    assert len(runs(db, "advisor")) == 1


def test_one_failure_does_not_stop_other_jobs(setup_client, scheduler, monkeypatch):
    client, db = setup_client
    setup_park(client, db)

    def broken(*args, **kwargs):
        raise RuntimeError("보고 실패")

    monkeypatch.setattr(reports, "make_report", broken)
    scheduler(22, 0, WEEKDAYS[today().weekday()])

    assert len(runs(db, "advisor")) == 1  # 보고가 실패해도 제안은 돌아요


# ---------- 전날·지난주 비교 ----------


def add_pickups(db, ctx, day, count: int, material: str = "can") -> None:
    """그날 순찰 하나와 주운 쓰레기 count개예요."""
    task = add_task(db, ctx, kst(10, day=day))
    for minute in range(count):
        add_detection(db, ctx, task, kst(10, minute + 1, day=day), material=material)


def test_report_compares_with_yesterday_and_last_week(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_pickups(db, ctx, DAY, 3)
    add_pickups(db, ctx, DAY - timedelta(days=1), 1)
    add_pickups(db, ctx, DAY - timedelta(days=7), 3)

    compare = collect_report(db, ctx["park_id"], DAY)["compare"]

    yesterday, last_week = compare["yesterday"], compare["last_week"]
    assert (yesterday["date"], last_week["date"]) == ("2026-11-29", "2026-11-23")
    assert yesterday["pickups"] == {"before": 1, "diff": 2, "trend": "증가", "rate": 200.0}
    assert yesterday["by_material"]["can"]["trend"] == "증가"
    assert last_week["pickups"] == {"before": 3, "diff": 0, "trend": "같음", "rate": 0.0}
    assert last_week["patrols"]["trend"] == "같음"

    # LLM이 없으면 템플릿 문장에 전날 비교가 들어가요. 저장된 숫자에도 비교가 있어요
    assert "전날보다 2개 더 주웠어요." in client.get(f"/reports/{DAY}").json()["summary"]
    assert db.scalar(select(DailyReport.metrics))["compare"] == compare


def test_change_values():
    today = {"patrols": 1, "pickups": 1, "failed": 0, "errors": [], "by_material": dict.fromkeys(MATERIALS, 0)}
    before = {**today, "patrols": 0, "pickups": 4, "errors": [{}, {}]}

    result = compare_day(today, before, DAY)

    assert result["pickups"] == {"before": 4, "diff": 3, "trend": "감소", "rate": 75.0}
    assert result["patrols"] == {"before": 0, "diff": 1, "trend": "증가", "rate": None}  # 0에서는 비율 없음
    assert result["errors"]["diff"] == 2
    assert result["failed"] == {"before": 0, "diff": 0, "trend": "같음", "rate": None}


def test_no_compare_sentence_when_yesterday_had_no_patrol(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_pickups(db, ctx, DAY, 2)

    assert "전날" not in client.get(f"/reports/{DAY}").json()["summary"]


def test_llm_may_use_compare_numbers(setup_client, monkeypatch):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_pickups(db, ctx, DAY, 3)
    add_pickups(db, ctx, DAY - timedelta(days=1), 1)
    calls = fake_llm(monkeypatch, "전날보다 2개 더 주웠고, 캔이 200% 늘었어요.")

    body = client.get(f"/reports/{DAY}").json()

    assert body["summary"] == "전날보다 2개 더 주웠고, 캔이 200% 늘었어요."  # 비교 숫자는 지어낸 숫자가 아니에요
    assert '"compare"' in calls[0]


# ---------- 일일 보고 알림 ----------


def notifications(db) -> list[Notification]:
    return list(db.scalars(select(Notification).where(Notification.notification_type == "daily_report")))


def test_manual_run_notifies_park_manager(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)

    body = client.post(f"/admin/agent/daily-report?parkId={ctx['park_id']}", headers=super_admin()).json()

    [sent] = notifications(db)
    day = today().date()
    assert (sent.park_id, sent.recipient_role, sent.robot_id) == (ctx["park_id"], "manager", None)
    assert sent.title == f"{day.month}월 {day.day}일 일일 보고"
    assert sent.body == body["summary"]
    # 하위관리자 알림함에서 보여요
    inbox = client.get("/notifications").json()
    assert [n["type"] for n in inbox] == ["daily_report"]


def test_schedule_notifies_but_viewing_does_not(setup_client, scheduler):
    client, db = setup_client
    setup_park(client, db)

    client.get(f"/reports/{today().date() - timedelta(days=1)}")  # 지난 날 조회가 보고를 만들어도 알리지 않아요
    assert notifications(db) == []

    scheduler(22, 0, WEEKDAYS[(today().weekday() + 1) % 7])
    scheduler(22, 30)

    assert len(notifications(db)) == 1


def test_failed_report_sends_no_notification(setup_client, monkeypatch):
    client, db = setup_client
    ctx = setup_park(client, db)

    def broken(stats):
        raise RuntimeError("요약 실패")

    monkeypatch.setattr("app.agent.daily_report.llm_report_text", broken)
    with pytest.raises(RuntimeError):
        reports.make_report(db, ctx["park_id"], today().date(), trigger="schedule", notify=True)
    db.rollback()

    assert notifications(db) == []
