"""운영 개선 제안 API: 목록, 제안 받기(에이전트 실행), 적용, 무시예요.

적용은 기존 순찰 설정 저장 로직(경로·시간표)을 그대로 써요. 적용 직전에 한 번 더 확인해서,
그사이 경로·시간표가 바뀌어 쓸 수 없게 된 제안은 만료(expired)로 바꾸고 409를 돌려줘요.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import advisor, logbook
from app.agent.stats import utc
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.models import AgentProposal, AgentRun, Robot, User
from app.models.patrol import Park
from app.schemas.parks import LatLng
from app.schemas.patrol import PointInput, RouteInput, ScheduleInput
from app.services import patrol
from app.services.patrol import transaction

logger = logging.getLogger(__name__)

# 이보다 오래 running인 실행은 서버가 멈춰 남은 것으로 보고 새 실행을 막지 않아요
STALE_RUN = timedelta(minutes=30)
SCHEDULE_LABEL = "제안 순찰"


# ---------- 목록 ----------


def list_proposals(db: Session, user: User, robot_id: int, status: str | None, limit: int) -> list[dict]:
    """로봇의 제안을 최신순으로 limit개 돌려줘요. 지금 공원에서 만든 제안만이에요."""
    robot = _robot(db, user, robot_id)
    query = select(AgentProposal).where(AgentProposal.robot_id == robot.id, AgentProposal.park_id == robot.park_id)
    if status is not None:
        query = query.where(AgentProposal.status == status)
    query = query.order_by(AgentProposal.created_at.desc(), AgentProposal.id.desc()).limit(limit)
    return [_proposal_response(p) for p in db.scalars(query)]


# ---------- 제안 받기 ----------


def start_generate(db: Session, user: User, robot_id: int) -> AgentRun:
    """연속 실행 제한을 확인하고 실행을 시작해 둬요. 에이전트는 run_in_background가 돌려요."""
    robot = _robot(db, user, robot_id)
    # 같은 로봇에 동시에 두 번 눌러도 하나만 지나가게 로봇 행을 잠가요 (PostgreSQL)
    db.scalar(select(Robot).where(Robot.id == robot.id).with_for_update())
    now = datetime.now(UTC)

    last = _last_run(db, robot)
    if last is not None and last.status == "running" and now - utc(last.started_at) < STALE_RUN:
        db.rollback()
        raise AppError(409, "이 로봇의 제안을 만들고 있어요. 끝난 뒤 다시 눌러 주세요", code="advisor_running")

    minutes = get_settings().advisor_min_interval_minutes
    done = _last_run(db, robot, status="done")
    if minutes and done is not None and now - utc(done.started_at) < timedelta(minutes=minutes):
        db.rollback()
        raise AppError(
            429, f"제안은 {minutes}분에 한 번 받을 수 있어요. 잠시 후 다시 눌러 주세요", code="advisor_too_soon"
        )

    return logbook.start_run(db, kind="advisor", trigger="manual", park_id=robot.park_id, robot_id=robot.id)


def run_in_background(run_id: int) -> None:
    """응답을 보낸 뒤 새 DB 세션으로 에이전트를 돌려요. 실패는 실행(failed)과 서버 로그에 남아요."""
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        robot = db.get(Robot, run.robot_id) if run else None
        if run is None or robot is None:
            logger.warning("제안 실행을 찾지 못했어요 (run %s)", run_id)
            return
        try:
            advisor.run_advisor(db, robot, run=run)
        except Exception:
            logger.exception("운영 개선 제안 실행 실패 (run %s)", run_id)


def _last_run(db: Session, robot: Robot, status: str | None = None) -> AgentRun | None:
    query = select(AgentRun).where(AgentRun.kind == "advisor", AgentRun.robot_id == robot.id)
    if status is not None:
        query = query.where(AgentRun.status == status)
    return db.scalar(query.order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))


# ---------- 적용·무시 ----------


@transaction(write=True)
def apply_proposal(db: Session, user: User, proposal_id: int) -> dict:
    """제안을 적용해요. 지점 확인은 상태만, 순서 바꾸기는 경로를, 시간표 추가는 시간표를 저장해요."""
    park = patrol._park(db, user)
    proposal = _pending(db, park, proposal_id)
    robot = db.get(Robot, proposal.robot_id)
    if robot is None or robot.park_id != park.id:
        _outdated(db, proposal, "로봇이 이 공원에서 빠져서 적용할 수 없어요")

    if proposal.kind == "check_point":
        _apply_check_point(db, user, park, robot, proposal)
    elif proposal.kind == "reorder_points":
        _apply_reorder(db, user, park, robot, proposal)
    else:
        _apply_schedule(db, user, park, robot, proposal)
    return _proposal_response(proposal)


@transaction(write=True)
def dismiss_proposal(db: Session, user: User, proposal_id: int, reason: str | None) -> dict:
    """제안을 무시해요. 사유는 다음 실행에서 에이전트가 기본 자료(past_proposals)로 봐요."""
    park = patrol._park(db, user)
    proposal = _pending(db, park, proposal_id)
    _decide(proposal, user, "dismissed")
    proposal.dismiss_reason = reason.strip() if reason and reason.strip() else None
    db.flush()
    return _proposal_response(proposal)


def _apply_check_point(db: Session, user: User, park: Park, robot: Robot, proposal: AgentProposal) -> None:
    """경로는 그대로예요. 관리자가 현장 확인 요청을 받아들였다는 기록만 남겨요."""
    point_ids = [p.id for p in patrol._points(db, patrol._route(db, park, robot.id))]
    if proposal.change.get("point_id") not in point_ids:
        _outdated(db, proposal, "경로가 바뀌어서 이 제안은 쓸 수 없어요")
    _decide(proposal, user, "applied")


def _apply_reorder(db: Session, user: User, park: Park, robot: Robot, proposal: AgentProposal) -> None:
    """지금 경로 지점을 제안 순서로 다시 저장해요 (PUT /routes와 같은 로직)."""
    route = patrol._route(db, park, robot.id)
    points = {p.id: p for p in patrol._points(db, route)}
    order = proposal.change.get("order") or []
    if route is None or sorted(order) != sorted(points) or order == list(points):
        _outdated(db, proposal, "경로가 바뀌어서 이 제안은 쓸 수 없어요")

    # 먼저 적용으로 바꿔요. 경로를 저장하면 남은 대기 지점 제안이 만료되는데, 이 제안은 빼야 해요
    _decide(proposal, user, "applied")
    db.flush()
    body = RouteInput(
        default_station_id=str(route.default_station_id) if route.default_station_id is not None else None,
        points=[
            PointInput(
                id=str(point_id),
                name=points[point_id].name,
                position=LatLng(latitude=points[point_id].lat, longitude=points[point_id].lng),
            )
            for point_id in order
        ],
    )
    patrol._save_route(db, user, park, body, robot.id)


def _apply_schedule(db: Session, user: User, park: Park, robot: Robot, proposal: AgentProposal) -> None:
    """기존 시간표에 제안 시각을 하나 더해 저장해요 (PUT /schedules와 같은 로직)."""
    run_at, repeat = proposal.change.get("run_at"), proposal.change.get("repeat")
    check = advisor.check_schedule_conflicts(db, robot, run_at, repeat)
    if "error" in check or not check["ok"]:
        _outdated(db, proposal, "기존 시간표와 겹쳐서 적용할 수 없어요")

    current = patrol._schedule_response(db, park, robot.id)
    added = ScheduleInput(time=run_at, label=SCHEDULE_LABEL, on=True, repeat=repeat)
    patrol._save_schedules(db, park, [*current, added], robot.id)
    _decide(proposal, user, "applied")


def _pending(db: Session, park: Park, proposal_id: int) -> AgentProposal:
    """내 공원의 대기 중인 제안이에요. 다른 공원 제안은 '없음'과 똑같이 404예요."""
    proposal = db.scalar(select(AgentProposal).where(AgentProposal.id == proposal_id).with_for_update())
    if proposal is None or proposal.park_id != park.id:
        raise AppError(404, "제안을 찾을 수 없어요", code="proposal_not_found")
    if proposal.status != "pending":
        raise AppError(409, "이미 처리한 제안이에요", code="proposal_not_pending")
    return proposal


def _decide(proposal: AgentProposal, user: User, status: str) -> None:
    proposal.status = status
    proposal.decided_at = datetime.now(UTC)
    proposal.decided_by = user.id


def _outdated(db: Session, proposal: AgentProposal, message: str):
    """쓸 수 없게 된 제안을 만료로 저장하고 409를 던져요. 저장이 되돌려지지 않게 먼저 커밋해요."""
    proposal.status = "expired"
    proposal.decided_at = datetime.now(UTC)
    db.commit()
    raise AppError(409, message, code="proposal_outdated")


# ---------- 공통 ----------


def _robot(db: Session, user: User, robot_id: int) -> Robot:
    """하위관리자는 자기 공원 로봇만, 총관리자는 공원에 배정된 모든 로봇을 볼 수 있어요."""
    if user.role == "super_admin":
        robot = db.get(Robot, robot_id)
        if robot is None or robot.park_id is None:
            raise AppError(404, "공원에 배정된 로봇을 찾을 수 없어요", code="robot_not_found")
        return robot
    park = patrol._park(db, user)
    robot = db.get(Robot, robot_id)
    if robot is None or robot.park_id != park.id:
        raise AppError(404, "이 공원에 배정된 로봇을 찾을 수 없어요", code="robot_not_found")
    return robot


def _proposal_response(p: AgentProposal) -> dict:
    return {
        "id": str(p.id),
        "robot_id": str(p.robot_id),
        "run_id": str(p.run_id),
        "kind": p.kind,
        "title": p.title,
        "summary": p.summary,
        "reason": p.reason,
        "evidence": p.evidence,
        "change": p.change,
        "status": p.status,
        "dismiss_reason": p.dismiss_reason,
        "created_at": utc(p.created_at),
        "decided_at": utc(p.decided_at) if p.decided_at else None,
    }
