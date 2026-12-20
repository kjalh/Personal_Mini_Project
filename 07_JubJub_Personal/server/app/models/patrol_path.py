"""종료된 순찰의 실제 이동 경로. 목록에서는 큰 points 칼럼을 읽지 않아요."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Double, ForeignKey, Integer, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.patrol import DOCUMENT


class PatrolPath(Base):
    __tablename__ = "patrol_paths"
    __table_args__ = (
        CheckConstraint("point_count >= 0", name="patrol_path_point_count"),
        CheckConstraint("distance_m >= 0", name="patrol_path_distance"),
    )

    task_id: Mapped[int] = mapped_column(ForeignKey("robot_tasks.id", ondelete="CASCADE"), primary_key=True)
    points: Mapped[list] = mapped_column(DOCUMENT, default=list, server_default=text("'[]'"))
    point_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    distance_m: Mapped[float] = mapped_column(Double, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
