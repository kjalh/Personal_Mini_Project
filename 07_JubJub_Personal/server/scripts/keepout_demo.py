"""SLAM 지도 금지구역 에이전트 시연 스크립트예요. 로봇과 공용 DB 없이 내 컴퓨터에서 돌려요.

로봇 대신 이 스크립트가 로봇 토큰으로 지도를 올려요. 그러면 서버가 금지구역 후보를 만들고
검토 에이전트(실제 LLM)가 뒤에서 검토해요. 웹(W-05)에서 그 과정을 그대로 보여 줄 수 있어요.
시연 자료는 server/.keepout-demo/ 에만 만들어요 (git에 올라가지 않아요).

시연 DB는 공용 DB와 같은 공원·관리자·로봇으로 만들되, 박줍줍(jubjub33)의 가입은 승인 대기, 줍봇은 미배정이에요.
그래서 "가입 승인하며 로봇 배정 → 지도 후처리 확인" 순서로 찍을 수 있어요 (--approved를 주면 배정된 상태로 시작해요).

순서 (server 폴더에서, 명령 프롬프트(cmd) 기준):
    1. 시연 DB 만들기       .venv\\Scripts\\python scripts\\keepout_demo.py setup --password 비밀번호
    2. 서버 켜기 (새 창)    set DATABASE_URL=sqlite:///./.keepout-demo/demo.db
                            .venv\\Scripts\\python -m uvicorn app.main:app --port 8000
       (PowerShell이면 첫 줄 대신 $env:DATABASE_URL="sqlite:///./.keepout-demo/demo.db")
    3. 웹 켜기 (새 창)      cd ..\\web 다음 npm run dev → http://localhost:5173 에서 admin으로 로그인
    4. 가입 신청에서 박줍줍(학원) 승인하며 줍봇 배정
    5. 로봇 목록 > 줍봇 > 지도   ("아직 올린 지도가 없어요"가 보여요)
    6. 로봇 대신 지도 올리기  .venv\\Scripts\\python scripts\\keepout_demo.py upload
       → 열어 둔 지도 화면에 바로 자동 후보 8개 + "검토 중" 안내 → 15초쯤 뒤 에이전트 제안과 설명이 생겨요
         (웹을 새로 고치면 로그아웃돼요. 새로 고치지 말고 기다려요)
    7. 에이전트 카드에서 적용 (또는 다시 검토)

LLM 키(LLM_API_KEY·LLM_MODEL)는 server/.env 값을 그대로 써요. 없으면 자동 후보까지만 보여요.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
DEMO = SERVER / ".keepout-demo"
DB_URL = "sqlite:///./.keepout-demo/demo.db"  # server 폴더 기준 (경로에 한글이 없게 상대 경로로 써요)
ROBOT_FILE = DEMO / "robot.json"
LOGIN_FILE = DEMO / "login.txt"
ROOM = SERVER / "tests" / "data" / "room_04"
ADMIN_LOGIN = "admin"  # 실제 시연 웹 계정과 같은 아이디
TOKEN_ROBOT = 26  # 지도를 올리는 로봇 (줍봇)
PENDING_LOGIN = "jubjub33"  # 시연에서 가입을 승인할 관리자 (박줍줍). 이 공원 로봇은 미배정으로 둬요

# 공용 DB(Supabase)의 로봇 목록을 옮긴 거예요 (2026-12-14 기준). 공원·관리자·로봇 이름과 id를 맞춰요.
# (공원 id, 목록 id, 공원 이름, 주소, 위도, 경도, 관리자 아이디, 관리자 이름, [(로봇 id, 이름, 일련번호)])
PARKS = [
    (
        2,
        376,
        "역삼장미공원",
        "서울특별시 강남구 · 상세 주소 미등록",
        37.49536685,
        127.044757413134,
        "qotjddnr1109",
        "배성욱",
        [(9, "jub6", "jub6")],
    ),
    (
        9,
        2324,
        "학원",
        "서울특별시 강남구 테헤란로26길 12",
        37.4995153303095,
        127.035987153904,
        "jubjub33",
        "박줍줍",
        [(26, "줍봇", "JR-ORIN-2611-01")],
    ),
    (
        14,
        13,
        "올림픽공원",
        "서울특별시 송파구 방이동 올림픽로 424",
        37.5192729,
        127.121722873374,
        "demo01",
        "김서연",
        [(27, "올림픽공원 새봄", "DEMO-01-01"), (28, "올림픽공원 푸름", "DEMO-01-02")],
    ),
    (
        15,
        17,
        "여의도한강공원",
        "서울특별시 영등포구 여의도동 여의동로 330",
        37.5256731,
        126.936058552838,
        "demo02",
        "이도윤",
        [(29, "여의도한강공원 새봄", "DEMO-02-01"), (30, "여의도한강공원 푸름", "DEMO-02-02")],
    ),
    (
        16,
        20,
        "선유도공원",
        "서울특별시 영등포구 · 상세 주소 미등록",
        37.5434158,
        126.900316633965,
        "demo03",
        "박지우",
        [(31, "선유도공원 새봄", "DEMO-03-01"), (32, "선유도공원 푸름", "DEMO-03-02")],
    ),
    (
        17,
        61,
        "월드컵공원",
        "서울특별시 마포구 · 상세 주소 미등록",
        37.5735977,
        126.870367399778,
        "demo04",
        "최하준",
        [(33, "월드컵공원 새봄", "DEMO-04-01"), (34, "월드컵공원 푸름", "DEMO-04-02")],
    ),
    (
        18,
        138,
        "뚝섬한강공원",
        "서울특별시 광진구 · 상세 주소 미등록",
        37.5298288,
        127.06810984203,
        "demo05",
        "정수빈",
        [(35, "뚝섬한강공원 새봄", "DEMO-05-01"), (36, "뚝섬한강공원 푸름", "DEMO-05-02")],
    ),
    (
        19,
        208,
        "양재시민의숲",
        "서울특별시 서초구 · 상세 주소 미등록",
        37.47027655,
        127.035878835506,
        "demo06",
        "강민준",
        [(37, "양재시민의숲 새봄", "DEMO-06-01"), (38, "양재시민의숲 푸름", "DEMO-06-02")],
    ),
    (
        20,
        231,
        "보라매공원",
        "서울특별시 동작구 신대방동",
        37.49324215,
        126.92047395464,
        "demo07",
        "조예린",
        [(39, "보라매공원 새봄", "DEMO-07-01"), (40, "보라매공원 푸름", "DEMO-07-02")],
    ),
    (
        21,
        388,
        "반포한강공원",
        "서울특별시 서초구 반포동 신반포로11길 40",
        37.508873,
        126.99394353615,
        "demo08",
        "윤시우",
        [(41, "반포한강공원 새봄", "DEMO-08-01"), (42, "반포한강공원 푸름", "DEMO-08-02")],
    ),
]
SPARE_ROBOTS = [(43, "시연 예비 로봇 1", "DEMO-SPARE-01"), (44, "시연 예비 로봇 2", "DEMO-SPARE-02")]


def setup(password: str | None, approved: bool = False) -> None:
    """시연 DB를 새로 만들어요: 총관리자 admin과 공용 DB와 같은 공원·관리자·로봇 (줍봇만 토큰 있음)."""
    os.chdir(SERVER)
    os.environ["DATABASE_URL"] = DB_URL
    sys.path.insert(0, str(SERVER))
    from app.agent import llm
    from app.core.db import Base, SessionLocal, engine
    from app.core.security import hash_password
    from app.models import Park, ParkCatalogEntry, Robot, User

    DEMO.mkdir(exist_ok=True)
    db_file = DEMO / "demo.db"
    if db_file.exists():
        try:
            db_file.unlink()
        except PermissionError:
            raise SystemExit(
                "시연 DB를 서버가 쓰고 있어요. 서버 창에서 Ctrl+C로 서버를 끈 뒤 다시 setup 해 주세요."
            ) from None
    Base.metadata.create_all(engine)

    password = password or f"Demo{secrets.token_hex(5)}7"
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with SessionLocal() as db:
        admin = User(
            login_id=ADMIN_LOGIN,
            password_hash=hash_password(password),
            name="총관리자",
            phone="",
            email=f"{ADMIN_LOGIN}@admin.invalid",
            role="super_admin",
        )
        db.add(admin)
        db.flush()
        robots = []
        for n, (park_id, catalog_id, name, address, lat, lng, login, manager_name, park_robots) in enumerate(PARKS):
            db.add(catalog_entry(ParkCatalogEntry, catalog_id, name, address, lat, lng))
            manager = User(
                login_id=login,
                password_hash=hash_password(password),
                name=manager_name,
                phone=f"0100000{n:04d}",
                email=f"{login}@example.invalid",
            )
            db.add(manager)
            db.flush()
            pending = login == PENDING_LOGIN and not approved
            review = {} if pending else {"status": "approved", "reviewed_by": admin.id, "reviewed_at": now}
            db.add(Park(id=park_id, user_id=manager.id, catalog_id=catalog_id, **review))
            db.flush()
            assign = {} if pending else {"park_id": park_id, "assigned_at": now}
            robots += [
                Robot(id=robot_id, name=robot_name, serial_no=serial, **assign)
                for robot_id, robot_name, serial in park_robots
            ]
        robots += [Robot(id=robot_id, name=name, serial_no=serial) for robot_id, name, serial in SPARE_ROBOTS]
        for robot in robots:
            if robot.id == TOKEN_ROBOT:
                robot.auth_token_hash = hashlib.sha256(token.encode()).hexdigest()
                robot.token_issued_at = now
        db.add_all(robots)
        db.commit()
    robot_id = TOKEN_ROBOT

    ROBOT_FILE.write_text(json.dumps({"robotId": robot_id, "token": token}), encoding="utf-8")
    LOGIN_FILE.write_text(f"{ADMIN_LOGIN}\n{password}\n", encoding="utf-8")
    print("시연 DB를 만들었어요: server/.keepout-demo/demo.db")
    print(f"웹 로그인: 아이디 {ADMIN_LOGIN} / 비밀번호 {password}  (server/.keepout-demo/login.txt에도 있어요)")
    if not approved:
        print("박줍줍(jubjub33) 가입은 승인 대기, 줍봇은 미배정이에요. 웹 가입 신청에서 승인하며 줍봇을 배정해 주세요.")
    if not llm.available():
        print("주의: server/.env에 LLM 키가 없어서 에이전트 검토 없이 자동 후보만 보여요.")
    print("다음: 서버를 켜요 (cmd, server 폴더)")
    print(f"  set DATABASE_URL={DB_URL}")
    print("  .venv\\Scripts\\python -m uvicorn app.main:app --port 8000")


def catalog_entry(model, catalog_id: int, name: str, address: str, lat: float, lng: float):
    """공원 목록 항목이에요. 영역은 중심 둘레 작은 사각형으로 채워요 (시연 화면에는 안 보여요)."""
    d = 0.002
    corner = [(lat - d, lng - d), (lat - d, lng + d), (lat + d, lng + d), (lat + d, lng - d), (lat - d, lng - d)]
    return model(
        id=catalog_id,
        source_key=f"demo:{catalog_id}",
        dataset="demo",
        name=name,
        address=address,
        center_lat=lat,
        center_lng=lng,
        bounds={
            "southWest": {"latitude": lat - d, "longitude": lng - d},
            "northEast": {"latitude": lat + d, "longitude": lng + d},
        },
        area={"outer": [{"latitude": a, "longitude": b} for a, b in corner], "holes": []},
        source_url="https://www.openstreetmap.org/",
        source_license="ODbL-1.0",
        is_active=True,
    )


def read_map_yaml(path: Path) -> dict:
    """map.yaml에서 필요한 값만 읽어요 (pyyaml 없이)."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition(":")
        values[key.strip()] = value.strip()
    return {
        "resolution": float(values["resolution"]),
        "origin": [float(v) for v in values["origin"].strip("[]").split(",")],
        "negate": int(values.get("negate", "0")),
        "occupiedThresh": float(values.get("occupied_thresh", "0.65")),
        "freeThresh": float(values.get("free_thresh", "0.25")),
    }


