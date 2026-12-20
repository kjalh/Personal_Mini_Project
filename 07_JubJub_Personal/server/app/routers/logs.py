from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.schemas.logs import Decision, DecisionDetail
from app.services import logs
from app.services.auth import get_current_user

router = APIRouter(tags=["logs"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_user)]


@router.get("/logs", response_model=list[Decision], summary="판단 로그 목록")
def list_logs(
    db: DB,
    user: Admin,
    type: str | None = Query(None, description="report · reorder · proposal · keepout"),
    limit: int = Query(20, ge=1, le=100),
):
    return logs.list_logs(db, user, type, limit)


@router.get("/logs/{run_id}", response_model=DecisionDetail, summary="판단 로그 상세")
def get_log(run_id: int, db: DB, user: Admin):
    return logs.get_log(db, user, run_id)
