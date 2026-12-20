"""앱 Decision 타입과 같은 판단 로그 응답이에요 (A-08 목록, A-09 상세)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

# 앱 화면에서 쓰는 판단 종류예요. agent_runs.kind를 이 이름으로 바꿔서 돌려줘요.
DecisionType = Literal["report", "reorder", "proposal", "keepout"]


class LogSchema(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class DecisionStep(LogSchema):
    seq: int
    step_type: str  # collect · query · validate · decide · propose · report
    title: str
    reason: str | None
    tool: str | None
    input: dict
    output: dict
    created_at: datetime


class Decision(LogSchema):
    id: str
    type: DecisionType
    time: str  # 시작 시각, 한국 시간 'HH:mm'
    started_at: datetime
    status: Literal["running", "done", "failed"]
    title: str
    details: list[str]  # 단계 제목들 (seq 순서)


class DecisionDetail(Decision):
    steps: list[DecisionStep]
