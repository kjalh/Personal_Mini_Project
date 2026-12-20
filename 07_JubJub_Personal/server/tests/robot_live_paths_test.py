"""순찰 중 지나갈 경로(patrol_route)·지나간 경로(patrol_trail) 수신과 live-path 조회를 검증해요."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import get_settings
from app.models import Park
from app.services import robot_live_paths
from tests import patrol_fixtures
from tests.patrol_path_test import task_for
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client
HEADERS_TOKEN = "Bearer robot-test-token"


@pytest.fixture(autouse=True)
def clear_paths():
    robot_live_paths._latest.clear()
    yield
    robot_live_paths._latest.clear()


def connect(client, robot):
    return client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), "Authorization": HEADERS_TOKEN})


def hello(ws):
    ws.send_json(
        message(
            "hello",
            {"state": "idle", "position": {"x": 0, "y": 0, "yaw": 0}, "battery_voltage": 11.4, "pending_count": 0},
        )
    )
    assert ws.receive_json()["data"]["result"] == "ok"


def path(kind, patrol_id, points, occurred_at=None):
    body = message(kind, {"patrol_id": patrol_id, "points": [{"x": x, "y": y} for x, y in points]})
    if occurred_at is not None:
        body["occurred_at"] = occurred_at.isoformat()
    return body


def sync(ws, task):
    """경로 메시지에는 답이 없어서, 답이 오는 메시지로 앞선 메시지 처리가 끝났는지 맞춰요."""
    ws.send_json(message("point_arrived", {"patrol_id": task.id, "seq": 0, "result": "arrived"}))
    assert ws.receive_json()["data"]["result"] == "ok"


def test_route_and_trail_are_served_with_coordinates(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        ws.send_json(path("patrol_route", task.id, [(0, 0), (0, 111.195), (0, 0)]))
        ws.send_json(path("patrol_trail", task.id, [(0, 0), (0, 0.2)]))
        sync(ws, task)
        response = client.get(f"/robots/{robot.id}/live-path")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["taskId"] == str(task.id)
        assert [p["y"] for p in body["route"]] == [0, 111.195, 0]
        assert body["route"][1]["latitude"] == pytest.approx(37.501)
        assert body["route"][1]["longitude"] == pytest.approx(127.0)
        assert len(body["trail"]) == 2

        # 늦게 도착한 옛 경로는 최신 경로를 덮지 않고, 새 경로는 통째로 바꿔요.
        old = datetime.now(UTC) - timedelta(minutes=1)
        ws.send_json(path("patrol_trail", task.id, [(9, 9)], occurred_at=old))
        ws.send_json(path("patrol_trail", task.id, [(0, 0), (0, 0.2), (0, 0.4)]))
        sync(ws, task)
        assert [p["y"] for p in client.get(f"/robots/{robot.id}/live-path").json()["trail"]] == [0, 0.2, 0.4]


def test_finished_or_foreign_patrol_paths_are_ignored(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    finished = task_for(db, robot, result="completed")
    with connect(client, robot) as ws:
        hello(ws)
        ws.send_json(path("patrol_route", finished.id, [(0, 0), (1, 1)]))
        ws.send_json(path("patrol_route", 999999, [(0, 0), (1, 1)]))
        # 응답 없는 경로가 처리된 뒤 같은 테스트 DB 세션을 사용해요.
        hello(ws)
        task = task_for(db, robot)
        sync(ws, task)
        assert robot_live_paths._latest == {}
        body = client.get(f"/robots/{robot.id}/live-path").json()
        assert body == {"taskId": str(task.id), "route": [], "trail": [], "plan": []}


def test_no_active_patrol_returns_empty(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    response = client.get(f"/robots/{robot.id}/live-path")
    assert response.status_code == 200, response.text
    assert response.json() == {"taskId": None, "route": [], "trail": [], "plan": []}


def test_invalid_path_messages_answer_robot_message_invalid(setup_client, monkeypatch):
    client, db = setup_client
    robot = prepare(client, db)
    monkeypatch.setattr(get_settings(), "robot_live_path_max_points", 3)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        bad = message("patrol_trail", {"patrol_id": task.id, "points": [{"x": "far", "y": 0}]})
        ws.send_json(bad)
        assert ws.receive_json()["code"] == "robot_message_invalid"
        ws.send_json(path("patrol_trail", task.id, [(0, 0)] * 4))
        assert ws.receive_json()["code"] == "robot_message_invalid"
        # 연결은 그대로 유지돼요.
        sync(ws, task)


def test_missing_anchors_keep_map_coordinates(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    task = task_for(db, robot)
    db.get(Park, robot.park_id).anchor_points = []
    db.commit()
    robot_live_paths._latest[robot.id] = {"patrol_id": task.id, "route": [(1.0, 2.0)]}
    body = client.get(f"/robots/{robot.id}/live-path").json()
    assert body["route"] == [{"x": 1.0, "y": 2.0, "latitude": None, "longitude": None}]
    assert body["trail"] == []


def test_live_stream_receives_replanned_route_immediately(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        with client.websocket_connect(f"/ws/robots/{robot.id}/live-path") as stream:
            stream.send_json({"token": client.headers["Authorization"][7:]})
            assert stream.receive_json()["route"] == []
            ws.send_json(path("patrol_route", task.id, [(0, 0), (1, 2)]))
            assert stream.receive_json()["route"][-1]["x"] == 1
            ws.send_json(path("patrol_route", task.id, [(0, 0), (3, 4)]))
            assert stream.receive_json()["route"][-1]["x"] == 3
            ws.send_json(path("patrol_trail", task.id, [(0, 0), (0.2, 0)]))
            assert stream.receive_json()["trail"][-1]["x"] == 0.2
        with client.websocket_connect(f"/ws/robots/{robot.id}/live-path") as stream:
            stream.send_json({"token": client.headers["Authorization"][7:]})
            assert stream.receive_json()["route"][-1]["x"] == 3
            ws.send_json(message("patrol_end", {"patrol_id": task.id, "result": "completed"}))
            assert ws.receive_json()["data"]["result"] == "ok"
            assert stream.receive_json() == {"taskId": None, "route": [], "trail": [], "plan": []}


def test_live_stream_rejects_invalid_token(setup_client):
    from starlette.websockets import WebSocketDisconnect

    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect(f"/ws/robots/{robot.id}/live-path") as stream:
        stream.send_json({"token": "invalid"})
        with pytest.raises(WebSocketDisconnect) as error:
            stream.receive_json()
        assert error.value.code == 4401


def test_live_stream_rejects_foreign_park(setup_client):
    from starlette.websockets import WebSocketDisconnect

    from app.core.security import create_access_token

    client, db = setup_client
    robot = prepare(client, db)
    token, _ = create_access_token(2)
    with client.websocket_connect(f"/ws/robots/{robot.id}/live-path") as stream:
        stream.send_json({"token": token})
        with pytest.raises(WebSocketDisconnect) as error:
            stream.receive_json()
        assert error.value.code == 4403


def test_live_stream_closes_malformed_auth(setup_client):
    from starlette.websockets import WebSocketDisconnect

    client, _ = setup_client
    with client.websocket_connect("/ws/robots/1/live-path") as stream:
        stream.send_text("invalid json")
        with pytest.raises(WebSocketDisconnect) as error:
            stream.receive_json()
        assert error.value.code == 4401


def test_notifications_are_coalesced_scoped_and_cleaned_up():
    from app.services.live_path_stream import LivePathStream

    stream = LivePathStream()
    with stream.subscribe(1) as first, stream.subscribe(2) as second:
        for _ in range(100):
            stream.publish(1)
        assert first.is_set()
        assert not second.is_set()
        first.clear()
        assert not first.is_set()
    assert stream.listeners == {}


def test_nav2_plan_is_independent_from_patrol_route_and_clears(setup_client):
    from types import SimpleNamespace

    client, db = setup_client
    robot = prepare(client, db)
    with connect(client, robot) as ws:
        hello(ws)
        # 수신 스레드가 같은 테스트 세션을 만료시키기 전에 ID를 복사해요.
        task = SimpleNamespace(id=task_for(db, robot).id)
        ws.send_json(path("patrol_route", task.id, [(0, 0), (90, 90)]))
        ws.send_json(path("patrol_plan", task.id, [(0, 0), (0, 111.195)]))
        sync(ws, task)
        body = client.get(f"/robots/{robot.id}/live-path").json()
        assert body["route"][-1]["x"] == 90
        assert body["plan"][-1]["latitude"] == pytest.approx(37.501)
        ws.send_json(path("patrol_plan", task.id, [(3, 4), (5, 6)]))
        ws.send_json(path("patrol_plan", task.id, [(99, 99)], datetime.now(UTC) - timedelta(minutes=1)))
        sync(ws, task)
        body = client.get(f"/robots/{robot.id}/live-path").json()
        assert [p["x"] for p in body["plan"]] == [3, 5]
        ws.send_json(path("patrol_plan", task.id, []))
        sync(ws, task)
        body = client.get(f"/robots/{robot.id}/live-path").json()
        assert body["plan"] == []
        assert body["route"][-1]["x"] == 90


def test_stream_pushes_nav2_plan_updates(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        with client.websocket_connect(f"/ws/robots/{robot.id}/live-path") as stream:
            stream.send_json({"token": client.headers["Authorization"][7:]})
            assert stream.receive_json().get("plan", []) == []
            ws.send_json(path("patrol_plan", task.id, [(0, 0), (1, 2)]))
            assert stream.receive_json()["plan"][-1]["x"] == 1


def test_func_jubjub_plan_message_matches_server_contract():
    import importlib.util
    import json
    from pathlib import Path

    from app.schemas.robot_protocol import RobotMessage

    source = Path(__file__).resolve().parents[2] / "members/lee-heeseung/test/2026-12-07/func_jubjub/server.py"
    spec = importlib.util.spec_from_file_location("func_jubjub_transport", source)
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    robot = transport.Server("ws://unused", 1, "unused")
    robot.path("patrol_plan", 7, [(0, 0), (1.6, 0.8)])
    body = RobotMessage.model_validate(json.loads(robot.paths["patrol_plan"]))
    assert body.type == "patrol_plan"
    assert body.payload().patrol_id == 7
    assert [(p.x, p.y) for p in body.payload().points] == [(0, 0), (1.6, 0.8)]
    assert robot.pending == {}
