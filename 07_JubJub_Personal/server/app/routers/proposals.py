"""운영 개선 제안 API예요 (앱 제안 카드: 제안 받기·적용·무시)."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, Path, Query

from app.routers.patrol import DB, Admin
from app.schemas.proposals import DismissInput, GenerateResponse, Proposal, ProposalStatus
from app.services import proposals

router = APIRouter(tags=["proposals"])
ID = Annotated[int, Path(ge=1, le=9223372036854775807)]


@router.get("/robots/{robot_id}/proposals", response_model=list[Proposal], summary="로봇의 운영 개선 제안 목록")
def list_proposals(
    robot_id: ID,
    db: DB,
    user: Admin,
    status: ProposalStatus | None = Query(None, description="pending · applied · dismissed · expired"),
    limit: int = Query(50, ge=1, le=100),
):
    return proposals.list_proposals(db, user, robot_id, status, limit)


@router.post(
    "/robots/{robot_id}/proposals/generate",
    response_model=GenerateResponse,
    status_code=202,
    summary="제안 받기 (운영 개선 제안 에이전트 실행)",
)
def generate(robot_id: ID, db: DB, user: Admin, background_tasks: BackgroundTasks):
    run = proposals.start_generate(db, user, robot_id)
    background_tasks.add_task(proposals.run_in_background, run.id)
    return {"run_id": str(run.id), "status": "running"}


@router.post("/proposals/{proposal_id}/apply", response_model=Proposal, summary="제안 적용")
def apply(proposal_id: ID, db: DB, user: Admin):
    return proposals.apply_proposal(db, user, proposal_id)


@router.post("/proposals/{proposal_id}/dismiss", response_model=Proposal, summary="제안 무시")
def dismiss(proposal_id: ID, db: DB, user: Admin, body: Annotated[DismissInput | None, Body()] = None):
    return proposals.dismiss_proposal(db, user, proposal_id, body.reason if body else None)
