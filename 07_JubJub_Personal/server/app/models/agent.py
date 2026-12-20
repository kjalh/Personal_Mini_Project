"""운영 에이전트의 판단 로그(실행·단계·제안)를 저장해요."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.patrol import DOCUMENT, ID


# 에이전트가 한 번 실행된 기록
class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_runs_park_started", "park_id", "started_at"),
        CheckConstraint("kind IN ('daily_report','reorder','advisor','keepout')", name="agent_run_kind"),
        CheckConstraint("trigger IN ('schedule','patrol_start','manual','map_upload')", name="agent_run_trigger"),
        CheckConstraint("status IN ('running','done','failed')", name="agent_run_status"),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)
    park_id: Mapped[int] = mapped_column(ForeignKey("parks.id"))
    robot_id: Mapped[int | None] = mapped_column(ForeignKey("robots.id"))
    status: Mapped[str] = mapped_column(Text, server_default="running")
    summary: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# 실행 안의 한 단계 (도구를 부른 것도 여기에 남아요)
class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (
        # 한 실행 안에서 단계 순서는 겹치지 않아요. 이 제약이 (run_id, seq) 인덱스도 만들어요.
        UniqueConstraint("run_id", "seq"),
        CheckConstraint("seq >= 0", name="agent_step_seq"),
        CheckConstraint(
            "step_type IN ('collect', 'query', 'validate', 'decide', 'propose', 'report')", name="agent_step_type"
        ),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id"))
    seq: Mapped[int] = mapped_column(Integer)
    step_type: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)  # 앱 판단 로그 목록에 보일 한 줄
    reason: Mapped[str | None] = mapped_column(Text)
    tool: Mapped[str | None] = mapped_column(Text)  # 부른 도구 이름. 도구 없이 한 단계면 비어요.
    input: Mapped[dict] = mapped_column(DOCUMENT, default=dict, server_default=text("'{}'"))
    output: Mapped[dict] = mapped_column(DOCUMENT, default=dict, server_default=text("'{}'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# 에이전트가 낸 제안 (관리자가 적용·무시해요)
class AgentProposal(Base):
    __tablename__ = "agent_proposals"
    __table_args__ = (
        # 로봇별 제안 목록을 상태로 거르는 조회용이에요.
        Index("ix_agent_proposals_robot_status", "robot_id", "status"),
        # 1차 종류만 허용해요. 2차 종류(add_point 등)는 그때 마이그레이션으로 늘려요.
        CheckConstraint("kind IN ('check_point', 'reorder_points', 'add_schedule')", name="agent_proposal_kind"),
        CheckConstraint("status IN ('pending', 'applied', 'dismissed', 'expired')", name="agent_proposal_status"),
    )

    id: Mapped[int] = mapped_column(ID, Identity(always=True), primary_key=True)
    park_id: Mapped[int] = mapped_column(ForeignKey("parks.id"))
    robot_id: Mapped[int] = mapped_column(ForeignKey("robots.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list] = mapped_column(DOCUMENT, default=list, server_default=text("'[]'"))  # 근거 목록
    change: Mapped[dict] = mapped_column(DOCUMENT, default=dict, server_default=text("'{}'"))  # 적용하면 바뀔 내용
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    dismiss_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
