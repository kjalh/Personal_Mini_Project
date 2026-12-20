"""공원별 하루 운영 보고(집계 숫자와 요약 문장)를 저장해요."""

from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Identity, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.patrol import DOCUMENT, ID


class DailyReport(Base):
    __tablename__ = "daily_reports"
    __table_args__ = (
        # 한 공원·한 날짜에 보고서는 하나예요. 이 제약이 (park_id, report_date) 인덱스도 만들어요.
        UniqueConstraint("park_id", "report_date"),
        CheckConstraint("source IN ('template', 'llm')", name="daily_report_source"),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    park_id: Mapped[int] = mapped_column(ForeignKey("parks.id"))
    report_date: Mapped[date] = mapped_column(Date)  # 한국 날짜
    metrics: Mapped[dict] = mapped_column(DOCUMENT)  # collect_day() 결과
    summary: Mapped[str] = mapped_column(Text)
    check_points: Mapped[list] = mapped_column(DOCUMENT, default=list, server_default=text("'[]'"))
    source: Mapped[str] = mapped_column(Text, server_default="template")  # 문장을 만든 쪽: template 또는 llm
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id"))
