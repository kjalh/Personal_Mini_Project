from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.models import RobotTask, Route
from app.schemas.robot_protocol import RobotMessage
from app.services import robot_protocol
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client


@pytest.fixture(autouse=True)
def clear_buffers():
    from app.services import patrol_path

    patrol_path._buffers.clear()
    yield
    patrol_path._buffers.clear()


def task_for(db, robot, started=None, result=None):
    started = started or datetime.now(UTC) - timedelta(minutes=2)
    task = RobotTask(
        park_id=robot.park_id,
        robot_id=robot.id,
        task_type="patrol",
        route_id=db.scalar(select(Route.id).where(Route.robot_id == robot.id)),
        trigger="request",
        started_at=started,
        ended_at=started + timedelta(seconds=10) if result else None,
        result=result,
    )
    db.add(task)
    db.commit()
    return task


def send(db, robot, kind, data):
    return robot_protocol.process_message(db, robot.id, RobotMessage.model_validate(message(kind, data)))


def status(db, robot, task, x, y=0):
    send(
        db,
        robot,
        "status",
        {
            "state": "working" if task else "idle",
            "patrol_id": task.id if task else None,
            "position": {"x": x, "y": y, "yaw": 0},
            "battery_voltage": 11.4,
        },
    )


@pytest.mark.parametrize("ending", ["completed", "stopped", "aborted", "hello", "error"])
def test_status_path_saved_on_every_termination(setup_client, ending):
    from app.models import PatrolPath

    client, db = setup_client
    robot = prepare(client, db)
    task = task_for(db, robot)
    status(db, robot, None, 100)
    for x in (0, 0.2, 0.5, 1.1):
        status(db, robot, task, x)
    assert db.get(PatrolPath, task.id) is None
    if ending == "hello":
        send(
            db,
            robot,
            "hello",
            {"state": "idle", "position": {"x": 1.1, "y": 0, "yaw": 0}, "battery_voltage": 11.4, "pending_count": 0},
        )
    elif ending == "error":
        send(
            db,
            robot,
            "error",
            {"patrol_id": task.id, "code": "device_failure", "action": "stopped", "position": {"x": 1.1, "y": 0}},
        )
    else:
        data = {"patrol_id": task.id, "result": ending}
        send(db, robot, "patrol_end", data)
        send(db, robot, "patrol_end", data)
    saved = db.get(PatrolPath, task.id)
    assert saved.point_count == 3
    assert [p["x"] for p in saved.points] == [0, 0.5, 1.1]
    assert saved.distance_m == pytest.approx(1.1)
    assert saved.points[0]["lat"] == pytest.approx(37.5)
    assert datetime.fromisoformat(saved.points[0]["t"]).tzinfo is not None
    path = client.get(f"/patrols/{task.id}/path")
    assert path.status_code == 200, path.text
    assert path.json()["points"][0]["latitude"] == pytest.approx(37.5)


def test_failed_commit_preserves_buffer_for_retry(setup_client, monkeypatch):
    from app.models import PatrolPath

    client, db = setup_client
    robot = prepare(client, db)
    task = task_for(db, robot)
    status(db, robot, task, 0)
    status(db, robot, task, 1)
    commit = db.commit
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", lambda: (_ for _ in ()).throw(OperationalError("commit", {}, Exception())))
        with pytest.raises(Exception, match="저장하지 못"):
            send(db, robot, "patrol_end", {"patrol_id": task.id, "result": "completed"})
    assert db.get(PatrolPath, task.id) is None
    send(db, robot, "patrol_end", {"patrol_id": task.id, "result": "completed"})
    assert db.get(PatrolPath, task.id).point_count == 2
    commit()


