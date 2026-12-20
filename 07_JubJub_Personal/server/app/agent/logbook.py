"""에이전트 판단 로그(agent_runs·agent_steps)를 기록해요. 함수마다 바로 저장(commit)해요."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AgentRun, AgentStep


def start_run(db: Session, *, kind: str, trigger: str, park_id: int, robot_id=None) -> AgentRun:
    run = AgentRun(park_id=park_id, kind=kind, trigger=trigger, robot_id=robot_id)
    db.add(run)
    db.commit()
    return run


def add_step(
    db: Session, run: AgentRun, *, step_type: str, title: str, reason=None, tool=None, input=None, output=None
) -> AgentStep:
    # 기존 run의 마지막 step 번호 구하기
    last = db.scalar(select(func.max(AgentStep.seq)).where(AgentStep.run_id == run.id))
    seq = 0 if last is None else last + 1

    step = AgentStep(
        run_id=run.id,
        step_type=step_type,
        title=title,
        reason=reason,
        tool=tool,
        input=input or {},
        output=output or {},
        seq=seq,
    )

    db.add(step)
    db.commit()
    return step


def _end(db: Session, run: AgentRun, status: str, summary: str) -> None:
    run.status = status
    run.ended_at = datetime.now(UTC)
    run.summary = summary
    db.commit()
    return run


def finish_run(db: Session, run: AgentRun, summary: str):
    _end(db, run, "done", summary)


def fail_run(db: Session, run: AgentRun, summary: str):
    db.rollback()
    _end(db, run, "failed", summary)
