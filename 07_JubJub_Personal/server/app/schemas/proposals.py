"""운영 개선 제안 응답이에요 (앱 제안 카드). evidence·change 안의 키는 snake_case 그대로예요."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

ProposalKind = Literal["check_point", "reorder_points", "add_schedule"]
ProposalStatus = Literal["pending", "applied", "dismissed", "expired"]


class ProposalSchema(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Proposal(ProposalSchema):
    id: str
    robot_id: str
    run_id: str  # 이 제안을 만든 실행. GET /logs/{runId}로 판단 과정을 볼 수 있어요
    kind: ProposalKind
    title: str
    summary: str
    reason: str
    evidence: list[dict]
    # check_point {point_id}, reorder_points {order: [point_id...]}, add_schedule {run_at: "HH:MM", repeat}
    change: dict
    status: ProposalStatus
    dismiss_reason: str | None
    created_at: datetime
    decided_at: datetime | None


class GenerateResponse(ProposalSchema):
    run_id: str  # GET /logs/{runId}의 status가 done·failed가 되면 끝난 거예요
    status: Literal["running"]


class DismissInput(ProposalSchema):
    reason: str | None = Field(default=None, max_length=100)  # 무시 사유 (다음 제안 때 에이전트가 참고해요)
