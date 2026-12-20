"""앱 DailyReport 타입과 같은 일일 보고 응답이에요."""

from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ReportSchema(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class MaterialCount(ReportSchema):
    material: str
    count: int


class HourlyCount(ReportSchema):
    range: str
    count: int


class UnresolvedItem(ReportSchema):
    kind: Literal["unpickable", "robotError", "missedPoint"]
    title: str
    body: str


class DailyReportResponse(ReportSchema):
    date: str
    summary: str
    pickups: int
    pick_success_rate: float
    patrols: int
    station_visits: int
    by_material: list[MaterialCount]
    hourly: list[HourlyCount]
    unresolved: list[UnresolvedItem]
    check_points: list[str]
