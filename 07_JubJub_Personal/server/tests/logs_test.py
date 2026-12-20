"""판단 로그 API(GET /logs, GET /logs/{run_id})를 검증해요.

실행·단계는 logbook 함수로 직접 만들고, 시작 시각만 정해진 값으로 바꿔서 순서·시각을 확인해요.
"""

from datetime import UTC, datetime

from app.agent import logbook
from app.core.security import create_access_token
from app.models import AgentRun
from tests import patrol_fixtures
from tests.daily_report_test import DAY, add_one_pickup, get_report
from tests.patrol_fixtures import choose, registration

setup_client = patrol_fixtures.setup_client


def make_run(db, park_id: int, *, kind="daily_report", at: datetime, summary: str | None = None, steps=()):
    """실행 하나와 단계들을 만들어요. summary가 None이면 실행 중(running)으로 남겨요."""
    run = logbook.start_run(db, kind=kind, trigger="manual", park_id=park_id)
    for step_type, title in steps:
        logbook.add_step(db, run, step_type=step_type, title=title)
    if summary is not None:
        logbook.finish_run(db, run, summary)
    run.started_at = at
    db.commit()
    return run


def other_manager(client) -> tuple[dict, int]:
    """공원2를 승인받은 다른 관리자의 인증 헤더와 공원 id예요."""
    response = client.post("/auth/register", json=registration(catalog="2", login="admin3"), headers={})
    assert response.status_code == 201, response.text
    user_id = int(response.json()["id"])
    admin, _ = create_access_token(10)
    response = client.post(
        f"/admin/registrations/{user_id}/approve", headers={"Authorization": f"Bearer {admin}"}, json={}
    )
    assert response.status_code == 200, response.text
    token, _ = create_access_token(user_id)
    headers = {"Authorization": f"Bearer {token}"}
    return headers, int(client.get("/park", headers=headers).json()["id"])


def test_list_logs_newest_first_in_app_shape(setup_client):
    client, db = setup_client
    park_id = int(choose(client)["id"])
    report = make_run(
        db,
        park_id,
        at=datetime(2026, 12, 2, 13, 0, tzinfo=UTC),  # 한국 시간 22:00
        summary="2026-12-02 일일 보고를 만들었어요",
        steps=[("collect", "2026-12-02 기록을 모았어요"), ("report", "GPT로 요약 문장을 만들었어요")],
    )
    advisor = make_run(db, park_id, kind="advisor", at=datetime(2026, 12, 3, 0, 30, tzinfo=UTC))  # 09:30, 실행 중

    response = client.get("/logs")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["id"] for item in body] == [str(advisor.id), str(report.id)]
    assert body[0] == {
        "id": str(advisor.id),
        "type": "proposal",
        "time": "09:30",
        "startedAt": "2026-12-03T00:30:00Z",
        "status": "running",
        "title": "운영 개선 제안을 만드는 중이에요",  # 요약이 아직 없어요
        "details": [],
    }
    assert body[1]["type"] == "report"
    assert body[1]["time"] == "22:00"
    assert body[1]["status"] == "done"
    assert body[1]["title"] == "2026-12-02 일일 보고를 만들었어요"
    assert body[1]["details"] == ["2026-12-02 기록을 모았어요", "GPT로 요약 문장을 만들었어요"]


def test_list_logs_filters_by_type_and_limits(setup_client):
    client, db = setup_client
    park_id = int(choose(client)["id"])
    make_run(db, park_id, at=datetime(2026, 12, 1, 13, tzinfo=UTC), summary="첫 보고")
    make_run(db, park_id, at=datetime(2026, 12, 2, 13, tzinfo=UTC), summary="둘째 보고")
    make_run(db, park_id, kind="advisor", at=datetime(2026, 12, 3, 0, tzinfo=UTC), summary="제안 없음")

    reports = client.get("/logs?type=report").json()
    assert [item["title"] for item in reports] == ["둘째 보고", "첫 보고"]

    latest = client.get("/logs?limit=1").json()
    assert [item["title"] for item in latest] == ["제안 없음"]


def test_list_logs_rejects_unknown_type_and_bad_limit(setup_client):
    client, _ = setup_client
    choose(client)

    response = client.get("/logs?type=plan")  # 예전 앱 종류 이름
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "log_type_invalid"

    assert client.get("/logs?limit=0").status_code == 422
    assert client.get("/logs?limit=101").status_code == 422


def test_get_log_returns_steps(setup_client):
    client, db = setup_client
    park_id = int(choose(client)["id"])
    run = logbook.start_run(db, kind="advisor", trigger="manual", park_id=park_id)
    logbook.add_step(db, run, step_type="collect", title="최근 7일 기록을 모았어요")
    logbook.add_step(
        db,
        run,
        step_type="query",
        title="지점 15 기록을 봤어요",
        reason="연속으로 건너뛴 지점이라서요",
        tool="get_point_detail",
        input={"point_id": 15, "days": 7},
        output={"skipped": 3},
    )
    logbook.finish_run(db, run, "제안 1개를 만들었어요")

    response = client.get(f"/logs/{run.id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["id"], body["type"], body["status"]) == (str(run.id), "proposal", "done")
    assert body["details"] == ["최근 7일 기록을 모았어요", "지점 15 기록을 봤어요"]
    steps = body["steps"]
    assert [s["seq"] for s in steps] == [0, 1]
    assert steps[0]["stepType"] == "collect"
    assert (steps[0]["reason"], steps[0]["tool"], steps[0]["input"], steps[0]["output"]) == (None, None, {}, {})
    assert steps[1] == {
        "seq": 1,
        "stepType": "query",
        "title": "지점 15 기록을 봤어요",
        "reason": "연속으로 건너뛴 지점이라서요",
        "tool": "get_point_detail",
        "input": {"point_id": 15, "days": 7},
        "output": {"skipped": 3},
        "createdAt": steps[1]["createdAt"],
    }
    assert steps[1]["createdAt"].endswith("Z")


def test_other_park_logs_are_hidden(setup_client):
    """다른 공원의 실행은 목록에 없고, 상세는 없는 번호와 똑같이 404예요."""
    client, db = setup_client
    choose(client)
    headers, other_park_id = other_manager(client)
    other = make_run(db, other_park_id, at=datetime(2026, 12, 2, 13, tzinfo=UTC), summary="다른 공원 보고")

    assert client.get("/logs").json() == []
    response = client.get(f"/logs/{other.id}")
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "log_not_found"
    # 그 공원 관리자는 볼 수 있어요
    assert client.get(f"/logs/{other.id}", headers=headers).status_code == 200


def test_missing_log_is_404(setup_client):
    client, _ = setup_client
    choose(client)

    response = client.get("/logs/9999")

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "log_not_found"


def test_daily_report_run_shows_up_in_logs(setup_client):
    """지난 날 일일 보고를 처음 열면 그 실행이 판단 로그에 보여요 (서비스끼리 이어지는지)."""
    client, db = setup_client
    add_one_pickup(client, db)
    assert get_report(client).status_code == 200

    body = client.get("/logs").json()

    assert len(body) == 1
    assert body[0]["type"] == "report"
    assert body[0]["title"] == f"{DAY} 일일 보고를 만들었어요"
    assert body[0]["details"] == [f"{DAY} 기록을 모았어요", "템플릿으로 요약 문장을 만들었어요"]
    assert db.get(AgentRun, int(body[0]["id"])).kind == "daily_report"


def test_logs_require_login(setup_client):
    client, _ = setup_client

    response = client.get("/logs", headers={"Authorization": ""})

    assert response.status_code == 401, response.text
