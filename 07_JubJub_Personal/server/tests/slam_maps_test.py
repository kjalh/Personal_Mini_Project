"""SLAM 지도 금지구역 자동 계산과 지도·금지구역 API를 검증해요.

room_04 자료(tests/data/room_04)는 2026-12-11 로봇에서 가져온 강의실 지도와, 사람이 재서 만든 뒤
로봇이 실제로 쓰고 있는 금지구역(keepout.pgm)이에요.
"""

import base64
import hashlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.core.security import create_access_token
from app.models import KeepoutZone, Park, Robot, SlamMap
from app.services import map_keepout as mk
from tests import patrol_fixtures
from tests.patrol_fixtures import choose

setup_client = patrol_fixtures.setup_client
ROOM = Path(__file__).parent / "data" / "room_04"
ROOM_INFO = mk.MapInfo(resolution=0.05, origin_x=-1.19, origin_y=-1.89)
ROBOT_HEADERS = {"Authorization": "Bearer robot-test-token"}


def room_grid() -> mk.Grid:
    return mk.to_grid(mk.read_pgm((ROOM / "map.pgm").read_bytes()), ROOM_INFO)


def pgm(pixels: np.ndarray) -> bytes:
    height, width = pixels.shape
    return f"P5\n{width} {height}\n255\n".encode() + pixels.astype(np.uint8).tobytes()


def desk_rows(aisle_cells: int) -> np.ndarray:
    """벽으로 둘러싼 방에 책상 다리 점 두 줄을 찍어요. 두 줄 사이 빈 줄 수가 aisle_cells예요.

    0.05m 칸, 60×60칸(3m × 3m). 원점이 (0, 0)이라 로봇 시작 자리(SLAM 0, 0)는 왼쪽 아래 칸이에요.
    """
    img = np.full((60, 60), 254, np.uint8)
    img[0, :] = img[-1, :] = img[:, 0] = img[:, -1] = 0
    img[1, 1] = img[-2, 1] = 254
    top = 15
    for row in (top, top + 6, top + 6 + aisle_cells + 1, top + 12 + aisle_cells + 1):
        img[row, 15:45:3] = 0  # 0.15m 간격 다리
    return img


# ---------- 계산 ----------


def test_room_04_matches_hand_made_keepout():
    grid = room_grid()
    zones = mk.find_zones(grid)
    mask = mk.rasterize(zones, grid.shape, ROOM_INFO)
    answer = mk.read_pgm((ROOM / "keepout.pgm").read_bytes()) < 128
    assert len(zones) == 8  # 책상 줄 8개 (왼쪽 4, 오른쪽 4)
    assert mk.overlap(mask, answer, mk.room_floor(grid)) >= 0.75
    # 가운데 세로 통로(x 2.91~3.41)와 맨 위·맨 아래 빈 바닥은 막지 않아요
    xs = ROOM_INFO.origin_x + (np.arange(grid.shape[1]) + 0.5) * ROOM_INFO.resolution
    assert not mask[:, (xs > 2.95) & (xs < 3.35)].any()
    for zone in zones:
        assert zone["x1"] - zone["x0"] > 1.5  # 줄이 잘게 쪼개지지 않아요
        assert -0.1 < zone["y0"] < zone["y1"] < 6.7


def test_aisle_wide_enough_for_robot_splits_rows():
    wide = mk.find_zones(mk.to_grid(desk_rows(aisle_cells=8), mk.MapInfo(0.05, 0, 0)))  # 0.4m 통로
    narrow = mk.find_zones(mk.to_grid(desk_rows(aisle_cells=4), mk.MapInfo(0.05, 0, 0)))  # 0.2m 통로
    assert len(wide) == 2
    assert wide[0]["y0"] - wide[1]["y1"] == pytest.approx(0.4)
    assert len(narrow) == 1


def test_walls_and_dots_outside_room_are_not_keepout():
    img = desk_rows(aisle_cells=8)
    img[:, 50] = 0  # 방을 나누는 벽 (오른쪽은 로봇이 못 가는 다른 방)
    img[10:50:3, 52:58:3] = 0  # 벽 너머 점들
    zones = mk.find_zones(mk.to_grid(img, mk.MapInfo(0.05, 0, 0)))
    assert len(zones) == 2
    assert all(z["x1"] <= 2.5 for z in zones)


def test_unknown_cells_are_not_floor():
    grid = mk.to_grid(np.array([[0, 205, 254]], np.uint8), ROOM_INFO)
    assert grid.occupied.tolist() == [[True, False, False]]
    assert grid.free.tolist() == [[False, False, True]]


def test_keepout_pgm_round_trip_matches_rasterized_mask():
    grid = room_grid()
    zones = mk.find_zones(grid)
    mask = mk.rasterize(zones, grid.shape, ROOM_INFO)
    again = mk.read_pgm(mk.keepout_pgm(mask)) == 0
    assert (again == mask).all()
    assert mk.keepout_yaml(ROOM_INFO)["origin"] == [-1.19, -1.89, 0.0]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"P2\n1 1\n255\n0", r"PGM\(P5\)"),
        (b"P5\n2 2\n255\n\x00", "짧아요"),
        (b"P5\n2000 2000\n255\n", "너무 커요"),
    ],
)
def test_bad_pgm_is_rejected(data, message):
    with pytest.raises(mk.MapError, match=message):
        mk.read_pgm(data)


# ---------- API ----------


def prepare(client, db) -> Robot:
    park = choose(client)
    robot = Robot(name="A", serial_no="map-a", park_id=int(park["id"]), assigned_at=datetime.now(UTC))
    robot.auth_token_hash = hashlib.sha256(b"robot-test-token").hexdigest()
    db.add(robot)
    db.commit()
    return robot


