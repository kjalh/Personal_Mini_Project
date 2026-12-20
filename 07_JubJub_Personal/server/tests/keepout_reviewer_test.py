"""금지구역 검토 에이전트(2단계)를 검증해요: 검토용 숫자 계산, 고치기 적용, 가짜 LLM으로 도는 실행, API.

room_04 자동 후보에서 1번(오른쪽 맨 위 줄)과 3번(오른쪽 둘째 줄) 사이가 0.3m라 로봇이 못 지나가요.
로봇이 실제로 쓰는 금지구역은 이 통로가 0.55m예요. 3번 위쪽을 0.15m 줄이면 점 3개(4.7%)만 빠지고 0.45m가 돼요.
"""

import base64
import json
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import select

from app.agent import keepout_reviewer, llm
from app.agent.keepout_reviewer import INSTRUCTIONS, TOOLS
from app.models import AgentRun, AgentStep, KeepoutZone, Park
from app.services import keepout_review as kr
from app.services import map_keepout as mk
from app.services import slam_maps
from tests.advisor_test import tool_call
from tests.patrol_fixtures import config
from tests.slam_maps_test import (
    ROOM,
    ROOM_INFO,
    prepare,
    robot_headers,
    room_grid,
    setup_client,
    upload_body,
)

__all__ = ["setup_client"]
SQUARE = mk.MapInfo(0.05, 0, 0)


def room() -> tuple[mk.Grid, object, dict[int, dict]]:
    grid = room_grid()
    return grid, mk.small_dots(grid), kr.numbered(mk.find_zones(grid))


# ---------- 검토용 숫자 ----------


def test_overview_shows_narrow_aisle_and_open_preview():
    grid, dots, zones = room()
    view = kr.overview(grid, dots, zones, [])
    assert [c["id"] for c in view["candidates"]] == list(range(1, 9))
    narrow = [g for g in view["gaps"] if not g["robot_can_pass"]]
    assert narrow == [
        {
            "between": [1, 3],
            "direction": "위아래",
            "width_m": 0.3,
            "robot_can_pass": False,
            "open_aisle": {
                "old_width_m": 0.3,
                "trimmed": 3,
                "side": "위",
                "trim_m": 0.15,
                "lost_dots": 3,
                "dots_left": 61,
                "lost_percent": 4.7,
                "new_width_m": 0.45,
            },
        }
    ]
    # 이미 0.45m인 틈은 넓히기 미리보기를 붙이지 않아요 (0.4499… 반올림)
    assert all("open_aisle" not in g for g in view["gaps"] if g["width_m"] >= kr.OPEN_AISLE_WIDTH)
    assert view["places"] == [] and view["blocked_floor_m2"] > 0


def test_apply_changes_open_drop_merge():
    grid, dots, zones = room()
    applied = kr.apply_changes(
        grid,
        dots,
        zones,
        [{"op": "open_aisle", "between": [1, 3]}, {"op": "drop", "id": 8}, {"op": "merge", "ids": [2, 4]}],
    )
    new, done = applied
    assert new[3]["y1"] == pytest.approx(zones[3]["y1"] - 0.15)
    assert 8 not in new and 4 not in new
    assert new[2] == {
        "x0": min(zones[2]["x0"], zones[4]["x0"]),
        "x1": max(zones[2]["x1"], zones[4]["x1"]),
        "y0": zones[4]["y0"],
        "y1": zones[2]["y1"],
    }
    assert [d["op"] for d in done] == ["open_aisle", "drop", "merge"]
    assert done[1] == {"op": "drop", "id": 8, "dots": kr.candidates(grid, dots, zones)[7]["dots"]}
    assert kr.describe(done).startswith(
        "1·3번 사이 통로를 0.3m에서 0.45m로 넓혔어요 (3번 위쪽 0.15m를 줄여 점 3개, 4.7%가"
    )
    assert kr.describe([]) == "자동 후보를 고치지 않았어요."


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ("open", "30개 이하의 목록"),
        ([{"op": "move", "id": 1}], "op는 open_aisle, drop, merge"),
        ([{"op": "drop", "ids": [1]}], 'drop는 "id": a 모양'),
        ([{"op": "merge", "ids": [1, 1]}], 'merge는 "ids": [a, b] 모양'),
        ([{"op": "open_aisle", "between": [1, True]}], "open_aisle는"),
        ([{"op": "drop", "id": 99}], "99번 후보가 없어요"),
        ([{"op": "drop", "id": 3}, {"op": "open_aisle", "between": [1, 3]}], "2번째: 3번 후보가 없어요"),
        ([{"op": "open_aisle", "between": [1, 4]}], "1번과 4번은 마주 보지 않아요"),
        ([{"op": "open_aisle", "between": [2, 4]}], "이미 0.50m라 넓힐 필요가 없어요"),
    ],
)
def test_apply_changes_errors(changes, error):
    grid, dots, zones = room()
    result = kr.apply_changes(grid, dots, zones, changes)
    assert error in result["error"]


