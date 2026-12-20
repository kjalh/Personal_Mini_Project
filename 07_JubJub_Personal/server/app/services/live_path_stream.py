"""앱에 경로 변경을 알리고 느린 구독자의 알림은 하나로 합쳐요."""

import asyncio
from contextlib import contextmanager

from app.services import robot_api
from app.services.auth import get_current_user


def snapshot(db, credentials, robot_id):
    """DB 조회와 좌표 변환은 작업 스레드에서 실행하고 연결은 바로 반환해요."""
    db.expire_all()
    try:
        user = get_current_user(credentials, db)
        return robot_api.live_path(db, user, robot_id)
    finally:
        db.rollback()


class LivePathStream:
    def __init__(self):
        self.listeners = {}

    @contextmanager
    def subscribe(self, robot_id):
        event = asyncio.Event()
        listeners = self.listeners.setdefault(robot_id, set())
        listeners.add(event)
        try:
            yield event
        finally:
            listeners.discard(event)
            if not listeners:
                self.listeners.pop(robot_id, None)

    def publish(self, robot_id):
        for event in self.listeners.get(robot_id, ()):
            event.set()