def upload_body(**changes) -> dict:
    return {
        "name": "room_04",
        "resolution": 0.05,
        "origin": [-1.19, -1.89, 0],
        "negate": 0,
        "occupiedThresh": 0.65,
        "freeThresh": 0.25,
        "image": base64.b64encode((ROOM / "map.pgm").read_bytes()).decode(),
    } | changes


def robot_headers(robot) -> dict:
    return {"X-Robot-Id": str(robot.id), **ROBOT_HEADERS}


def test_robot_upload_makes_auto_proposal_and_apply_reaches_robot(setup_client):
    client, db = setup_client
    robot = prepare(client, db)

    response = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot))
    assert response.status_code == 201, response.text
    keepout = response.json()["keepout"]
    assert keepout["status"] == "proposed" and keepout["source"] == "auto"
    assert len(keepout["rects"]) == 8 and keepout["blockedCells"] > 0
    assert client.get("/robot/keepout", headers=robot_headers(robot)).json()["code"] == "keepout_not_found"

    latest = client.get(f"/robots/{robot.id}/slam-map").json()
    assert latest["name"] == "room_04" and (latest["width"], latest["height"]) == (195, 219)
    assert [k["id"] for k in latest["keepouts"]] == [keepout["id"]]

    preview = client.get(f"/robots/{robot.id}/slam-maps/{latest['id']}/preview.png?keepoutId={keepout['id']}")
    assert preview.headers["content-type"] == "image/png"
    assert Image.open(BytesIO(preview.content)).size == (195, 219)

    applied = client.post(f"/robots/{robot.id}/keepouts/{keepout['id']}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "applied"

    got = client.get("/robot/keepout", headers=robot_headers(robot))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["keepoutId"] == keepout["id"] and body["mapName"] == "room_04"
    assert body["yaml"]["image"] == "keepout.pgm" and body["yaml"]["mode"] == "scale"
    mask = mk.read_pgm(base64.b64decode(body["pgm"])) == 0
    assert mask.shape == (219, 195)
    assert (mask == mk.rasterize(keepout["rects"], (219, 195), ROOM_INFO)).all()


def test_admin_can_edit_rects_when_applying(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    first = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot)).json()["keepout"]
    client.post(f"/robots/{robot.id}/keepouts/{first['id']}/apply")

    second = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot)).json()["keepout"]
    rect = {"x0": 0.0, "x1": 1.0, "y0": 0.0, "y1": 0.5}
    edited = client.post(f"/robots/{robot.id}/keepouts/{second['id']}/apply", json={"rects": [rect]}).json()
    assert edited["source"] == "manual" and edited["rects"] == [rect]
    assert 0 < edited["blockedCells"] <= 20 * 10

    assert db.get(KeepoutZone, int(first["id"])).status == "replaced"
    assert client.get("/robot/keepout", headers=robot_headers(robot)).json()["rects"] == [rect]
    bad = client.post(f"/robots/{robot.id}/keepouts/{second['id']}/apply", json={"rects": [rect | {"x1": -1}]})
    assert bad.status_code == 422


def test_new_upload_replaces_old_proposal_and_decided_cannot_change(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    old = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot)).json()["keepout"]
    new = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot)).json()["keepout"]
    assert db.get(KeepoutZone, int(old["id"])).status == "replaced"

    replaced = client.post(f"/robots/{robot.id}/keepouts/{old['id']}/apply")
    assert replaced.status_code == 409 and replaced.json()["code"] == "keepout_already_decided"
    assert client.post(f"/robots/{robot.id}/keepouts/{new['id']}/dismiss").json()["status"] == "dismissed"
    assert client.post(f"/robots/{robot.id}/keepouts/{new['id']}/apply").status_code == 409


def test_robot_auth_and_bad_maps_are_rejected(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    wrong = {"X-Robot-Id": str(robot.id), "Authorization": "Bearer wrong"}
    assert client.put("/robot/slam-map", json=upload_body(), headers=wrong).status_code == 401
    assert (
        client.put("/robot/slam-map", json=upload_body(), headers={"X-Robot-Id": "999", **ROBOT_HEADERS}).json()["code"]
        == "robot_unauthorized"
    )
    assert client.put("/robot/slam-map", json=upload_body()).status_code == 401

    bad_image = client.put("/robot/slam-map", json=upload_body(image="!!!"), headers=robot_headers(robot))
    assert bad_image.status_code == 422 and bad_image.json()["code"] == "invalid_slam_map"
    not_pgm = base64.b64encode(b"not a map").decode()
    response = client.put("/robot/slam-map", json=upload_body(image=not_pgm), headers=robot_headers(robot))
    assert response.status_code == 422 and "PGM" in response.json()["message"]
    assert db.query(SlamMap).count() == 0

    robot.park_id, robot.assigned_at = None, None
    db.commit()
    unassigned = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot))
    assert unassigned.status_code == 409 and unassigned.json()["code"] == "robot_not_assigned"


def test_other_park_admin_cannot_see_or_apply(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    keepout = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot)).json()["keepout"]
    other = {"Authorization": f"Bearer {create_access_token(2)[0]}"}
    # 관리자 2는 승인된 공원이 없어서 막혀요 (담당 공원 확인은 owned_robot이 해요)
    assert client.get(f"/robots/{robot.id}/slam-map", headers=other).status_code in (403, 404)
    assert client.post(f"/robots/{robot.id}/keepouts/{keepout['id']}/apply", headers=other).status_code in (403, 404)
    assert db.get(KeepoutZone, int(keepout["id"])).status == "proposed"
    assert db.get(Park, robot.park_id).user_id == 1
    assert client.get("/robots/999/slam-map").status_code == 404