def test_places_inside_and_reachable():
    """0.2m 틈(로봇 지름 0.32m보다 좁음)에 있는 지점은 못 가고, 0.45m로 넓히면 갈 수 있어요."""
    img = np.full((60, 60), 254, np.uint8)  # 3m × 3m 빈 방
    img[0, :] = img[-1, :] = img[:, 0] = img[:, -1] = 0
    grid = mk.to_grid(img, SQUARE)
    zones = kr.numbered(
        [{"x0": 0.75, "x1": 2.25, "y0": 1.8, "y1": 2.2}, {"x0": 0.75, "x1": 2.25, "y0": 1.2, "y1": 1.6}]
    )
    spots = [
        {"name": "분리수거장", "kind": "station", "x": 0.3, "y": 0.3},
        {"name": "틈", "kind": "point", "x": 1.5, "y": 1.7},
        {"name": "책상 위", "kind": "point", "x": 1.5, "y": 2.0},
        {"name": "빈 바닥", "kind": "point", "x": 2.6, "y": 2.6},
    ]
    before = {p["name"]: p for p in kr.places(grid, zones, spots)}
    assert before["분리수거장"]["reachable"] and before["빈 바닥"]["reachable"]
    assert not before["틈"]["reachable"] and before["틈"]["inside"] is None
    assert before["책상 위"]["inside"] == 1

    opened, done = kr.apply_changes(grid, grid.occupied, zones, [{"op": "open_aisle", "between": [1, 2]}])
    assert done[0]["new_width_m"] == kr.OPEN_AISLE_WIDTH
    after = {p["name"]: p for p in kr.places(grid, opened, spots)}
    assert after["틈"]["reachable"]


# ---------- 에이전트 실행 (가짜 LLM) ----------


class FakeLLM:
    """정해 둔 응답을 차례로 돌려줘요. None이면 LLM 실패를 흉내 내요."""

    def __init__(self, monkeypatch, *turns):
        self.turns = list(turns)
        self.seen: list[list] = []
        monkeypatch.setattr(llm, "respond", self)

    def __call__(self, instructions, input_items, tools):
        assert instructions == INSTRUCTIONS and tools is TOOLS
        self.seen.append(list(input_items))
        turn = self.turns.pop(0)
        if turn is None:
            return None
        if isinstance(turn, str):
            return SimpleNamespace(output=[SimpleNamespace(type="message")], output_text=turn)
        return SimpleNamespace(output=list(turn), output_text="")


OPEN = [{"op": "open_aisle", "between": [1, 3]}]


def uploaded(client, db):
    robot = prepare(client, db)
    response = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot))
    assert response.status_code == 201, response.text
    assert response.json()["reviewRunId"] is None  # 테스트에는 LLM 키가 없어서 검토를 시작하지 않아요
    return robot, db.get(KeepoutZone, int(response.json()["keepout"]["id"]))


def steps(db, run) -> list[AgentStep]:
    return list(db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq)))


