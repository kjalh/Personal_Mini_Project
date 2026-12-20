"""관리자 공원의 판단 로그(agent_runs·agent_steps)를 앱 화면 모양으로 돌려줘요."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.stats import KST, utc
from app.core.errors import AppError
from app.models import AgentRun, AgentStep, User
from app.services.patrol import _park

# agent_runs.kind → 앱 판단 종류
TYPE_BY_KIND = {"daily_report": "report", "reorder": "reorder", "advisor": "proposal", "keepout": "keepout"}
KIND_BY_TYPE = {value: key for key, value in TYPE_BY_KIND.items()}

# 실행 중이라 요약(summary)이 아직 없을 때 보여 줄 제목
RUNNING_TITLE = {
    "daily_report": "일일 보고를 만드는 중이에요",
    "reorder": "순찰 순서를 정하는 중이에요",
    "advisor": "운영 개선 제안을 만드는 중이에요",
    "keepout": "지도 금지구역을 검토하는 중이에요",
}


def list_logs(db: Session, user: User, type: str | None, limit: int) -> list[dict]:
    """내 공원의 실행을 최신순으로 limit개 돌려줘요. type이 있으면 그 종류만이에요."""
    park = _park(db, user)
    query = select(AgentRun).where(AgentRun.park_id == park.id)
    if type is not None:
        if type not in KIND_BY_TYPE:
            raise AppError(400, "알 수 없는 판단 로그 종류예요", code="log_type_invalid")
        query = query.where(AgentRun.kind == KIND_BY_TYPE[type])
    runs = list(db.scalars(query.order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(limit)))

    # 단계는 실행마다 따로 묻지 않고 한 번에 가져와서 실행별로 나눠요
    steps_by_run: dict[int, list[AgentStep]] = defaultdict(list)
    if runs:
        steps = db.scalars(
            select(AgentStep).where(AgentStep.run_id.in_([run.id for run in runs])).order_by(AgentStep.seq)
        )
        for step in steps:
            steps_by_run[step.run_id].append(step)
    return [_decision(run, steps_by_run[run.id]) for run in runs]


def get_log(db: Session, user: User, run_id: int) -> dict:
    """실행 하나와 그 단계들이에요. 다른 공원 실행도 '없음'과 똑같이 404예요 (있는지 알려 주지 않게)."""
    park = _park(db, user)
    run = db.get(AgentRun, run_id)
    if run is None or run.park_id != park.id:
        raise AppError(404, "판단 로그를 찾을 수 없어요", code="log_not_found")
    steps = list(db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq)))
    return {**_decision(run, steps), "steps": [_step(step) for step in steps]}


def _decision(run: AgentRun, steps: list[AgentStep]) -> dict:
    started_at = utc(run.started_at)
    return {
        "id": str(run.id),
        "type": TYPE_BY_KIND[run.kind],
        "time": started_at.astimezone(KST).strftime("%H:%M"),
        "started_at": started_at,
        "status": run.status,
        "title": run.summary or RUNNING_TITLE[run.kind],
        "details": [step.title for step in steps],
    }


def _step(step: AgentStep) -> dict:
    return {
        "seq": step.seq,
        "step_type": step.step_type,
        "title": step.title,
        "reason": step.reason,
        "tool": step.tool,
        "input": step.input,
        "output": step.output,
        "created_at": utc(step.created_at),
    }
