"""SLAM 지도 올리기와 금지구역(keepout) 후보·적용을 다뤄요.

흐름: 로봇이 지도를 올리면 서버가 금지구역 후보(proposed)를 만들어요 → 관리자가 지도에 겹쳐 보고
적용(applied)하거나 무시(dismissed)해요 → 로봇은 Nav2를 켜기 전에 적용된 금지구역을 받아 써요.
계산은 map_keepout이 하고, 여기서는 저장·권한·상태만 다뤄요.

LLM이 설정돼 있으면 지도를 올린 뒤 금지구역 검토 에이전트(agent/keepout_reviewer)가 뒤에서 후보를 검토해
고친 제안(source=agent)을 새로 만들어요. 관리자는 검토 다시 하기도 부를 수 있어요.
"""

import base64
import binascii
import io
import logging
from datetime import UTC, datetime, timedelta

import numpy as np
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent import keepout_reviewer, llm, logbook
from app.agent.stats import utc
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.models import AgentRun, KeepoutZone, Robot, SlamMap, User
from app.services import map_keepout
from app.services.map_keepout import MapError, MapInfo
from app.services.patrol import transaction
from app.services.robot_api import owned_robot

logger = logging.getLogger(__name__)

# base64로 받은 지도 그림의 최대 크기예요 (1000×1000칸 PGM이 약 1MB).
MAX_IMAGE_BYTES = 1_100_000
# 이보다 오래 running인 검토는 서버가 멈춰 남은 것으로 보고 새 검토를 막지 않아요
STALE_REVIEW = timedelta(minutes=30)


# ---------- 로봇 ----------


def upload(db: Session, robot: Robot, body) -> dict:
    """로봇이 올린 지도를 저장하고 자동 금지구역 후보를 만들어요. 이 로봇의 이전 후보는 replaced가 돼요."""
    if robot.park_id is None:
        raise AppError(409, "공원에 배정된 로봇만 지도를 올릴 수 있어요", code="robot_not_assigned")
    image = _decode(body.image)
    info = MapInfo(
        resolution=body.resolution,
        origin_x=body.origin[0],
        origin_y=body.origin[1],
        negate=body.negate,
        occupied_thresh=body.occupiedThresh,
        free_thresh=body.freeThresh,
    )
    try:
        grid = map_keepout.to_grid(map_keepout.read_pgm(image), info)
        zones = map_keepout.find_zones(grid)
    except MapError as exc:
        raise AppError(422, str(exc), code="invalid_slam_map") from exc
    height, width = grid.shape
    try:
        slam_map = SlamMap(
            robot_id=robot.id,
            park_id=robot.park_id,
            name=body.name,
            resolution=info.resolution,
            origin_x=info.origin_x,
            origin_y=info.origin_y,
            origin_yaw=body.origin[2] if len(body.origin) > 2 else 0.0,
            width=width,
            height=height,
            negate=info.negate,
            occupied_thresh=info.occupied_thresh,
            free_thresh=info.free_thresh,
            image=image,
        )
        db.add(slam_map)
        db.flush()
        db.execute(
            update(KeepoutZone)
            .where(KeepoutZone.robot_id == robot.id, KeepoutZone.status == "proposed")
            .values(status="replaced")
        )
        zone = KeepoutZone(
            slam_map_id=slam_map.id,
            robot_id=robot.id,
            source="auto",
            status="proposed",
            rects=zones,
            blocked_cells=_blocked(grid, zones),
        )
        db.add(zone)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError(503, "지도를 저장하지 못했어요. 잠시 뒤 다시 올려 주세요", code="slam_map_save_failed") from exc
    run = None
    if llm.available():
        run = logbook.start_run(db, kind="keepout", trigger="map_upload", park_id=robot.park_id, robot_id=robot.id)
    return {
        "mapId": str(slam_map.id),
        "keepout": _zone_response(zone),
        "reviewRunId": str(run.id) if run is not None else None,
    }


def robot_keepout(db: Session, robot: Robot) -> dict:
    """로봇에 적용된 가장 최근 금지구역을 keepout.yaml 내용과 keepout.pgm(base64)으로 돌려줘요."""
    zone = db.scalar(
        select(KeepoutZone)
        .where(KeepoutZone.robot_id == robot.id, KeepoutZone.status == "applied")
        .order_by(KeepoutZone.decided_at.desc(), KeepoutZone.id.desc())
    )
    if zone is None:
        raise AppError(404, "적용된 금지구역이 없어요", code="keepout_not_found")
    slam_map = db.get(SlamMap, zone.slam_map_id)
    info = _info(slam_map)
    mask = map_keepout.rasterize(zone.rects, (slam_map.height, slam_map.width), info)
    return {
        "keepoutId": str(zone.id),
        "mapId": str(slam_map.id),
        "mapName": slam_map.name,
        "width": slam_map.width,
        "height": slam_map.height,
        "rects": zone.rects,
        "yaml": map_keepout.keepout_yaml(info),
        "pgm": base64.b64encode(map_keepout.keepout_pgm(mask)).decode(),
    }