def test_review_full_flow_saves_agent_proposal(setup_client, monkeypatch):
    client, db = setup_client
    robot, auto = uploaded(client, db)
    fake = FakeLLM(
        monkeypatch,
        [tool_call("check_changes", "c1", why="좁은 통로를 열어 보려고요", changes=OPEN)],
        [
            tool_call(
                "save_keepout", "c2", why="점이 조금만 빠져요", changes=OPEN, summary="의자 다리 몇 개 때문이에요."
            )
        ],
        [tool_call("finish", "c3", why="저장했어요", summary="통로 하나를 열었어요")],
    )
    run = keepout_reviewer.run_review(db, robot, auto)

    assert run.kind == "keepout" and run.status == "done" and run.summary == "통로 하나를 열었어요"
    basics = json.loads(fake.seen[0][0]["content"])
    assert set(basics) == {"map", "robot", "candidates", "gaps", "places", "blocked_floor_m2"}
    assert basics["robot"] == {"diameter_m": 0.32, "open_aisle_m": 0.45}

    log = steps(db, run)
    assert [s.step_type for s in log] == ["collect", "validate", "propose", "decide"]
    assert log[0].title == "금지구역 후보 8개와 로봇이 못 지나가는 틈 1개를 봤어요"
    assert log[1].title == "고치기 1개를 적용해 보면 후보 8개, 로봇이 못 지나가는 틈 0개예요"
    assert log[1].reason == "좁은 통로를 열어 보려고요" and "why" not in log[1].input
    assert log[2].title.startswith("금지구역 8개를 제안으로 저장했어요. 1·3번 사이 통로를")

    agent = db.scalar(select(KeepoutZone).where(KeepoutZone.agent_run_id == run.id))
    assert (agent.source, agent.status, agent.slam_map_id) == ("agent", "proposed", auto.slam_map_id)
    assert agent.summary.startswith("1·3번 사이 통로를 0.3m에서 0.45m로 넓혔어요") and agent.summary.endswith(
        "의자 다리 몇 개 때문이에요."
    )
    assert agent.blocked_cells < auto.blocked_cells
    db.refresh(auto)
    assert auto.status == "replaced"

    # 판단 로그 화면에도 keepout 종류로 보여요
    logs = client.get("/logs?type=keepout").json()
    assert [(log["id"], log["type"], log["title"]) for log in logs] == [
        (str(run.id), "keepout", "통로 하나를 열었어요")
    ]
    assert client.get(f"/logs/{run.id}").json()["steps"][2]["stepType"] == "propose"

    # 관리자 화면: 지도의 금지구역 목록에 에이전트 제안이 설명과 함께 보이고, 적용하면 로봇이 받아요
    latest = client.get(f"/robots/{robot.id}/slam-map").json()
    assert latest["review"] == {
        "runId": str(run.id),
        "trigger": "manual",
        "status": "done",
        "summary": "통로 하나를 열었어요",
        "startedAt": latest["review"]["startedAt"],
    }
    keepouts = latest["keepouts"]
    assert [(k["source"], k["status"]) for k in keepouts] == [("agent", "proposed"), ("auto", "replaced")]
    assert keepouts[0]["summary"] == agent.summary and keepouts[0]["runId"] == str(run.id)
    assert client.post(f"/robots/{robot.id}/keepouts/{agent.id}/apply").json()["status"] == "applied"
    got = client.get("/robot/keepout", headers=robot_headers(robot)).json()
    assert got["keepoutId"] == str(agent.id)
    mask = mk.read_pgm(base64.b64decode(got["pgm"])) == 0
    answer = mk.read_pgm((ROOM / "keepout.pgm").read_bytes()) < 128
    floor = mk.room_floor(room_grid())
    auto_mask = mk.rasterize(auto.rects, mask.shape, ROOM_INFO)
    assert mk.overlap(mask, answer, floor) > mk.overlap(auto_mask, answer, floor)  # 사람이 만든 것과 더 가까워져요


