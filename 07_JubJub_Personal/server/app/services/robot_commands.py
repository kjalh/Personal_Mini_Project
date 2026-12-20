"""순찰 기록을 먼저 확정하고 로봇의 수락·종료를 따로 처리해요."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import AppError
from app.models import Park, PatrolPoint, RecyclingStation, RobotTask, Route, RoutePoint
from app.services import patrol_path
from app.services.robot_api import owned_robot, task_response
from app.services.robot_coordinates import to_slam
from app.services.robot_protocol import active_tasks, notify, robot_record, utc


def _missed(db, task, when):
    task.started_at = task.ended_at = when
    task.result = "missed"
    notify(
        db,
        task.park_id,
        task.robot_id,
        "patrol_missed",
        "순찰을 시작하지 못했어요",
        "연결 상태와 로봇 상태를 확인해 주세요",
        when,
    )


def _active_route(db, robot, park):
    route = db.scalar(
        select(Route).where(Route.robot_id == robot.id, Route.park_id == park.id, Route.is_active.is_(True))
    )
    if route is None:
        raise AppError(409, "활성 순찰 경로를 먼저 저장해 주세요", code="robot_route_required")
    return route


def _home(db, park, route):
    """경로의 출발·종료 분리수거장을 로봇 지도 좌표로 바꿔요."""
    station = db.get(RecyclingStation, route.default_station_id)
    if station is None or station.park_id != park.id or station.deleted_at:
        raise AppError(409, "경로의 분리수거장을 확인해 주세요", code="robot_station_invalid")
    return to_slam(park.anchor_points, station.lat, station.lng)


def prepare_start(db, user, robot_id, connected, trigger, planned=None):
    try:
        robot = owned_robot(db, user, robot_id, lock=True) if user else robot_record(db, robot_id, lock=True)
        park = db.get(Park, robot.park_id) if robot.park_id else None
        if park is None or park.status != "approved":
            raise AppError(409, "승인된 공원에 로봇을 할당해 주세요", code="robot_park_required")
        route = _active_route(db, robot, park)
        when = planned or datetime.now(UTC)
        if planned:
            existing = db.scalar(
                select(RobotTask).where(
                    RobotTask.robot_id == robot.id,
                    RobotTask.trigger == "schedule",
                    RobotTask.started_at >= planned,
                    RobotTask.started_at < planned + timedelta(minutes=1),
                )
            )
            if existing:
                db.rollback()
                return existing.id, None
        busy = bool(active_tasks(db, robot.id)) or robot.status != "idle" or not connected
        task = RobotTask(
            park_id=park.id, robot_id=robot.id, task_type="patrol", route_id=route.id, trigger=trigger, started_at=when
        )
        db.add(task)
        db.flush()
        data = None
        if busy:
            _missed(db, task, when)
        else:
            home = _home(db, park, route)
            points = db.execute(
                select(RoutePoint.seq, PatrolPoint)
                .join(PatrolPoint, RoutePoint.point_id == PatrolPoint.id)
                .where(RoutePoint.route_id == route.id)
                .order_by(RoutePoint.seq)
            ).all()
            if not points:
                raise AppError(409, "순찰 지점을 먼저 저장해 주세요", code="robot_route_required")
            data = {
                "patrol_id": task.id,
                "home": home,
                "points": [{"seq": seq, **to_slam(park.anchor_points, point.lat, point.lng)} for seq, point in points],
            }
        db.commit()
        return task.id, data
    except Exception:
        db.rollback()
        raise


def finish_start(db, robot_id, task_id, accepted):
    try:
        robot = robot_record(db, robot_id, lock=True)
        task = db.get(RobotTask, task_id)
        if accepted:
            route = db.get(Route, task.route_id)
            if route.applied_at is None:
                route.applied_at = datetime.now(UTC)
            if task.ended_at is None and robot.status == "idle":
                robot.status = "working"
        elif task.ended_at is None:
            _missed(db, task, utc(task.started_at))
        db.commit()
        return task_response(task)
    except Exception:
        db.rollback()
        raise


async def start(db, user, robot_id, connections, trigger="request", planned=None):
    task_id, data = prepare_start(db, user, robot_id, connections.connected(robot_id), trigger, planned)
    if data is None:
        return task_response(db.get(RobotTask, task_id))
    # 응답을 받지 못하면 실제 출발했을 수도 있어 기록을 진행 중으로 남겨 재접속 때 대조해요.
    result = await connections.command(robot_id, "patrol_start", data, get_settings().robot_command_timeout_seconds)
    response = finish_start(db, robot_id, task_id, result.result == "accepted")
    return {**response, "accepted": result.result == "accepted", "reason": result.reason}


async def _patrol_command(db, user, robot_id, connections, kind, allowed, status):
    """진행 중인 순찰에 명령을 보내고, 로봇이 수락하면 상태를 바꿔요. 실제 종료는 patrol_end를 기다려요."""
    robot = owned_robot(db, user, robot_id, lock=True)
    tasks = active_tasks(db, robot.id)
    if not tasks:
        db.rollback()
        raise AppError(409, "진행 중인 순찰이 없어요", code="robot_task_not_active")
    if robot.status not in allowed:
        db.rollback()
        if kind == "patrol_stop":
            raise AppError(409, "순찰 중일 때만 중지할 수 있어요", code="robot_not_working")
        raise AppError(409, "순찰을 중지한 뒤에 선택해 주세요", code="robot_not_paused")
    task_id = tasks[0].id
    db.rollback()
    result = await connections.command(
        robot_id, kind, {"patrol_id": task_id}, get_settings().robot_command_timeout_seconds
    )
    robot = robot_record(db, robot_id, lock=True)
    task = db.get(RobotTask, task_id)
    if result.result == "accepted" and task.ended_at is None:
        if status == "returning" and robot.status != "returning":
            notify(
                db,
                robot.park_id,
                robot.id,
                "patrol_returning",
                "분리수거장 복귀 요청을 수락했어요",
                "로봇이 복귀 중이에요. 종료 결과를 기다리고 있어요",
                datetime.now(UTC),
            )
        robot.status = status
    db.commit()
    return {"taskId": str(task_id), "accepted": result.result == "accepted", "reason": result.reason}


async def stop(db, user, robot_id, connections):
    """그 자리에 멈춰요(paused). 이후 재개·복귀·위치 초기화 중 하나를 골라요."""
    return await _patrol_command(db, user, robot_id, connections, "patrol_stop", ("working", "returning"), "paused")


async def resume(db, user, robot_id, connections):
    return await _patrol_command(db, user, robot_id, connections, "patrol_resume", ("paused",), "working")


async def return_home(db, user, robot_id, connections):
    return await _patrol_command(db, user, robot_id, connections, "patrol_return", ("paused",), "returning")


async def reset_pose(db, user, robot_id, connections):
    """사람이 로봇을 분리수거장으로 옮긴 뒤 로봇이 그 위치를 다시 잡게 해요."""
    robot = owned_robot(db, user, robot_id, lock=True)
    if robot.status in ("working", "returning"):
        db.rollback()
        raise AppError(409, "로봇이 움직이는 중이에요. 순찰을 먼저 중지해 주세요", code="robot_moving")
    park = db.get(Park, robot.park_id) if robot.park_id else None
    if park is None or park.status != "approved":
        db.rollback()
        raise AppError(409, "승인된 공원에 로봇을 할당해 주세요", code="robot_park_required")
    try:
        home = _home(db, park, _active_route(db, robot, park))
    except Exception:
        db.rollback()
        raise
    db.rollback()
    result = await connections.command(
        robot_id, "pose_reset", {"position": {**home, "yaw": 0.0}}, get_settings().robot_command_timeout_seconds
    )
    accepted = result.result == "accepted"
    closed = None
    try:
        robot = robot_record(db, robot_id, lock=True)
        if accepted:
            # 멈춰 있던 순찰은 관리자가 끝낸 것이라 stopped, 오류로 멈춘 순찰은 aborted로 닫아요.
            outcome = "stopped" if robot.status == "paused" else "aborted"
            now = datetime.now(UTC)
            for task in active_tasks(db, robot.id):
                task.result, task.ended_at = outcome, max(now, utc(task.started_at))
                patrol_path.flush(db, task)
                closed = task.id
            robot.status = "idle"
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"taskId": str(closed) if closed else None, "accepted": accepted, "reason": result.reason}