# ---------- 관리자 ----------


@transaction()
def latest(db: Session, user: User, robot_id: int) -> dict:
    """로봇의 가장 최근 지도와 그 지도에서 만든 금지구역 목록(최신순)이에요."""
    robot = owned_robot(db, user, robot_id)
    slam_map = db.scalar(
        select(SlamMap).where(SlamMap.robot_id == robot.id).order_by(SlamMap.created_at.desc(), SlamMap.id.desc())
    )
    if slam_map is None:
        raise AppError(404, "이 로봇이 올린 지도가 없어요", code="slam_map_not_found")
    zones = db.scalars(
        select(KeepoutZone).where(KeepoutZone.slam_map_id == slam_map.id).order_by(KeepoutZone.id.desc())
    )
    return {
        "id": str(slam_map.id),
        "name": slam_map.name,
        "resolution": slam_map.resolution,
        "origin": [slam_map.origin_x, slam_map.origin_y, slam_map.origin_yaw],
        "width": slam_map.width,
        "height": slam_map.height,
        "createdAt": slam_map.created_at,
        "keepouts": [_zone_response(z) for z in zones],
        "review": _review(_last_review(db, robot.id)),
    }


@transaction()
def preview_png(db: Session, user: User, robot_id: int, map_id: int, keepout_id: int | None) -> bytes:
    """지도 위에 금지구역을 빨갛게 겹친 PNG예요. keepout_id가 없으면 지도만 그려요."""
    robot = owned_robot(db, user, robot_id)
    slam_map = _map(db, robot, map_id)
    grid = map_keepout.to_grid(map_keepout.read_pgm(slam_map.image), _info(slam_map))
    shade = np.where(grid.occupied, 0, np.where(grid.free, 255, 205)).astype(np.uint8)
    rgb = np.stack([shade] * 3, axis=-1)
    if keepout_id is not None:
        zone = _zone(db, robot, keepout_id)
        if zone.slam_map_id != slam_map.id:
            raise AppError(404, "이 지도의 금지구역이 아니에요", code="keepout_not_found")
        mask = map_keepout.rasterize(zone.rects, grid.shape, _info(slam_map))
        rgb[mask & ~grid.occupied] = (255, 170, 170)
        rgb[mask & grid.occupied] = (200, 0, 0)
    out = io.BytesIO()
    Image.fromarray(rgb).save(out, format="PNG")
    return out.getvalue()


@transaction(write=True)
def apply(db: Session, user: User, robot_id: int, keepout_id: int, rects: list[dict] | None) -> dict:
    """금지구역을 적용해요. rects를 주면 관리자가 고친 사각형으로 바꿔 적용해요(source=manual).

    이 로봇에 먼저 적용돼 있던 금지구역은 replaced가 돼요. 로봇은 다음에 Nav2를 켤 때 새 금지구역을 받아요.
    """
    robot = owned_robot(db, user, robot_id, lock=True)
    zone = _zone(db, robot, keepout_id)
    if zone.status != "proposed":
        raise AppError(409, "이미 처리된 금지구역이에요", code="keepout_already_decided")
    if rects is not None:
        slam_map = db.get(SlamMap, zone.slam_map_id)
        info = _info(slam_map)
        grid = map_keepout.to_grid(map_keepout.read_pgm(slam_map.image), info)
        zone.rects = rects
        zone.source = "manual"
        zone.blocked_cells = _blocked(grid, rects)
    db.execute(
        update(KeepoutZone)
        .where(KeepoutZone.robot_id == robot.id, KeepoutZone.status == "applied")
        .values(status="replaced")
    )
    _decide(zone, user, "applied")
    db.flush()
    return _zone_response(zone)


def start_review(db: Session, user: User, robot_id: int, keepout_id: int) -> AgentRun:
    """관리자가 검토 다시 하기를 눌렀어요. 실행만 시작해 두고 에이전트는 review_in_background가 돌려요."""
    robot = owned_robot(db, user, robot_id, lock=True)
    zone = _zone(db, robot, keepout_id)
    if zone.status != "proposed":
        db.rollback()
        raise AppError(409, "대기 중인 금지구역 후보만 검토할 수 있어요", code="keepout_already_decided")
    if not llm.available():
        db.rollback()
        raise AppError(503, "LLM이 설정되지 않아 검토할 수 없어요", code="llm_unavailable")
    if _review_running(_last_review(db, robot.id)):
        db.rollback()
        raise AppError(
            409, "이 로봇의 금지구역을 검토하고 있어요. 끝난 뒤 다시 눌러 주세요", code="keepout_review_running"
        )
    return logbook.start_run(db, kind="keepout", trigger="manual", park_id=robot.park_id, robot_id=robot.id)


