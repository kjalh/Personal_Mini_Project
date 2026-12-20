"""SLAM 지도 올리기와 금지구역 적용 요청 형식이에요."""

from typing import Annotated

from pydantic import Field, model_validator

from app.schemas.robot_protocol import Finite, Input

Coordinate = Annotated[float, Field(ge=-10000, le=10000, allow_inf_nan=False)]


class SlamMapUpload(Input):
    """로봇이 map.yaml 값과 map.pgm(base64)을 함께 보내요."""

    name: str = Field(min_length=1, max_length=100)  # 로봇 쪽 지도 폴더 이름 (예: room_04)
    resolution: Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]
    origin: list[Finite] = Field(min_length=2, max_length=3)
    negate: int = Field(default=0, ge=0, le=1)
    occupiedThresh: Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)] = 0.65
    freeThresh: Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)] = 0.25
    image: str = Field(min_length=1)  # map.pgm 파일 내용 (base64)


class KeepoutRect(Input):
    """금지 사각형 하나 (SLAM 좌표 m)."""

    x0: Coordinate
    x1: Coordinate
    y0: Coordinate
    y1: Coordinate

    @model_validator(mode="after")
    def _ordered(self):
        if self.x0 >= self.x1 or self.y0 >= self.y1:
            raise ValueError("x0 < x1, y0 < y1 이어야 해요")
        return self


class KeepoutApply(Input):
    """비워 두면 후보 그대로 적용해요. rects를 주면 고친 사각형으로 적용해요."""

    rects: list[KeepoutRect] | None = Field(default=None, max_length=100)
