"""금지구역 검토 에이전트를 room_04 지도로 돌려 보는 실험이에요 (지도 후처리 설계 2단계).

코드만 만든 후보(auto)와 에이전트가 고친 제안(agent)을 로봇이 실제로 쓰는 keepout과 비교해요.
공용 DB는 쓰지 않아요 (테스트처럼 메모리 SQLite). LLM·Langfuse 키는 server/.env에서 읽어요.

실행 (server 폴더에서):
    python -m pytest scripts/keepout_experiment.py -p no:cacheprovider -q -s
    환경 변수: EXPERIMENT_REPEAT=3  EXPERIMENT_OUT=결과 폴더  EXPERIMENT_ID=이름
결과는 실행마다 한 줄씩 results.jsonl에 쌓여요.
"""

import base64
import json
import os
import sys
import time
from datetime import UTC, datetime
from math import cos, radians
from pathlib import Path
from types import SimpleNamespace

SERVER = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("EXPERIMENT_OUT", SERVER.parent / "members" / "han-hyewon" / "map-keepout"))
EXPERIMENT_ID = os.environ.get("EXPERIMENT_ID", datetime.now().strftime("%Y%m%d-%H%M"))
REPEAT = int(os.environ.get("EXPERIMENT_REPEAT", "3"))

# app을 import 하기 전에: DB 주소는 가짜로 둬요. 실제로는 메모리 SQLite만 써요
os.environ["DATABASE_URL"] = "postgresql://experiment:experiment@localhost:5432/experiment"
os.environ.setdefault("LLM_TIMEOUT_SECONDS", "60")
sys.path.insert(0, str(SERVER))

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.agent import keepout_reviewer, llm, tracing  # noqa: E402
from app.models import AgentStep, KeepoutZone, Park, Robot  # noqa: E402
from app.services import map_keepout as mk  # noqa: E402
from app.services import slam_maps  # noqa: E402
from tests import patrol_fixtures  # noqa: E402
from tests.patrol_fixtures import choose  # noqa: E402

setup_client = patrol_fixtures.setup_client
ROOM = SERVER / "tests" / "data" / "room_04"
INFO = mk.MapInfo(0.05, -1.19, -1.89)
METERS_PER_LAT = 111195.0

# 순찰 지점이 있는 상황: 가운데 통로, 오른쪽 2·3번째 줄 사이 통로, 맨 위 빈 바닥
POINTS = {"가운데 통로": (3.1, 5.0), "오른쪽 줄 사이": (5.5, 5.2), "앞쪽 빈 바닥": (3.0, 7.5)}
SCENARIOS = {"no_points": None, "with_points": POINTS}


def geo(x: float, y: float) -> dict:
    """SLAM (x, y)를 기준점 (37.5, 127.0) = (0, 0)에서 1m = 1m로 위경도로 바꿔요."""
    return {"latitude": 37.5 + y / METERS_PER_LAT, "longitude": 127.0 + x / (METERS_PER_LAT * cos(radians(37.5)))}


def setup(client, db, points) -> Robot:
    park = choose(client)
    record = db.get(Park, int(park["id"]))
    record.anchor_points = [
        {"lat": 37.5, "lng": 127.0, "slam_x": 0.0, "slam_y": 0.0},
        {"lat": 37.5 + 100 / METERS_PER_LAT, "lng": 127.0, "slam_x": 0.0, "slam_y": 100.0},
    ]
    robot = Robot(name="A", serial_no="exp", park_id=record.id, assigned_at=datetime.now(UTC))
    db.add(robot)
    db.commit()
    if points:
        config = {
            "station": geo(0.0, 0.0),
            "points": [
                {"id": f"p{i}", "name": name, "position": geo(*xy)} for i, (name, xy) in enumerate(points.items())
            ],
            "schedule": [{"id": "s1", "time": "10:00", "label": "오전 순찰", "on": True, "repeat": "weekdays"}],
        }
        response = client.put(f"/route?robotId={robot.id}", json=config)
        assert response.status_code == 200, response.text
    return robot


@pytest.fixture(autouse=True)
def usage(monkeypatch):
    """LLM 토큰 수를 셀게요."""
    counts = {"input": 0, "output": 0, "calls": 0}
    original = llm.respond

    def counted(*args, **kwargs):
        response = original(*args, **kwargs)
        if response is not None and response.usage is not None:
            counts["input"] += response.usage.input_tokens
            counts["output"] += response.usage.output_tokens
            counts["calls"] += 1
        return response

    monkeypatch.setattr(llm, "respond", counted)
    return counts


@pytest.mark.parametrize("rep", range(REPEAT))
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_review(setup_client, usage, scenario, rep):
    if not llm.available():
        pytest.skip("server/.env에 LLM 키가 없어요")
    client, db = setup_client
    robot = setup(client, db, SCENARIOS[scenario])
    body = SimpleNamespace(
        name="room_04",
        resolution=0.05,
        origin=[-1.19, -1.89, 0.0],
        negate=0,
        occupiedThresh=0.65,
        freeThresh=0.25,
        image=base64.b64encode((ROOM / "map.pgm").read_bytes()).decode(),
    )
    uploaded = slam_maps.upload(db, robot, body)
    zone = db.get(KeepoutZone, int(uploaded["keepout"]["id"]))
    run_id = int(uploaded["reviewRunId"])

    started = time.time()
    from app.models import AgentRun

    run = keepout_reviewer.run_review(db, robot, zone, run=db.get(AgentRun, run_id))
    seconds = time.time() - started
    tracing.flush()

    grid = mk.to_grid(mk.read_pgm((ROOM / "map.pgm").read_bytes()), INFO)
    floor = mk.room_floor(grid)
    answer = mk.read_pgm((ROOM / "keepout.pgm").read_bytes()) < 128
    agent = db.scalar(select(KeepoutZone).where(KeepoutZone.agent_run_id == run.id))
    steps = list(db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq)))
    saved = next((s for s in steps if s.tool == "save_keepout" and "error" not in s.output), None)

    def iou(rects):
        return round(mk.overlap(mk.rasterize(rects, grid.shape, INFO), answer, floor), 3)

    row = {
        "experiment": EXPERIMENT_ID,
        "scenario": scenario,
        "rep": rep,
        "status": run.status,
        "summary": run.summary,
        "auto_iou": iou(zone.rects),
        "agent_iou": iou(agent.rects) if agent else None,
        "changes": saved.output["applied"] if saved else None,
        "explanation": agent.summary if agent else None,
        "tools": [s.tool for s in steps if s.tool],
        "errors": [s.output["error"] for s in steps if s.tool and "error" in s.output],
        "llm_calls": usage["calls"],
        "input_tokens": usage["input"],
        "output_tokens": usage["output"],
        "seconds": round(seconds, 1),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "agent-results.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, ensure_ascii=False))
    assert run.status == "done"
