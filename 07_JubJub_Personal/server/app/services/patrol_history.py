"""관리자 공원의 순찰 목록과 종료된 경로를 조회해요."""

from datetime import datetime

from sqlalchemy import case, func, select

from app.agent.stats import KST, day_range_kst, utc
from app.core.errors import AppError
from app.models import Detection, PatrolPath, Robot, RobotError, RobotTask
from app.services.patrol import _park


def list_patrols(db, user, day):
    park = _park(db, user)
    if day > datetime.now(KST).date():
        raise AppError(400, "아직 오지 않은 날의 순찰은 볼 수 없어요", code="patrol_date_in_future")
    start, end = day_range_kst(day)
    # 각 집계는 먼저 task_id별로 묶어요. 탐지와 오류를 직접 조인하면 건수가 곱해져요.
    tasks = select(RobotTask.id).where(
        RobotTask.park_id == park.id,
        RobotTask.task_type == "patrol",
        RobotTask.started_at >= start,
        RobotTask.started_at < end,
    )
    pickups = (
        select(
            Detection.task_id,
            func.sum(case((Detection.pickup_result == "collected", 1), else_=0)).label("pickups"),
            func.sum(case((Detection.pickup_result == "failed", 1), else_=0)).label("failed"),
        )
        .where(Detection.task_id.in_(tasks))
        .group_by(Detection.task_id)
        .subquery()
    )
    errors = (
        select(RobotError.task_id, func.count().label("errors"))
        .where(RobotError.task_id.in_(tasks))
        .group_by(RobotError.task_id)
        .subquery()
    )
    rows = db.execute(
        select(
            RobotTask,
            Robot.name,
            PatrolPath.point_count,
            PatrolPath.distance_m,
            pickups.c.pickups,
            pickups.c.failed,
            errors.c.errors,
        )
        .join(Robot, Robot.id == RobotTask.robot_id)
        .outerjoin(PatrolPath, PatrolPath.task_id == RobotTask.id)
        .outerjoin(pickups, pickups.c.task_id == RobotTask.id)
        .outerjoin(errors, errors.c.task_id == RobotTask.id)
        .where(RobotTask.id.in_(tasks))
        .order_by(RobotTask.started_at.desc(), RobotTask.id.desc())
    )
    return [
        {
            "id": str(task.id),
            "robotName": name,
            "startedAt": utc(task.started_at),
            "endedAt": utc(task.ended_at) if task.ended_at else None,
            "result": task.result or "running",
            "pickups": collected or 0,
            "failed": failed or 0,
            "errors": error_count or 0,
            "distanceM": (distance or 0) if task.ended_at else 0,
            "hasPath": bool(task.ended_at and count),
        }
        for task, name, count, distance, collected, failed, error_count in rows
    ]


def _position(item):
    return {"x": item.slam_x, "y": item.slam_y, "latitude": item.lat, "longitude": item.lng}


def get_path(db, user, task_id):
    park = _park(db, user)
    task = db.scalar(
        select(RobotTask).where(RobotTask.id == task_id, RobotTask.park_id == park.id, RobotTask.task_type == "patrol")
    )
    if task is None:
        raise AppError(404, "순찰 기록을 찾을 수 없어요", code="patrol_not_found")
    path = db.get(PatrolPath, task.id) if task.ended_at else None
    return {
        "taskId": str(task.id),
        "points": [
            {"t": p["t"], "x": p["x"], "y": p["y"], "latitude": p["lat"], "longitude": p["lng"]}
            for p in (path.points if path else [])
        ],
        "detections": [
            {
                "id": str(item.id),
                "material": item.material,
                "pickupResult": item.pickup_result,
                "time": utc(item.detected_at),
                **_position(item),
            }
            for item in db.scalars(
                select(Detection).where(Detection.task_id == task.id).order_by(Detection.detected_at, Detection.id)
            )
        ],
        "errors": [
            {"code": item.code, "action": item.action, "time": utc(item.occurred_at), **_position(item)}
            for item in db.scalars(
                select(RobotError).where(RobotError.task_id == task.id).order_by(RobotError.occurred_at, RobotError.id)
            )
        ],
    }