def test_review_again_starts_from_auto_candidates(setup_client, monkeypatch):
    """에이전트 제안을 다시 검토해도 자동 후보 번호(웹 지도 번호)로 시작하고, 저장하면 그 제안을 대체해요."""
    client, db = setup_client
    robot, auto = uploaded(client, db)
    FakeLLM(
        monkeypatch,
        [tool_call("save_keepout", "c1", why="열어요", changes=OPEN, summary="의자 다리예요.")],
        [tool_call("finish", "c2", why="끝", summary="끝났어요")],
    )
    first = keepout_reviewer.run_review(db, robot, auto)
    agent = db.scalar(select(KeepoutZone).where(KeepoutZone.agent_run_id == first.id))

    fake = FakeLLM(
        monkeypatch,
        [tool_call("save_keepout", "c3", why="그대로 둬요", changes=[], summary="다시 봐도 같아요.")],
        [tool_call("finish", "c4", why="끝", summary="끝났어요")],
    )
    second = keepout_reviewer.run_review(db, robot, agent)
    basics = json.loads(fake.seen[0][0]["content"])
    keys = ("x0", "y0", "x1", "y1")
    assert [{k: c[k] for k in keys} for c in basics["candidates"]] == [{k: r[k] for k in keys} for r in auto.rects]
    assert [g["between"] for g in basics["gaps"] if not g["robot_can_pass"]] == [[1, 3]]
    again = db.scalar(select(KeepoutZone).where(KeepoutZone.agent_run_id == second.id))
    assert again.rects == auto.rects and again.status == "proposed"
    db.refresh(agent)
    assert agent.status == "replaced"


def test_review_reports_tool_errors_and_saves_once(setup_client, monkeypatch):
    client, db = setup_client
    robot, auto = uploaded(client, db)
    FakeLLM(
        monkeypatch,
        [
            tool_call("check_changes", "c1", why="잘못 불러요", changes=[{"op": "drop", "id": 99}]),
            tool_call("move_desk", "c2", why="없는 도구"),
            SimpleNamespace(type="function_call", name="check_changes", call_id="c3", arguments="[1]"),
            tool_call("save_keepout", "c4", why="설명 없이", changes=[]),
        ],
        [
            tool_call("save_keepout", "c5", why="그대로 둬요", changes=[], summary="고칠 곳이 없어요."),
            tool_call("save_keepout", "c6", why="또 저장", changes=[], summary="또요"),
        ],
        "검토를 마쳤어요",
    )
    run = keepout_reviewer.run_review(db, robot, auto)
    log = steps(db, run)
    errors = [s.output.get("error", "") for s in log[1:]]
    assert "99번 후보가 없어요" in errors[0]
    assert errors[1].startswith("없는 도구예요")
    assert errors[2] == "도구 인자는 JSON 객체여야 해요"
    assert errors[3].startswith("summary:")
    assert errors[4] == ""
    assert errors[5] == "이번 실행에서 이미 저장했어요. finish로 마무리해요"
    assert run.status == "done" and run.summary == "검토를 마쳤어요"
    saved = list(db.scalars(select(KeepoutZone).where(KeepoutZone.source == "agent")))
    assert len(saved) == 1 and saved[0].rects == auto.rects
    assert saved[0].summary == "자동 후보를 고치지 않았어요. 고칠 곳이 없어요."


def test_review_does_not_overwrite_decision_made_meanwhile(setup_client, monkeypatch):
    client, db = setup_client
    robot, auto = uploaded(client, db)

    def admin_applies_first(*_args):
        client.post(f"/robots/{robot.id}/keepouts/{auto.id}/apply")
        return SimpleNamespace(
            output=[tool_call("save_keepout", "c1", why="저장", changes=OPEN, summary="열어요.")], output_text=""
        )

    turns = iter(
        [
            admin_applies_first,
            lambda *_: SimpleNamespace(
                output=[tool_call("finish", "c2", why="끝", summary="끝났어요")], output_text=""
            ),
        ]
    )
    monkeypatch.setattr(llm, "respond", lambda *args: next(turns)(*args))
    run = keepout_reviewer.run_review(db, robot, auto)
    assert steps(db, run)[1].output["error"].startswith("그사이 관리자가 이 후보를 처리했어요")
    db.refresh(auto)
    assert auto.status == "applied"
    assert db.scalar(select(KeepoutZone).where(KeepoutZone.source == "agent")) is None