def review_in_background(run_id: int, keepout_id: int) -> None:
    """응답을 보낸 뒤 새 DB 세션으로 검토 에이전트를 돌려요. 실패는 실행(failed)과 서버 로그에 남아요."""
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        zone = db.get(KeepoutZone, keepout_id)
        robot = db.get(Robot, run.robot_id) if run else None
        if run is None or zone is None or robot is None:
            logger.warning("금지구역 검토 실행을 찾지 못했어요 (run %s)", run_id)
            return
        if zone.status != "proposed":
            logbook.fail_run(db, run, "검토 전에 금지구역 후보가 처리돼서 검토하지 않았어요")
            return
        try:
            keepout_reviewer.run_review(db, robot, zone, run=run)
        except Exception:
            logger.exception("금지구역 검토 실패 (run %s)", run_id)


@transaction(write=True)
def dismiss(db: Session, user: User, robot_id: int, keepout_id: int) -> dict:
    robot = owned_robot(db, user, robot_id, lock=True)
    zone = _zone(db, robot, keepout_id)
    if zone.status != "proposed":
        raise AppError(409, "이미 처리된 금지구역이에요", code="keepout_already_decided")
    _decide(zone, user, "dismissed")
    db.flush()
    return _zone_response(zone)


# ---------- 도우미 ----------


def _decode(text: str) -> bytes:
    if len(text) > MAX_IMAGE_BYTES * 4 // 3 + 4:
        raise AppError(413, "지도 그림이 너무 커요", code="slam_map_too_large")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(422, "지도 그림을 base64로 보내 주세요", code="invalid_slam_map") from exc


def _info(slam_map: SlamMap) -> MapInfo:
    return MapInfo(
        resolution=slam_map.resolution,
        origin_x=slam_map.origin_x,
        origin_y=slam_map.origin_y,
        negate=slam_map.negate,
        occupied_thresh=slam_map.occupied_thresh,
        free_thresh=slam_map.free_thresh,
    )


def _blocked(grid: map_keepout.Grid, rects: list[dict]) -> int:
    """금지구역 때문에 막히는 방 안 빈 바닥 칸 수예요."""
    mask = map_keepout.rasterize(rects, grid.shape, grid.info)
    return int((mask & map_keepout.room_floor(grid)).sum())


def _map(db: Session, robot: Robot, map_id: int) -> SlamMap:
    slam_map = db.get(SlamMap, map_id)
    if slam_map is None or slam_map.robot_id != robot.id:
        raise AppError(404, "이 로봇의 지도를 찾을 수 없어요", code="slam_map_not_found")
    return slam_map


def _zone(db: Session, robot: Robot, keepout_id: int) -> KeepoutZone:
    zone = db.get(KeepoutZone, keepout_id)
    if zone is None or zone.robot_id != robot.id:
        raise AppError(404, "이 로봇의 금지구역을 찾을 수 없어요", code="keepout_not_found")
    return zone


def _last_review(db: Session, robot_id: int) -> AgentRun | None:
    return db.scalar(
        select(AgentRun)
        .where(AgentRun.kind == "keepout", AgentRun.robot_id == robot_id)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
        .limit(1)
    )


def _review_running(run: AgentRun | None) -> bool:
    return run is not None and run.status == "running" and datetime.now(UTC) - utc(run.started_at) < STALE_REVIEW


def _review(run: AgentRun | None) -> dict | None:
    """가장 최근 금지구역 검토예요. 오래 running으로 남은 것은 멈춘 것(failed)으로 보여요."""
    if run is None:
        return None
    stale = run.status == "running" and not _review_running(run)
    return {
        "runId": str(run.id),
        "trigger": run.trigger,
        "status": "failed" if stale else run.status,
        "summary": "검토가 끝나지 않고 멈췄어요. 다시 검토해 주세요" if stale else run.summary,
        "startedAt": run.started_at,
    }


def _decide(zone: KeepoutZone, user: User, status: str) -> None:
    zone.status = status
    zone.decided_by = user.id
    zone.decided_at = datetime.now(UTC)


def _zone_response(zone: KeepoutZone) -> dict:
    return {
        "id": str(zone.id),
        "mapId": str(zone.slam_map_id),
        "source": zone.source,
        "status": zone.status,
        "rects": zone.rects,
        "blockedCells": zone.blocked_cells,
        "summary": zone.summary,
        "runId": str(zone.agent_run_id) if zone.agent_run_id else None,
        "decidedAt": zone.decided_at,
        "createdAt": zone.created_at,
    }
