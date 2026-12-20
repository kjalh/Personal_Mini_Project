import asyncio
from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy import select

from app.models import Notification, RobotTask, Route
from app.schemas.robot_protocol import RobotMessage
from app.services import robot_protocol
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client


def test_return_end_and_disconnect_notify_once(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    route = db.scalar(select(Route).where(Route.robot_id == robot.id))
    task = RobotTask(
        park_id=robot.park_id,
        robot_id=robot.id,
        task_type="patrol",
        route_id=route.id,
        trigger="request",
        started_at=datetime.now(UTC),
    )
    db.add(task)
    robot.status = "working"
    db.commit()
    status = {
        "state": "returning",
        "patrol_id": task.id,
        "position": {"x": 0, "y": 0, "yaw": 0},
        "battery_voltage": 11.4,
    }
    for _ in range(2):
        robot_protocol.process_message(db, robot.id, RobotMessage.model_validate(message("status", status)))
    end = RobotMessage.model_validate(message("patrol_end", {"patrol_id": task.id, "result": "stopped"}))
    robot_protocol.process_message(db, robot.id, end)
    robot_protocol.process_message(db, robot.id, end)
    robot_protocol.mark_offline(db, robot.id)
    robot_protocol.mark_offline(db, robot.id)
    types = list(db.scalars(select(Notification.notification_type)))
    assert types.count("patrol_returning") == 1
    assert types.count("patrol_stopped") == 1
    assert types.count("robot_offline") == 1


def test_push_worker_retries_after_failure_and_can_stop(monkeypatch):
    from app.services import notification_worker

    calls = []

    def dispatch(**kwargs):
        calls.append(kwargs["limit"])
        if len(calls) == 1:
            raise RuntimeError("temporary failure")

    async def sleep(seconds):
        assert seconds == 5
        if len(calls) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(notification_worker, "dispatch_pending_pushes", dispatch)
    monkeypatch.setattr(notification_worker.asyncio, "sleep", sleep)

    async def run():
        with suppress(asyncio.CancelledError):
            await notification_worker.push_loop()

    asyncio.run(run())
    assert calls == [50, 50]


def test_failed_pickup_and_error_notify_in_korean(setup_client, monkeypatch):
    import base64
    from io import BytesIO
    from uuid import uuid4

    from PIL import Image

    from app.services import photo_storage

    class Store:
        def put(self, key, image, content_type):
            pass

    monkeypatch.setattr(photo_storage, "get_photo_storage", lambda: Store())
    client, db = setup_client
    robot = prepare(client, db)
    route = db.scalar(select(Route).where(Route.robot_id == robot.id))
    task = RobotTask(
        park_id=robot.park_id,
        robot_id=robot.id,
        task_type="patrol",
        route_id=route.id,
        trigger="request",
        started_at=datetime.now(UTC),
    )
    db.add(task)
    robot.status = "working"
    db.commit()
    buffer = BytesIO()
    Image.new("RGB", (2, 2)).save(buffer, format="JPEG")
    found = {"material": "can", "confidence": 0.9, "position": {"x": 0, "y": 0}}
    image = base64.b64encode(buffer.getvalue()).decode()

    def send(kind, data):
        robot_protocol.process_message(db, robot.id, RobotMessage.model_validate(message(kind, data)))

    failed, collected = str(uuid4()), str(uuid4())
    for detection_id in (failed, collected):
        send("detection", {"detection_id": detection_id, "patrol_id": task.id, **found, "image": image})
    pick = {"detection_id": failed, "patrol_id": task.id, "result": "failed", "reason": "grasp_failed"}
    send("pick_result", pick)
    send("pick_result", pick)  # 같은 결과를 다른 메시지로 다시 보내도 알림은 한 번만
    send("pick_result", {"detection_id": collected, "patrol_id": task.id, "result": "collected"})
    send(
        "error",
        {
            "code": "device_failure",
            "patrol_id": task.id,
            "action": "stopped",
            "position": {"x": 0, "y": 0},
            "detail": "No data: lidar, camera",
        },
    )

    rows = {n.notification_type: n for n in db.scalars(select(Notification))}
    assert [n.notification_type for n in db.scalars(select(Notification))].count("unpickable") == 1
    assert rows["unpickable"].title == "쓰레기를 줍지 못했어요"
    assert rows["unpickable"].body == "캔 · 집지 못함"
    assert rows["unpickable"].lat is not None
    assert rows["robot_error"].body == "장치 고장 · 신호 없음: 라이다·카메라"


def test_low_battery_and_skipped_point_notify(setup_client):
    from app.models import PatrolPoint, RoutePoint

    client, db = setup_client
    robot = prepare(client, db)
    route = db.scalar(select(Route).where(Route.robot_id == robot.id))
    task = RobotTask(
        park_id=robot.park_id,
        robot_id=robot.id,
        task_type="patrol",
        route_id=route.id,
        trigger="request",
        started_at=datetime.now(UTC),
    )
    db.add(task)
    robot.status = "working"
    db.commit()

    def send(kind, data):
        robot_protocol.process_message(db, robot.id, RobotMessage.model_validate(message(kind, data)))

    # 10V(로봇 MIN_VOLT) 아래로 처음 내려갈 때 한 번, 기준 근처에서 오르내려도 30분 안에는 다시 보내지 않아요
    for volt in (11.4, 9.8, 9.7, 10.5, 9.6):
        status = {"state": "working", "patrol_id": task.id, "position": {"x": 0, "y": 0, "yaw": 0}}
        send("status", {**status, "battery_voltage": volt})
    battery = list(db.scalars(select(Notification).where(Notification.notification_type == "low_battery")))
    assert [(n.title, n.body) for n in battery] == [("로봇 배터리가 부족해요", "배터리 9.8V · 충전해 주세요")]

    skip = {"patrol_id": task.id, "seq": 0, "result": "skipped", "reason": "navigation_failed"}
    send("point_arrived", skip)
    send("point_arrived", skip)  # 같은 지점 결과를 다시 보내도 알림은 한 번만
    point = db.get(
        PatrolPoint, db.scalar(select(RoutePoint.point_id).where(RoutePoint.route_id == route.id, RoutePoint.seq == 0))
    )
    skipped = list(db.scalars(select(Notification).where(Notification.notification_type == "point_skipped")))
    assert [(n.title, n.body, n.lat) for n in skipped] == [
        ("순찰 지점을 건너뛰었어요", f"{point.name} · 길을 찾지 못함", point.lat)
    ]
