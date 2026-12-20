"""SLAM 지도와 금지구역(keepout) API예요.

- 로봇용(robot_router): X-Robot-Id와 로봇 토큰(Bearer)으로 인증해요. 사용자 JWT 라우터 밖에 등록해요.
- 관리자용(router): 사용자 JWT 인증 라우터(api.router)에 등록해요.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, Path, Query, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import AppError
from app.models import Robot
from app.routers.patrol import DB, Admin
from app.schemas.slam_maps import KeepoutApply, SlamMapUpload
from app.services import robot_protocol, slam_maps

router = APIRouter(tags=["slam-maps"])
robot_router = APIRouter(tags=["slam-maps"])
ID = Annotated[int, Path(ge=1, le=9223372036854775807)]


def current_robot(
    db: Annotated[Session, Depends(get_db)],
    x_robot_id: Annotated[str, Header()] = "",
    authorization: Annotated[str, Header()] = "",
) -> Robot:
    """WebSocket 연결과 같은 방식으로 로봇을 인증해요."""
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not x_robot_id.isdecimal() or not 0 < int(x_robot_id) <= 9223372036854775807:
        raise AppError(401, "로봇 인증 정보를 확인해 주세요", code="robot_unauthorized")
    try:
        return robot_protocol.authenticate(db, int(x_robot_id), token)
    except AppError as exc:
        raise AppError(401, "로봇 인증 정보를 확인해 주세요", code="robot_unauthorized") from exc


CurrentRobot = Annotated[Robot, Depends(current_robot)]


@robot_router.put("/robot/slam-map", status_code=201, summary="로봇이 SLAM 지도를 올리면 금지구역 후보를 만들어요")
def upload(body: SlamMapUpload, db: DB, robot: CurrentRobot, background_tasks: BackgroundTasks):
    result = slam_maps.upload(db, robot, body)
    if result["reviewRunId"] is not None:  # LLM이 있으면 검토 에이전트가 뒤에서 후보를 검토해요
        background_tasks.add_task(
            slam_maps.review_in_background, int(result["reviewRunId"]), int(result["keepout"]["id"])
        )
    return result


@robot_router.get("/robot/keepout", summary="로봇에 적용된 금지구역 (keepout.yaml 내용 + keepout.pgm base64)")
def robot_keepout(db: DB, robot: CurrentRobot, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return slam_maps.robot_keepout(db, robot)


@router.get("/robots/{robot_id}/slam-map", summary="로봇의 최근 지도와 금지구역 목록")
def latest(robot_id: ID, db: DB, user: Admin):
    return slam_maps.latest(db, user, robot_id)


@router.get("/robots/{robot_id}/slam-maps/{map_id}/preview.png", summary="지도 위에 금지구역을 겹친 그림")
def preview(
    robot_id: ID,
    map_id: ID,
    db: DB,
    user: Admin,
    keepout_id: Annotated[int | None, Query(alias="keepoutId", ge=1)] = None,
):
    png = slam_maps.preview_png(db, user, robot_id, map_id, keepout_id)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post(
    "/robots/{robot_id}/keepouts/{keepout_id}/apply", summary="금지구역 적용 (사각형을 고쳐서 적용할 수도 있어요)"
)
def apply(robot_id: ID, keepout_id: ID, db: DB, user: Admin, body: Annotated[KeepoutApply | None, Body()] = None):
    rects = [r.model_dump() for r in body.rects] if body and body.rects is not None else None
    return slam_maps.apply(db, user, robot_id, keepout_id, rects)


@router.post(
    "/robots/{robot_id}/keepouts/{keepout_id}/review", status_code=202, summary="금지구역 후보를 에이전트가 다시 검토"
)
def review(robot_id: ID, keepout_id: ID, db: DB, user: Admin, background_tasks: BackgroundTasks):
    run = slam_maps.start_review(db, user, robot_id, keepout_id)
    background_tasks.add_task(slam_maps.review_in_background, run.id, keepout_id)
    return {"runId": str(run.id)}


@router.post("/robots/{robot_id}/keepouts/{keepout_id}/dismiss", summary="금지구역 후보 무시")
def dismiss(robot_id: ID, keepout_id: ID, db: DB, user: Admin):
    return slam_maps.dismiss(db, user, robot_id, keepout_id)