def test_review_without_llm_fails_and_keeps_candidate(setup_client, monkeypatch):
    client, db = setup_client
    robot, auto = uploaded(client, db)
    FakeLLM(monkeypatch, None)
    run = keepout_reviewer.run_review(db, robot, auto)
    assert run.status == "failed" and run.summary == "LLM을 쓸 수 없어서 금지구역을 검토하지 못했어요"
    db.refresh(auto)
    assert auto.status == "proposed"


def test_review_sees_patrol_points_in_slam_coordinates(setup_client, monkeypatch):
    """공원 좌표 기준점과 경로가 있으면 분리수거장·순찰 지점이 places로 들어가요."""
    client, db = setup_client
    robot, auto = uploaded(client, db)
    park = db.get(Park, robot.park_id)
    park.anchor_points = [
        {"lat": 37.5, "lng": 127.0, "slam_x": 0.0, "slam_y": 0.0},
        {"lat": 37.501, "lng": 127.0, "slam_x": 0.0, "slam_y": 111.195},
    ]
    db.commit()
    assert client.put(f"/route?robotId={robot.id}", json=config()).status_code == 200
    basics = keepout_reviewer.collect_basics(keepout_reviewer.prepare(db, robot, auto))
    assert [p["kind"] for p in basics["places"]] == ["station", "point", "point"]
    assert [p["name"] for p in basics["places"]][1:] == ["잔디광장", "벤치"]
    assert basics["places"][0]["x"] == pytest.approx(0.0, abs=0.01)  # 분리수거장이 기준점 (0, 0)이에요


# ---------- API ----------


def test_review_api_starts_background_run(setup_client, monkeypatch):
    client, db = setup_client
    robot, auto = uploaded(client, db)
    assert client.post(f"/robots/{robot.id}/keepouts/{auto.id}/review").json()["code"] == "llm_unavailable"

    started = []
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(
        slam_maps, "review_in_background", lambda run_id, keepout_id: started.append((run_id, keepout_id))
    )
    response = client.post(f"/robots/{robot.id}/keepouts/{auto.id}/review")
    assert response.status_code == 202, response.text
    run = db.get(AgentRun, int(response.json()["runId"]))
    assert (run.kind, run.trigger, run.status) == ("keepout", "manual", "running")
    assert started == [(run.id, auto.id)]

    again = client.post(f"/robots/{robot.id}/keepouts/{auto.id}/review")
    assert again.status_code == 409 and again.json()["code"] == "keepout_review_running"
    assert client.get(f"/robots/{robot.id}/slam-map").json()["review"]["status"] == "running"

    # 30분 넘게 running이면 멈춘 것으로 보고 다시 검토할 수 있어요
    run.started_at = run.started_at - slam_maps.STALE_REVIEW
    db.commit()
    review = client.get(f"/robots/{robot.id}/slam-map").json()["review"]
    assert (review["status"], review["summary"]) == ("failed", "검토가 끝나지 않고 멈췄어요. 다시 검토해 주세요")
    assert client.post(f"/robots/{robot.id}/keepouts/{auto.id}/review").status_code == 202

    # LLM이 있으면 지도를 올릴 때 검토가 자동으로 시작돼요
    response = client.put("/robot/slam-map", json=upload_body(), headers=robot_headers(robot))
    upload_run = db.get(AgentRun, int(response.json()["reviewRunId"]))
    assert upload_run.trigger == "map_upload"
    assert started[-1] == (upload_run.id, int(response.json()["keepout"]["id"]))
    assert len(started) == 3
    decided = client.post(f"/robots/{robot.id}/keepouts/{auto.id}/review")  # 새 지도로 replaced된 후보
    assert decided.status_code == 409 and decided.json()["code"] == "keepout_already_decided"
