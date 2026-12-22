"""빈 DB에 개인용 구성을 만들어요: 공원 목록, 본인 계정, 강의실(1353번), 로봇 1대.

실행 (server 폴더에서):
    python scripts/setup_personal.py --catalog-only    테이블과 공원 목록까지만
    python scripts/setup_personal.py                   계정(비밀번호는 숨겨 입력)·강의실·로봇까지

이미 있는 것은 건너뛰므로 중간에 멈추면 다시 실행해도 돼요.
로봇 토큰은 마지막에 scripts/robot_token.py 로 따로 넣어요.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from sqlalchemy import func, select, text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models import Park, ParkCatalogEntry, Robot, User  # noqa: E402
from app.scripts import create_super_admin  # noqa: E402
from app.services.park_import import import_catalog  # noqa: E402

ROOM_KEY, ROOM_ID = "indoor:room_04", 1353
ROBOT_NAME, ROBOT_SERIAL = "희승 로봇", "HS-ROOM04-001"


def prepare_catalog() -> None:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=SERVER, check=True)
    with SessionLocal() as db:
        db.execute(text("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY"))
        db.commit()
        if not db.scalar(select(func.count()).select_from(ParkCatalogEntry)):
            document = json.loads((SERVER / "data/seoul_parks.json").read_text(encoding="utf-8"))
            print(f"공원 목록 {import_catalog(db, document)}개를 넣었어요.")
        room = db.scalar(select(ParkCatalogEntry).where(ParkCatalogEntry.source_key == ROOM_KEY))
        if room is None:
            # 경계와 중심은 configure-classroom-demo.py 가 실측값으로 바꿔요.
            corner = {"latitude": 37.5, "longitude": 127.0}
            room = ParkCatalogEntry(
                source_key=ROOM_KEY, dataset="personal-indoor", name="1353번 강의실", address="실내 강의실",
                center_lat=37.5, center_lng=127.0, bounds={"southWest": corner, "northEast": corner},
                area={"outer": [corner] * 4, "holes": []}, source_url="", source_license="personal",
            )  # fmt: skip
            db.add(room)
            db.flush()
            if room.id != ROOM_ID:
                raise SystemExit(f"강의실 번호가 {room.id}번이에요. 앱은 {ROOM_ID}번을 써요. 저장하지 않았어요.")
            db.commit()
            print(f"강의실 {ROOM_ID}번을 만들었어요.")


def main() -> int:
    parser = argparse.ArgumentParser(description="개인용 DB 구성")
    parser.add_argument("--catalog-only", action="store_true")
    args = parser.parse_args()
    prepare_catalog()
    if args.catalog_only:
        return 0
    login = get_settings().personal_admin_login
    if not login:
        print(".env 의 PERSONAL_ADMIN_LOGIN을 먼저 넣어 주세요", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        exists = db.scalar(select(User.id).where(User.login_id == login)) is not None
    if not exists:
        print("앱과 웹에 로그인할 비밀번호를 정해 주세요 (영문·숫자 포함 8자 이상).")
        if create_super_admin.main(["--login-id", login, "--name", "희승"]):
            return 1
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.login_id == login))
        park = db.scalar(select(Park).where(Park.user_id == user.id))
        if park is None:
            park = Park(
                user_id=user.id,
                catalog_id=ROOM_ID,
                status="approved",
                reviewed_by=user.id,
                reviewed_at=datetime.now(UTC),
            )
            db.add(park)
            db.commit()
        park_id, configured = park.id, bool(park.anchor_points)
    if not configured:
        script = SERVER.parent / "app/scripts/configure-classroom-demo.py"
        subprocess.run([sys.executable, str(script), "--apply"], cwd=SERVER, check=True)
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.serial_no == ROBOT_SERIAL))
        if robot is None:
            robot = Robot(name=ROBOT_NAME, serial_no=ROBOT_SERIAL, park_id=park_id, assigned_at=datetime.now(UTC))
            db.add(robot)
            db.commit()
        print(f"준비됐어요. 강의실 {ROOM_ID}번, 로봇 {robot.id}번 ({robot.name})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
