"""운영 개선 제안 API를 검증해요: 목록, 제안 받기(연속 실행 제한·뒤에서 실행), 적용, 무시, 경로 저장 시 만료.

준비는 일일 보고 테스트의 setup_park(로봇 1대, 지점 잔디광장·벤치, 평일 10:00 시간표)를 써요.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.agent import logbook
from app.core.config import get_settings
from app.core.security import create_access_token
from app.models import AgentProposal, AgentRun, PatrolPoint, Robot, Route, RoutePoint
from app.models.patrol import Park
from app.services import proposals
from tests import patrol_fixtures
from tests.advisor_test import FakeLLM, add_proposal, tool_call
from tests.daily_report_test import setup_park
from tests.patrol_fixtures import config

setup_client = patrol_fixtures.setup_client
NOW = datetime.now(UTC)


def super_admin() -> dict:
    """총관리자 토큰 헤더예요 (JWT 비밀값이 정해진 뒤에 만들어야 해요)."""
    return {"Authorization": f"Bearer {create_access_token(10)[0]}"}


def ready(client, db) -> dict:
    ctx = setup_park(client, db)
    ctx["grass"], ctx["bench"] = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    return ctx


def route_order(db, robot_id=1) -> list[str]:
    route = db.scalar(select(Route).where(Route.robot_id == robot_id, Route.is_active.is_(True)))
    return list(
        db.scalars(
            select(PatrolPoint.name)
            .join(RoutePoint, RoutePoint.point_id == PatrolPoint.id)
            .where(RoutePoint.route_id == route.id)
            .order_by(RoutePoint.seq)
        )
    )


def status_of(db, proposal) -> str:
    db.refresh(proposal)
    return proposal.status


# ---------- 목록 ----------


def test_list_newest_first_with_status_filter(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=NOW))
    db.commit()
    old = add_proposal(db, ctx, NOW - timedelta(days=2), status="dismissed", dismiss_reason="공사 중이에요")
    new = add_proposal(db, ctx, NOW - timedelta(hours=1), kind="add_schedule", change={"run_at": "14:00"})
    add_proposal(db, ctx, NOW, robot_id=2)  # 다른 로봇

    body = client.get("/robots/1/proposals").json()
    assert [p["id"] for p in body] == [str(new.id), str(old.id)]
    assert body[1] | {"createdAt": None} == {
        "id": str(old.id),
        "robotId": "1",
        "runId": str(old.run_id),
        "kind": "check_point",
        "title": "제안",
        "summary": "요약",
        "reason": "이유",
        "evidence": [{"tool": "get_point_detail"}],
        "change": {"point_id": 1},
        "status": "dismissed",
        "dismissReason": "공사 중이에요",
        "createdAt": None,
        "decidedAt": None,
    }

    pending = client.get("/robots/1/proposals?status=pending").json()
    assert [p["id"] for p in pending] == [str(new.id)]
    assert client.get("/robots/1/proposals?limit=1").json()[0]["id"] == str(new.id)
    assert client.get("/robots/1/proposals?status=wrong").status_code == 422


def test_list_checks_robot_access(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    add_proposal(db, ctx, NOW)
    db.add(Robot(id=3, name="미배정", serial_no="robot-3"))
    db.commit()

    missing = client.get("/robots/99/proposals")
    assert (missing.status_code, missing.json()["code"]) == (404, "robot_not_found")
    assert client.get("/robots/3/proposals").status_code == 404  # 내 공원 로봇이 아니에요

    # 총관리자는 공원에 배정된 로봇이면 볼 수 있어요
    assert len(client.get("/robots/1/proposals", headers=super_admin()).json()) == 1
    assert client.get("/robots/3/proposals", headers=super_admin()).status_code == 404


def test_list_hides_proposals_made_in_other_park(setup_client):
    """로봇이 다른 공원에서 옮겨 왔으면 그 공원에서 만든 제안은 보이지 않아요."""
    client, db = setup_client
    ctx = ready(client, db)
    other_park = Park(user_id=2, catalog_id=2)
    db.add(other_park)
    db.commit()
    mine = add_proposal(db, ctx, NOW)
    add_proposal(db, {"park_id": other_park.id}, NOW)

    assert [p["id"] for p in client.get("/robots/1/proposals").json()] == [str(mine.id)]


# ---------- 제안 받기 ----------


@pytest.fixture
def background_db(setup_client, monkeypatch):
    """뒤에서 도는 실행도 테스트 DB를 쓰게 해요 (원래는 새 세션을 열어요)."""
    _, db = setup_client

    @contextmanager
    def same_session():
        yield db

    monkeypatch.setattr(proposals, "SessionLocal", same_session)
    return db


def test_generate_runs_advisor_in_background(setup_client, background_db, monkeypatch):
    client, db = setup_client
    ctx = ready(client, db)
    fake = FakeLLM(
        monkeypatch,
        [
            tool_call(
                "create_proposal",
                why="벤치를 자주 건너뛰어요",
                kind="check_point",
                title="벤치를 확인해 주세요",
                summary="벤치 앞 길을 봐 주세요",
                reason="건너뛴 기록이 있어요",
                evidence=[{"tool": "basics", "key": "point_stats"}],
                change={"point_id": ctx["bench"]},
            )
        ],
        [tool_call("finish", why="마무리해요", summary="벤치 확인 제안 1건을 냈어요")],
    )

    response = client.post("/robots/1/proposals/generate")

    assert response.status_code == 202, response.text
    run_id = response.json()["runId"]
    assert response.json()["status"] == "running"
    assert fake.turns == []  # 응답 뒤에 끝까지 돌았어요
    run = db.get(AgentRun, int(run_id))
    assert (run.kind, run.trigger, run.status, run.summary) == (
        "advisor",
        "manual",
        "done",
        "벤치 확인 제안 1건을 냈어요",
    )
    listed = client.get("/robots/1/proposals").json()
    assert [(p["runId"], p["status"], p["change"]) for p in listed] == [(run_id, "pending", {"point_id": ctx["bench"]})]
    assert client.get(f"/logs/{run_id}").json()["status"] == "done"


def test_generate_without_llm_leaves_failed_run(setup_client, background_db):
    client, db = setup_client
    ready(client, db)

    response = client.post("/robots/1/proposals/generate")

    assert response.status_code == 202
    run = db.get(AgentRun, int(response.json()["runId"]))
    assert (run.status, run.summary) == ("failed", "LLM을 쓸 수 없어서 제안을 만들지 못했어요")


def test_generate_limits_repeated_runs(setup_client, background_db, monkeypatch):
    client, db = setup_client
    ctx = ready(client, db)
    run = logbook.start_run(db, kind="advisor", trigger="manual", park_id=ctx["park_id"], robot_id=1)

    def generate():
        return client.post("/robots/1/proposals/generate")

    running = generate()
    assert (running.status_code, running.json()["code"]) == (409, "advisor_running")

    run.started_at = NOW - timedelta(minutes=31)  # 30분 넘게 running이면 멈춰 남은 실행이에요
    db.commit()
    assert generate().status_code == 202  # (키가 없어 바로 failed로 끝나요)

    # 실패한 실행은 간격 제한에 세지 않아요
    assert generate().status_code == 202

    logbook.finish_run(db, run, "끝")
    run.started_at = NOW - timedelta(minutes=5)
    db.commit()
    too_soon = generate()
    assert (too_soon.status_code, too_soon.json()["code"]) == (429, "advisor_too_soon")
    assert "10분" in too_soon.json()["message"]

    monkeypatch.setenv("ADVISOR_MIN_INTERVAL_MINUTES", "0")
    get_settings.cache_clear()
    assert generate().status_code == 202


def test_generate_by_super_admin_and_other_robot(setup_client, background_db):
    client, db = setup_client
    ready(client, db)

    assert client.post("/robots/1/proposals/generate", headers=super_admin()).status_code == 202
    assert client.post("/robots/99/proposals/generate").status_code == 404


# ---------- 적용 ----------


def apply(client, proposal, **kwargs):
    return client.post(f"/proposals/{proposal.id}/apply", **kwargs)


def test_apply_check_point_keeps_route(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    proposal = add_proposal(db, ctx, NOW, change={"point_id": ctx["bench"]})

    response = apply(client, proposal)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "applied"
    assert response.json()["decidedAt"] is not None
    db.refresh(proposal)
    assert proposal.decided_by == 1
    assert route_order(db) == ["잔디광장", "벤치"]

    again = apply(client, proposal)
    assert (again.status_code, again.json()["code"]) == (409, "proposal_not_pending")


def test_apply_reorder_saves_route_and_expires_point_proposals(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    proposal = add_proposal(db, ctx, NOW, kind="reorder_points", change={"order": [ctx["bench"], ctx["grass"]]})
    check = add_proposal(db, ctx, NOW, change={"point_id": ctx["grass"]})
    schedule = add_proposal(db, ctx, NOW, kind="add_schedule", change={"run_at": "14:00", "repeat": "weekends"})

    response = apply(client, proposal)

    assert response.status_code == 200, response.text
    assert route_order(db) == ["벤치", "잔디광장"]
    assert status_of(db, proposal) == "applied"
    assert status_of(db, check) == "expired"  # 지점 id가 바뀌어 못 써요
    assert status_of(db, schedule) == "pending"  # 시간표 제안은 그대로예요


def test_apply_reorder_rejects_outdated_order(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    other = add_proposal(db, ctx, NOW, kind="reorder_points", change={"order": [ctx["bench"], 999]})
    same = add_proposal(db, ctx, NOW, kind="reorder_points", change={"order": [ctx["grass"], ctx["bench"]]})

    for proposal in (other, same):
        response = apply(client, proposal)
        assert (response.status_code, response.json()["code"]) == (409, "proposal_outdated")
        assert status_of(db, proposal) == "expired"  # 409여도 만료는 저장돼요
    assert route_order(db) == ["잔디광장", "벤치"]


def test_apply_schedule_adds_slot(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    proposal = add_proposal(db, ctx, NOW, kind="add_schedule", change={"run_at": "14:00", "repeat": "weekends"})

    response = apply(client, proposal)

    assert response.status_code == 200, response.text
    slots = [(s["time"], s["label"], s["on"], s["repeat"]) for s in client.get("/schedules?robotId=1").json()]
    assert slots == [("10:00", "오전 순찰", True, "weekdays"), ("14:00", "제안 순찰", True, "weekends")]


def test_apply_schedule_rejects_conflict(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    proposal = add_proposal(db, ctx, NOW, kind="add_schedule", change={"run_at": "10:00", "repeat": "daily"})

    response = apply(client, proposal)

    assert (response.status_code, response.json()["code"]) == (409, "proposal_outdated")
    assert status_of(db, proposal) == "expired"
    assert len(client.get("/schedules?robotId=1").json()) == 1


def test_apply_only_by_manager_of_park(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    proposal = add_proposal(db, ctx, NOW, change={"point_id": ctx["bench"]})

    assert apply(client, proposal, headers=super_admin()).status_code == 403
    missing = client.post("/proposals/999/apply")
    assert (missing.status_code, missing.json()["code"]) == (404, "proposal_not_found")
    assert status_of(db, proposal) == "pending"


# ---------- 무시 ----------


def test_dismiss_with_and_without_reason(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    first = add_proposal(db, ctx, NOW)
    second = add_proposal(db, ctx, NOW)

    response = client.post(f"/proposals/{first.id}/dismiss", json={"reason": " 공사 중이라 그대로 둘게요 "})
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["dismissReason"]) == ("dismissed", "공사 중이라 그대로 둘게요")

    response = client.post(f"/proposals/{second.id}/dismiss")
    assert (response.status_code, response.json()["dismissReason"]) == (200, None)
    db.refresh(second)
    assert second.decided_by == 1

    assert client.post(f"/proposals/{first.id}/dismiss").status_code == 409
    assert client.post(f"/proposals/{first.id}/apply").status_code == 409
    long = add_proposal(db, ctx, NOW)
    assert client.post(f"/proposals/{long.id}/dismiss", json={"reason": "가" * 101}).status_code == 422


# ---------- 경로 저장 시 만료 ----------


def test_saving_route_expires_point_proposals_of_that_robot(setup_client):
    client, db = setup_client
    ctx = ready(client, db)
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=NOW))
    db.commit()
    check = add_proposal(db, ctx, NOW)
    reorder = add_proposal(db, ctx, NOW, kind="reorder_points", change={"order": [2, 1]})
    schedule = add_proposal(db, ctx, NOW, kind="add_schedule", change={"run_at": "14:00", "repeat": "weekends"})
    dismissed = add_proposal(db, ctx, NOW, status="dismissed")
    other_robot = add_proposal(db, ctx, NOW, robot_id=2)

    assert client.put("/route?robotId=1", json=config()).status_code == 200

    assert [status_of(db, p) for p in (check, reorder, schedule, dismissed, other_robot)] == [
        "expired",
        "expired",
        "pending",
        "dismissed",
        "pending",
    ]
    assert db.scalar(select(AgentProposal.decided_at).where(AgentProposal.id == check.id)) is not None
