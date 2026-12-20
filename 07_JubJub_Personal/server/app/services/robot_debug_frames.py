"""로봇 실시간 카메라·탐지·상태 프레임(debug_frame)을 메모리에 보관하고 앱 구독자에게 알려요."""

import asyncio
from contextlib import contextmanager

from app.services import robot_api
from app.services.auth import get_current_user

# 로봇별 최신 프레임 1장만 메모리에 보관해요(모듈 싱글톤).
_latest: dict[int, dict] = {}


def receive(robot_id: int, message) -> None:
    """로봇이 보낸 debug_frame 중 최신 1장만 메모리에 남기고 별도 ack는 보내지 않아요."""
    payload = message.payload()
    previous = _latest.get(robot_id)
    if previous is not None and message.occurred_at < previous["_occurred_at"]:
        return
    frame = payload.model_dump()
    frame["occurred_at"] = message.occurred_at.isoformat()
    _latest[robot_id] = {
        "_occurred_at": message.occurred_at,
        "frame": frame,
    }


def current(robot_id: int) -> dict | None:
    entry = _latest.get(robot_id)
    return entry["frame"] if entry is not None else None


def clear(robot_id: int) -> None:
    _latest.pop(robot_id, None)


def snapshot(db, credentials, robot_id: int) -> dict:
    """권한과 로봇 소유를 확인한 뒤 최신 debug_frame을 돌려줘요."""
    db.expire_all()
    try:
        user = get_current_user(credentials, db)
        robot_api.owned_robot(db, user, robot_id)
        return {"robot_id": robot_id, "frame": current(robot_id)}
    finally:
        db.rollback()


class DebugFrameStream:
    """느린 구독자에게 프레임이 쌓이지 않도록 asyncio.Event 하나로 알림을 합쳐요."""

    def __init__(self) -> None:
        self.listeners: dict[int, set[asyncio.Event]] = {}

    @contextmanager
    def subscribe(self, robot_id: int):
        event = asyncio.Event()
        listeners = self.listeners.setdefault(robot_id, set())
        listeners.add(event)
        try:
            yield event
        finally:
            listeners.discard(event)
            if not listeners:
                self.listeners.pop(robot_id, None)

    def publish(self, robot_id: int) -> None:
        for event in self.listeners.get(robot_id, ()):
            event.set()
