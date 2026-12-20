"""순찰 경로(route), Nav2 예정 경로(plan), 지나간 경로(trail)를 메모리에 둬요.

로봇마다 진행 중인 순찰의 최신 경로 하나만 보관해요. 단일 서버 프로세스 전제이고,
서버를 재시작하면 사라져요. 지나간 경로는 로봇이 계속 다시 보내서 곧 채워지지만,
전체 순찰 경로는 시작 때 한 번, Nav2 경로는 /plan이 바뀔 때마다 받아요.
"""

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.errors import AppError
from app.models import RobotTask
from app.services.robot_coordinates import to_geo

logger = logging.getLogger(__name__)

KINDS = {"patrol_route": "route", "patrol_plan": "plan", "patrol_trail": "trail"}
_latest: dict[int, dict] = {}


def receive(db, robot_id, message):
    """경로 메시지를 받아 최신 것만 남겨요. 로봇은 답을 기다리지 않으므로 성공 시 아무것도 보내지 않아요.

    로봇은 robot_message_invalid가 아닌 오류 코드를 받으면 ack를 기다리던 이벤트를 버리므로,
    이 메시지의 오류는 모두 robot_message_invalid로만 답해요.
    """
    kind = KINDS[message.type]
    payload = message.payload()
    if len(payload.points) > get_settings().robot_live_path_max_points:
        raise AppError(422, "경로의 점이 너무 많아요", code="robot_message_invalid")
    try:
        task = db.get(RobotTask, payload.patrol_id)
        active = task is not None and task.robot_id == robot_id and task.task_type == "patrol" and task.ended_at is None
    except SQLAlchemyError:
        logger.warning("순찰 경로를 확인하지 못해 버렸어요: robot=%s patrol=%s", robot_id, payload.patrol_id)
        return
    finally:
        db.rollback()
    # 끝난 순찰의 늦은 경로나 이 로봇의 것이 아닌 순찰 번호는 조용히 버려요.
    if not active:
        return
    entry = _latest.get(robot_id)
    if entry is None or entry["patrol_id"] != payload.patrol_id:
        entry = _latest[robot_id] = {"patrol_id": payload.patrol_id}
    previous = entry.get(f"{kind}_at")
    # 늦게 도착한 옛 경로가 최신 경로를 덮어쓰지 않게 해요.
    if previous is not None and message.occurred_at < previous:
        return
    entry[kind] = [(point.x, point.y) for point in payload.points]
    entry[f"{kind}_at"] = message.occurred_at


def _with_geo(anchors, points):
    result, geo = [], True
    for x, y in points:
        lat = lng = None
        if geo:
            try:
                lat, lng = to_geo(anchors, x, y)
            except AppError as exc:
                # 좌표 기준점이 없으면 나머지 점도 지도 좌표만 내보내요.
                geo = exc.code != "robot_anchors_required"
        result.append({"x": x, "y": y, "latitude": lat, "longitude": lng})
    return result


def current(robot_id, task_id, anchors):
    """진행 중인 순찰의 route·trail·plan을 각각 돌려줘요. 없으면 빈 목록이에요."""
    entry = _latest.get(robot_id)
    if entry is None or task_id is None or entry["patrol_id"] != task_id:
        return [], [], []
    return (
        _with_geo(anchors, entry.get("route", [])),
        _with_geo(anchors, entry.get("trail", [])),
        _with_geo(anchors, entry.get("plan", [])),
    )
