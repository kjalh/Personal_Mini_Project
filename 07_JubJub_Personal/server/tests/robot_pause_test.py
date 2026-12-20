"""순찰 중지 후 재개·분리수거장 복귀·위치 초기화를 검증해요."""

from concurrent.futures import ThreadPoolExecutor

from app.models import Robot, RobotTask
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client
HEADERS = {"Authorization": "Bearer robot-test-token"}


def hello(ws, state="idle", patrol_id=None):
    data = {"state": state, "patrol_id": patrol_id, "position": {"x": 0, "y": 0, "yaw": 0}}
    ws.send_json(message("hello", {**data, "battery_voltage": 11, "pending_count": 0}))
    assert ws.receive_json()["data"]["result"] == "ok"


def command(client, ws, executor, path, result="accepted", reason=None):
    """API를 부르고 로봇 쪽에서 명령을 받아 ack로 답해요."""
    future = executor.submit(client.post, path)
    sent = ws.receive_json()
    reply = message("ack", {"result": result, **({"reason": reason} if reason else {})})
    reply["request_id"] = sent["message_id"]
    ws.send_json(reply)
    return sent, future.result(timeout=10)


def paused_patrol(client, db, ws, executor, robot):
    hello(ws)
    start, response = command(client, ws, executor, f"/robots/{robot.id}/patrol/start")
    assert response.status_code == 200, response.text
    stop, response = command(client, ws, executor, f"/robots/{robot.id}/patrol/stop")
    assert stop["type"] == "patrol_stop"
    assert response.json()["accepted"] is True
    db.expire_all()
    assert db.get(Robot, robot.id).status == "paused"
    return start["data"]["patrol_id"]


def test_resume_continues_paused_patrol(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        with ThreadPoolExecutor() as executor:
            patrol_id = paused_patrol(client, db, ws, executor, robot)
            sent, response = command(client, ws, executor, f"/robots/{robot.id}/patrol/resume")
        db.expire_all()
        assert db.get(Robot, robot.id).status == "working"
    assert sent["type"] == "patrol_resume"
    assert sent["data"] == {"patrol_id": patrol_id}
    assert response.json() == {"taskId": str(patrol_id), "accepted": True, "reason": None}
    assert db.get(RobotTask, patrol_id).ended_at is None


def test_return_waits_for_patrol_end(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        with ThreadPoolExecutor() as executor:
            patrol_id = paused_patrol(client, db, ws, executor, robot)
            sent, response = command(client, ws, executor, f"/robots/{robot.id}/patrol/return")
        assert sent["type"] == "patrol_return"
        assert response.json()["accepted"] is True
        db.expire_all()
        assert db.get(Robot, robot.id).status == "returning"
        assert db.get(RobotTask, patrol_id).result is None
        ws.send_json(message("patrol_end", {"patrol_id": patrol_id, "result": "stopped"}))
        assert ws.receive_json()["data"]["result"] == "ok"
    db.expire_all()
    assert db.get(RobotTask, patrol_id).result == "stopped"


def test_resume_and_return_need_paused_robot(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        hello(ws)
        with ThreadPoolExecutor() as executor:
            command(client, ws, executor, f"/robots/{robot.id}/patrol/start")
        for path in ("resume", "return"):
            response = client.post(f"/robots/{robot.id}/patrol/{path}")
            assert response.status_code == 409
            assert response.json()["code"] == "robot_not_paused"
        response = client.post(f"/robots/{robot.id}/pose/reset")
        assert response.status_code == 409
        assert response.json()["code"] == "robot_moving"


def test_pose_reset_closes_paused_patrol_as_stopped(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        with ThreadPoolExecutor() as executor:
            patrol_id = paused_patrol(client, db, ws, executor, robot)
            sent, response = command(client, ws, executor, f"/robots/{robot.id}/pose/reset")
        db.expire_all()
        assert db.get(Robot, robot.id).status == "idle"
    assert sent["type"] == "pose_reset"
    position = sent["data"]["position"]
    assert set(position) == {"x", "y", "yaw"} and position["yaw"] == 0.0
    assert response.json() == {"taskId": str(patrol_id), "accepted": True, "reason": None}
    db.expire_all()
    assert db.get(RobotTask, patrol_id).result == "stopped"


def test_rejected_pose_reset_changes_nothing(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        with ThreadPoolExecutor() as executor:
            patrol_id = paused_patrol(client, db, ws, executor, robot)
            _, response = command(
                client, ws, executor, f"/robots/{robot.id}/pose/reset", "rejected", "localization_failed"
            )
        db.expire_all()
        assert db.get(Robot, robot.id).status == "paused"
    assert response.json() == {"taskId": None, "accepted": False, "reason": "localization_failed"}
    assert db.get(RobotTask, patrol_id).ended_at is None


def test_pose_reset_needs_connected_robot(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    response = client.post(f"/robots/{robot.id}/pose/reset")
    assert response.status_code == 409
    assert response.json()["code"] == "robot_disconnected"


def test_paused_status_requires_patrol_id(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), **HEADERS}) as ws:
        data = {"state": "paused", "position": {"x": 0, "y": 0, "yaw": 0}, "battery_voltage": 11, "pending_count": 0}
        ws.send_json(message("hello", data))
        assert ws.receive_json()["code"] == "robot_message_invalid"
