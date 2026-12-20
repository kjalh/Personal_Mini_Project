"""로봇 debug_frame 수신, REST 조회, 앱 WebSocket(/ws/robots/{id}/debug-frame) 중계를 검증해요."""

import base64

import pytest

from app.services import robot_debug_frames
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare
from tests.robot_live_paths_test import connect, hello

setup_client = patrol_fixtures.setup_client


@pytest.fixture(autouse=True)
def clear_frames():
    robot_debug_frames._latest.clear()
    yield
    robot_debug_frames._latest.clear()


def sample_debug_frame(track_id=19, phase="confirming"):
    return message(
        "debug_frame",
        {
            "stamp": {"sec": 1797210900, "nanosec": 123000000},
            "frame_id": "map",
            "image_frame_id": "depth_cam_color_optical_frame",
            "image_width": 640,
            "image_height": 360,
            "jpeg": base64.b64encode(b"\xff\xd8fake-jpeg\xff\xd9").decode("ascii"),
            "active_track_id": track_id,
            "tracks": [
                {
                    "track_id": track_id,
                    "class_id": 1,
                    "class_name": "plastic",
                    "confidence": 0.76,
                    "bbox": [320, 120, 480, 260],
                    "depth_m": 0.24,
                    "depth_sample_ratio": 0.84,
                    "observed": True,
                    "last_seen": {"sec": 1797210900, "nanosec": 100000000},
                    "position": {"x": 4.21, "y": 0.12, "z": 0.04},
                }
            ],
            "robot_state": "working",
            "phase": phase,
            "phase_detail": "정지 재확인 중 (track=19)",
            "telemetry": {
                "battery_voltage": 10.62,
                "lidar_healthy": True,
                "servo_ready": True,
                "motion_block_reason": None,
            },
        },
    )


def test_debug_frame_is_stored_and_served_via_rest_and_ws(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    token = client.headers["Authorization"].removeprefix("Bearer ")

    with connect(client, robot) as robot_ws:
        hello(robot_ws)
        robot_ws.send_json(sample_debug_frame())
        # debug_frame에는 답이 없어, ok 응답이 오는 hello로 앞선 처리 완료를 동기화해요.
        hello(robot_ws)

        res = client.get(f"/robots/{robot.id}/debug-frame")
        assert res.status_code == 200, res.text
        frame = res.json()["frame"]
        assert frame["active_track_id"] == 19
        assert frame["phase"] == "confirming"
        assert frame["telemetry"]["lidar_healthy"] is True
        assert frame["tracks"][0]["bbox"] == [320, 120, 480, 260]

        with client.websocket_connect(f"/ws/robots/{robot.id}/debug-frame") as app_ws:
            app_ws.send_json({"token": token})
            snap = app_ws.receive_json()
            assert snap["robot_id"] == robot.id
            assert snap["frame"]["phase"] == "confirming"

    # 로봇이 연결을 끊으면 오래된 프레임은 비워져요.
    res_after = client.get(f"/robots/{robot.id}/debug-frame")
    assert res_after.status_code == 200
    assert res_after.json()["frame"] is None
