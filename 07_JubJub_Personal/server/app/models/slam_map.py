"""로봇이 올린 SLAM 지도와 그 지도에서 만든 금지구역(keepout)을 저장해요."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.patrol import DOCUMENT, ID


# 로봇이 SLAM으로 만든 지도 한 장 (map.yaml 값 + map.pgm 원본)
class SlamMap(Base):
    __tablename__ = "slam_maps"
    __table_args__ = (
        Index("ix_slam_maps_robot_created", "robot_id", "created_at"),
        CheckConstraint("resolution > 0", name="slam_map_resolution"),
        CheckConstraint("width > 0 AND height > 0", name="slam_map_size"),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    robot_id: Mapped[int] = mapped_column(ForeignKey("robots.id"))
    park_id: Mapped[int] = mapped_column(ForeignKey("parks.id"))
    name: Mapped[str] = mapped_column(Text)  # 로봇 쪽 지도 폴더 이름 (예: room_04)
    resolution: Mapped[float] = mapped_column(Double)  # 한 칸 크기 (m)
    origin_x: Mapped[float] = mapped_column(Double)  # 그림 왼쪽 아래 칸의 SLAM 좌표
    origin_y: Mapped[float] = mapped_column(Double)
    origin_yaw: Mapped[float] = mapped_column(Double, default=0, server_default="0")
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    negate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    occupied_thresh: Mapped[float] = mapped_column(Double)
    free_thresh: Mapped[float] = mapped_column(Double)
    image: Mapped[bytes] = mapped_column(LargeBinary)  # 로봇이 보낸 map.pgm 그대로 (수십 KB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# 지도 한 장에서 만든 금지구역 한 벌 (자동 후보 auto, 에이전트 검토 agent, 관리자가 고친 manual)
class KeepoutZone(Base):
    __tablename__ = "keepout_zones"
    __table_args__ = (
        # 로봇별로 적용 중인 금지구역을 찾는 조회용이에요.
        Index("ix_keepout_zones_robot_status", "robot_id", "status"),
        CheckConstraint("source IN ('auto', 'agent', 'manual')", name="keepout_zone_source"),
        CheckConstraint("status IN ('proposed', 'applied', 'dismissed', 'replaced')", name="keepout_zone_status"),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    slam_map_id: Mapped[int] = mapped_column(ForeignKey("slam_maps.id", ondelete="CASCADE"))
    robot_id: Mapped[int] = mapped_column(ForeignKey("robots.id"))
    source: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="proposed")
    # 금지 사각형 목록 (SLAM 좌표 m): [{"x0", "x1", "y0", "y1"}, ...]
    rects: Mapped[list] = mapped_column(DOCUMENT, default=list, server_default=text("'[]'"))
    blocked_cells: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 막히는 빈 바닥 칸 수
    # 에이전트가 검토해서 만든 금지구역이면 그 실행과 관리자에게 보여 줄 설명이에요 (source=agent)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id"))
    summary: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
