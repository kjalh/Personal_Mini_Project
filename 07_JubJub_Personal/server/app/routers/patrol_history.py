from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.schemas.patrol_path import PatrolPathResponse, PatrolSummary
from app.services import patrol_history
from app.services.auth import get_current_user

router = APIRouter(tags=["patrol-history"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_user)]


@router.get("/patrols", response_model=list[PatrolSummary], summary="한국 날짜별 순찰 목록")
def list_patrols(day: Annotated[date, Query(alias="date")], db: DB, user: Admin):
    return patrol_history.list_patrols(db, user, day)


@router.get("/patrols/{task_id}/path", response_model=PatrolPathResponse, summary="지난 순찰 경로와 마커")
def get_path(task_id: Annotated[int, Path(gt=0, le=9223372036854775807)], db: DB, user: Admin):
    return patrol_history.get_path(db, user, task_id)