def test_history_kst_boundary_and_empty_paths(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    day = datetime(2026, 1, 2, 15, tzinfo=UTC)
    before = task_for(db, robot, day - timedelta(microseconds=1), "completed")
    first = task_for(db, robot, day, "completed")
    running = task_for(db, robot, day + timedelta(hours=1))
    missed = task_for(db, robot, day + timedelta(hours=2), "missed")
    task_for(db, robot, day + timedelta(days=1), "completed")
    response = client.get("/patrols?date=2026-01-03")
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [r["id"] for r in rows] == [str(missed.id), str(running.id), str(first.id)]
    assert rows[1]["result"] == "running"
    assert all(not r["hasPath"] and r["distanceM"] == 0 for r in rows)
    assert client.get(f"/patrols/{before.id}/path").json()["points"] == []
    future = client.get("/patrols?date=2999-01-01")
    assert future.status_code == 400
    assert future.json()["code"] == "patrol_date_in_future"
    assert client.get("/patrols/999999/path").status_code == 404


def test_limit_missing_anchors_offline_and_commit_cleanup(setup_client, monkeypatch):
    from app.core.config import get_settings
    from app.models import Park, PatrolPath
    from app.services import patrol_path

    client, db = setup_client
    robot = prepare(client, db)
    task = task_for(db, robot)
    db.get(Park, robot.park_id).anchor_points = []
    db.commit()
    monkeypatch.setattr(get_settings(), "patrol_path_max_points", 2)
    for x in (0, 1, 2, 3):
        status(db, robot, task, x)
    robot_protocol.mark_offline(db, robot.id)
    assert len(patrol_path._buffers[task.id]) == 2
    send(db, robot, "patrol_end", {"patrol_id": task.id, "result": "completed"})
    saved = db.get(PatrolPath, task.id)
    assert saved.point_count == 2 and saved.distance_m == 1
    assert all(p["lat"] is None and p["lng"] is None for p in saved.points)
    assert task.id not in patrol_path._buffers
    assert client.get(f"/patrols/{task.id}/path").json()["points"][0]["latitude"] is None


def test_history_markers_counts_and_park_isolation(setup_client):
    from uuid import uuid4

    from app.core.security import create_access_token
    from app.models import Detection, Park, RobotError

    client, db = setup_client
    robot = prepare(client, db)
    started = datetime(2026, 1, 3, 0, tzinfo=UTC)
    task = task_for(db, robot, started, "completed")
    for result in ("collected", "collected", "failed", None):
        db.add(
            Detection(
                park_id=robot.park_id,
                robot_id=robot.id,
                task_id=task.id,
                client_detection_id=uuid4(),
                confidence=0.9,
                material="plastic",
                slam_x=2,
                slam_y=3,
                lat=37.5,
                lng=127,
                image_path="test.jpg",
                detected_at=started,
                pickup_result=result,
            )
        )
    for code in ("path_blocked", "device_failure"):
        db.add(
            RobotError(
                park_id=robot.park_id,
                robot_id=robot.id,
                task_id=task.id,
                code=code,
                action="stopped",
                slam_x=3,
                slam_y=4,
                lat=37.5,
                lng=127,
                occurred_at=started,
            )
        )
    other_park = Park(user_id=2, catalog_id=2, status="approved", reviewed_by=10, reviewed_at=started)
    db.add(other_park)
    db.flush()
    # A different park's task must not leak, even if it references the same robot.
    foreign = RobotTask(
        park_id=other_park.id,
        robot_id=robot.id,
        route_id=task.route_id,
        task_type="patrol",
        trigger="request",
        started_at=started,
    )
    db.add(foreign)
    db.commit()
    rows = client.get("/patrols?date=2026-01-03").json()
    assert len(rows) == 1
    assert (rows[0]["pickups"], rows[0]["failed"], rows[0]["errors"]) == (2, 1, 2)
    path = client.get(f"/patrols/{task.id}/path").json()
    assert len(path["detections"]) == 4 and len(path["errors"]) == 2
    assert path["detections"][0]["x"] == 2
    assert path["errors"][0]["latitude"] == 37.5
    assert client.get(f"/patrols/{foreign.id}/path").status_code == 404
    token, _ = create_access_token(2)
    client.headers["Authorization"] = f"Bearer {token}"
    assert client.get(f"/patrols/{task.id}/path").json()["code"] == "patrol_not_found"
