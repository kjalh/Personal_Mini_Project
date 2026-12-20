"""에이전트 주기 실행이에요. 매일 일일 보고(하위관리자 알림 포함)를, 매주 한 번 운영 개선 제안을 만들어요 (AGENT_ENABLED).

정한 시각이 지났는데 오늘 주기 실행 기록(agent_runs, trigger schedule)이 없으면 실행해요.
그래서 서버가 그 시각에 꺼져 있었어도 켜진 뒤 같은 날 안에 한 번 실행돼요. 실패한 실행도 기록이라
같은 날 다시 하지 않아요 (LLM을 계속 부르지 않게).
"""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import advisor
from app.agent.stats import KST, day_range_kst
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import AgentRun, Park, Robot, Route
from app.services import reports

logger = logging.getLogger(__name__)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CHECK_SECONDS = 60


def run_due_jobs(now: datetime | None = None, session_factory=SessionLocal) -> None:
    """지금 할 일을 해요. 공원·로봇 하나가 실패해도 나머지는 계속해요."""
    now = now or datetime.now(UTC)
    local = now.astimezone(KST)
    settings = get_settings()
    with session_factory() as db:
        if local.time() >= settings.agent_daily_report_at:
            for park_id in _approved_parks(db):
                if not _ran_today(db, "daily_report", local, park_id=park_id):
                    _safely(
                        db,
                        f"공원 {park_id} 일일 보고",
                        reports.make_report,
                        db,
                        park_id,
                        local.date(),
                        trigger="schedule",
                        notify=True,
                    )

        weekday = WEEKDAYS.index(settings.agent_advisor_weekday)
        if local.weekday() == weekday and local.time() >= settings.agent_advisor_at:
            for robot in _robots_with_route(db):
                if not _ran_today(db, "advisor", local, robot_id=robot.id):
                    _safely(db, f"로봇 {robot.id} 운영 개선 제안", advisor.run_advisor, db, robot, trigger="schedule")


async def agent_loop() -> None:
    """서버가 켜져 있는 동안 1분마다 할 일을 확인해요. LLM 호출이 오래 걸려서 다른 스레드에서 돌려요."""
    while True:
        try:
            await asyncio.to_thread(run_due_jobs)
        except Exception:
            logger.exception("에이전트 주기 실행을 확인하지 못했어요")
        await asyncio.sleep(CHECK_SECONDS)


def _approved_parks(db: Session) -> list[int]:
    return list(db.scalars(select(Park.id).where(Park.status == "approved").order_by(Park.id)))


def _robots_with_route(db: Session) -> list[Robot]:
    """승인된 공원에 배정되고 순찰 경로가 있는 로봇이에요. 경로가 없으면 제안할 게 없어요."""
    return list(
        db.scalars(
            select(Robot)
            .join(Park, Park.id == Robot.park_id)
            .join(Route, (Route.robot_id == Robot.id) & (Route.park_id == Robot.park_id) & Route.is_active.is_(True))
            .where(Park.status == "approved")
            .order_by(Robot.id)
        )
    )


def _ran_today(db: Session, kind: str, local: datetime, *, park_id=None, robot_id=None) -> bool:
    start, end = day_range_kst(local.date())
    query = select(AgentRun.id).where(
        AgentRun.kind == kind, AgentRun.trigger == "schedule", AgentRun.started_at >= start, AgentRun.started_at < end
    )
    if park_id is not None:
        query = query.where(AgentRun.park_id == park_id)
    if robot_id is not None:
        query = query.where(AgentRun.robot_id == robot_id)
    return db.scalar(query.limit(1)) is not None


def _safely(db: Session, label: str, job, *args, **kwargs) -> None:
    try:
        job(*args, **kwargs)
    except Exception:
        db.rollback()
        logger.exception("%s 주기 실행 실패", label)
