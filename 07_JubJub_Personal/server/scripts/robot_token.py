"""로봇 접속 토큰을 발급해요 (개발용 도구).

총관리자 API `POST /admin/robots/{robot_id}/token` 과 같은 방식(app/services/robot_tokens.py)으로 발급해요.
웹 화면 없이 시뮬레이터를 시험할 때 써요.

실행 (server 폴더에서):
    python scripts/robot_token.py --list                         로봇 목록과 토큰 발급 여부
    python scripts/robot_token.py --robot-id 1                   1번 로봇에 토큰 발급 (이전 토큰은 무효)
    python scripts/robot_token.py --robot-id 1 --ssh ubuntu@192.168.0.234   발급한 토큰을 화면에 띄우지 않고 로봇 robot.env에 저장
    python scripts/robot_token.py --create "시뮬레이터 1" --serial SIM-001   로봇을 새로 만들고 토큰 발급

토큰 원문은 지금 한 번만 보여줘요. DB에는 해시만 저장돼서 다시 볼 수 없어요. 잃어버리면 다시 발급해요.
.env 의 DATABASE_URL(공용 Supabase)에 바로 저장되니 팀에 알리고 쓰세요.
"""

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.models import Robot  # noqa: E402
from app.services.robot_tokens import issue_token  # noqa: E402

# 로봇에서 실행돼요. 번호와 토큰은 명령줄에 남지 않게 표준 입력으로 받아요.
INSTALL_ON_ROBOT = """
import os, pathlib, re, shutil, sys
robot_id, token = sys.stdin.read().split()
path = pathlib.Path.home() / ".config/jubjub/robot.env"
text = path.read_text()
for key, value in (("ROBOT_ID", robot_id), ("ROBOT_TOKEN", token)):
    line = "export %s=\\"%s\\"" % (key, value)
    text, count = re.subn(r"(?m)^(?:export )?%s=.*$" % key, lambda _: line, text)
    if not count:
        text = text.rstrip("\\n") + "\\n" + line + "\\n"
shutil.copy2(path, str(path) + ".before-token")
temp = path.with_suffix(".tmp")
temp.touch(mode=0o600)
temp.write_text(text)
os.replace(temp, path)
"""


def install_token(host: str, robot_id: int, token: str) -> bool:
    command = "python3 -c " + shlex.quote(INSTALL_ON_ROBOT)
    return subprocess.run(["ssh", host, command], input=f"{robot_id} {token}\n".encode()).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="로봇 접속 토큰 발급")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="로봇 목록 보기")
    group.add_argument("--robot-id", type=int, help="토큰을 발급할 로봇 id")
    group.add_argument("--create", metavar="NAME", help="새 로봇 이름 (--serial 필요)")
    parser.add_argument("--serial", help="새 로봇 시리얼 번호 (중복 불가)")
    parser.add_argument("--ssh", metavar="USER@HOST", help="토큰을 출력하지 않고 이 로봇의 robot.env에 저장")
    args = parser.parse_args()

    with SessionLocal() as db:
        if args.list:
            for robot in db.scalars(select(Robot).order_by(Robot.id)):
                token = "발급됨" if robot.auth_token_hash else "-"
                print(f"{robot.id:>4}  {robot.name:<20} {robot.serial_no:<16} 공원={robot.park_id}  토큰={token}")
            return 0

        if args.create:
            if not args.serial:
                parser.error("--create 에는 --serial 이 필요해요")
            robot = Robot(name=args.create, serial_no=args.serial)
            db.add(robot)
            db.flush()
        else:
            robot = db.get(Robot, args.robot_id)
            if robot is None:
                print(f"{args.robot_id}번 로봇이 없어요. --list 로 확인해 주세요", file=sys.stderr)
                return 1

        token = issue_token(robot)
        if args.ssh:
            db.flush()
            # 로봇에 저장된 뒤에만 확정해요. 실패하면 이전 토큰이 그대로 유효해요.
            if not install_token(args.ssh, robot.id, token):
                db.rollback()
                print("로봇에 저장하지 못했어요. 이전 토큰은 그대로예요", file=sys.stderr)
                return 1
            db.commit()
            print(f"로봇 {robot.id} ({robot.name})의 번호와 새 토큰을 {args.ssh}에 저장했어요.")
            print("로봇에서 sudo systemctl restart jubjub_client 를 실행해 주세요.")
            return 0
        db.commit()
        print(f"로봇 {robot.id} ({robot.name}) 토큰을 발급했어요. 지금 한 번만 보여줘요:\n")
        print(f"  ROBOT_ID={robot.id}")
        print(f"  ROBOT_TOKEN={token}\n")
        print("로봇(시뮬레이터) 설정에 넣어 주세요. 이전 토큰으로 연결된 로봇은 다음 메시지에서 끊겨요.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