def upload(server: str, folder: Path) -> None:
    """로봇이 하듯 PUT /robot/slam-map으로 지도를 올려요."""
    if not ROBOT_FILE.exists():
        raise SystemExit("먼저 setup을 실행해 주세요.")
    robot = json.loads(ROBOT_FILE.read_text(encoding="utf-8"))
    body = {
        "name": folder.name,
        **read_map_yaml(folder / "map.yaml"),
        "image": base64.b64encode((folder / "map.pgm").read_bytes()).decode(),
    }
    request = urllib.request.Request(
        f"{server.rstrip('/')}/robot/slam-map",
        data=json.dumps(body).encode(),
        method="PUT",
        headers={
            "Content-Type": "application/json",
            "X-Robot-Id": str(robot["robotId"]),
            "Authorization": f"Bearer {robot['token']}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        if "robot_not_assigned" in detail:
            raise SystemExit(
                "줍봇이 아직 공원에 배정되지 않았어요. 웹에서 박줍줍 가입을 승인하며 줍봇을 배정한 뒤 다시 올려 주세요."
            ) from exc
        raise SystemExit(f"지도를 올리지 못했어요 ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"서버에 연결하지 못했어요. 서버를 켰는지 확인해 주세요: {exc.reason}") from exc
    keepout = result["keepout"]
    print(f"지도를 올렸어요: {folder.name} → 자동 후보 {len(keepout['rects'])}개 (금지구역 {keepout['id']}번)")
    if result["reviewRunId"]:
        print("검토 에이전트가 뒤에서 검토를 시작했어요. 웹 지도 화면에서 15초쯤 뒤 제안이 생겨요.")
    else:
        print("LLM이 설정되지 않아 검토는 시작하지 않았어요. 자동 후보만 보여요.")


def main() -> None:
    parser = argparse.ArgumentParser(description="SLAM 지도 금지구역 에이전트 시연 (로봇·공용 DB 없이)")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("setup", help="시연 DB를 새로 만들어요 (있던 시연 DB는 지워요)")
    make.add_argument("--password", help="웹 로그인 비밀번호 (없으면 새로 만들어요)")
    make.add_argument("--approved", action="store_true", help="박줍줍 가입 승인·줍봇 배정까지 된 상태로 만들어요")
    send = sub.add_parser("upload", help="로봇 대신 지도를 올려요 (서버가 켜져 있어야 해요)")
    send.add_argument("--server", default="http://127.0.0.1:8000")
    send.add_argument("--map", type=Path, default=ROOM, help="map.pgm·map.yaml이 있는 폴더 (기본 room_04)")
    args = parser.parse_args()
    if args.command == "setup":
        setup(args.password, args.approved)
    else:
        upload(args.server, args.map)


if __name__ == "__main__":
    main()
