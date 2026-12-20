from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.schemas.reports import DailyReportResponse
from app.services import reports
from app.services.auth import get_current_user

router = APIRouter(tags=["reports"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_user)]
ParkID = Annotated[int, Path(ge=1, le=9223372036854775807)]


@router.get("/reports/{day}", response_model=DailyReportResponse, summary="일일 보고 조회")
def get_daily_report(day: date, db: DB, user: Admin):
    return reports.get_daily_report(db, user, day)


@router.get(
    "/admin/parks/{park_id}/reports", response_model=DailyReportResponse, summary="총관리자 — 공원별 일일 보고 조회"
)
def get_park_report(park_id: ParkID, db: DB, user: Admin, day: date = Query(alias="date")):
    return reports.get_park_report(db, user, park_id, day)


@router.post(
    "/admin/agent/daily-report", response_model=DailyReportResponse, summary="총관리자 — 일일 보고 바로 만들기 (시연용)"
)
def run_daily_report(
    db: DB,
    user: Admin,
    park_id: int = Query(alias="parkId", ge=1, le=9223372036854775807),
    day: date | None = Query(None, alias="date", description="없으면 오늘 (한국 날짜)"),
):
    return reports.run_daily_report(db, user, park_id, day)
