"""단일 프로세스의 순찰 버퍼. 종료 트랜잭션이 커밋된 뒤에만 비워요."""

from itertools import pairwise
from math import hypot

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.patrol_path import PatrolPath

_buffers: dict[int, list[dict]] = {}
_PENDING = "patrol_path_pending"


def add_point(task_id, received, x, y, lat, lng):
    settings = get_settings()
    points = _buffers.setdefault(task_id, [])
    if len(points) >= settings.patrol_path_max_points:
        return
    if points and hypot(x - points[-1]["x"], y - points[-1]["y"]) < settings.patrol_path_min_step_m:
        return
    points.append({"t": received.isoformat(), "x": x, "y": y, "lat": lat, "lng": lng})


def flush(db: Session, task):
    if task.task_type != "patrol" or task.result == "missed" or task.ended_at is None:
        return
    points = _buffers.get(task.id, [])
    # 로봇 행의 잠금 안에서 호출하므로 같은 순찰의 종료 처리는 직렬화돼요.
    if db.get(PatrolPath, task.id) is None:
        snapshot = [dict(point) for point in points]
        distance = sum(hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in pairwise(snapshot))
        db.add(PatrolPath(task_id=task.id, points=snapshot, point_count=len(snapshot), distance_m=distance))
    db.info.setdefault(_PENDING, {})[task.id] = points


@event.listens_for(Session, "after_commit")
def _after_commit(db):
    if db.in_nested_transaction():
        return
    for task_id, points in db.info.pop(_PENDING, {}).items():
        if _buffers.get(task_id) is points:
            del _buffers[task_id]


@event.listens_for(Session, "after_rollback")
def _after_rollback(db):
    db.info.pop(_PENDING, None)
