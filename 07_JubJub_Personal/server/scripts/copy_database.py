"""DB를 새 PostgreSQL(예: 서울 지역 Supabase)로 옮겨요. 기존 DB는 읽기만 해요.

준비: server/.env 에 NEW_DATABASE_URL=새 DB 주소(Session pooler)를 추가해요.
실행 (server 폴더에서, 서버를 끈 뒤):
    python scripts/copy_database.py            새 DB에 복사하고 모든 테이블을 비교
    python scripts/copy_database.py --switch   다시 비교한 뒤 .env 의 DATABASE_URL을 새 주소로 교체

새 DB에 이미 사용자가 있으면 덮어쓰지 않고 멈춰요. 이전 주소는 .env 에 OLD_DATABASE_URL로 남아요.
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

import psycopg  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from psycopg import sql  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.models import Base  # noqa: E402

ENV = SERVER / ".env"
TABLES = [table.name for table in Base.metadata.sorted_tables]


def connect(url):
    parsed = make_url(Settings(database_url=url).database_url).set(drivername="postgresql")
    connection = psycopg.connect(
        parsed.render_as_string(hide_password=False), connect_timeout=15, prepare_threshold=None
    )
    connection.execute("SET TIME ZONE 'UTC'")
    connection.commit()
    return connection


def public_tables(connection):
    return {row[0] for row in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}


def digest(connection, table):
    """행 수와 전체 내용의 해시. 열 순서와 관계없이 같은 내용이면 같아요."""
    query = sql.SQL(
        "SELECT count(*), md5(coalesce(string_agg(r, '|' ORDER BY r COLLATE \"C\"), ''))"
        " FROM (SELECT to_jsonb(t)::text AS r FROM {} t) rows"
    )
    return connection.execute(query.format(sql.Identifier(table))).fetchone()


def compare(old, new):
    different = []
    for table in [*TABLES, "alembic_version"]:
        before, after = digest(old, table), digest(new, table)
        same = before == after
        print(f"  {'같음' if same else '다름'}  {table:<34}{before[0]:>6} -> {after[0]}")
        if not same:
            different.append(table)
    return different


def copy(old, new):
    names = sql.SQL(", ").join(map(sql.Identifier, TABLES))
    # 마이그레이션이 넣은 기본 데이터만 있어요 (사용자가 없는 것을 먼저 확인해요).
    new.execute(sql.SQL("TRUNCATE {}").format(names))
    for table in TABLES:
        columns = [
            row[0]
            for row in old.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = 'public' AND table_name = %s AND is_generated = 'NEVER' ORDER BY ordinal_position",
                (table,),
            )
        ]
        target = sql.SQL("{} ({})").format(sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))
        with (
            old.cursor().copy(sql.SQL("COPY {} TO STDOUT").format(target)) as source,
            new.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(target)) as sink,
        ):
            for chunk in source:
                sink.write(chunk)
    sequences = old.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public'").fetchall()
    for name, last in sequences:
        if last is not None:
            new.execute("SELECT setval(format('public.%%I', %s::text)::regclass, %s)", (name, last))
    for table in public_tables(new):
        new.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(sql.Identifier(table)))


def switch_env(old_url, new_url):
    raw = ENV.read_bytes().decode("utf-8")
    text, count = re.subn(r"(?m)^DATABASE_URL=[^\r\n]*", lambda _: f"DATABASE_URL={new_url}", raw)
    if count != 1:
        raise SystemExit(".env 의 DATABASE_URL 줄을 확인해 주세요")
    text = re.sub(r"(?m)^NEW_DATABASE_URL=[^\r\n]*", lambda _: f"OLD_DATABASE_URL={old_url}", text)
    temp = ENV.with_name(".env.tmp")
    temp.write_bytes(text.encode("utf-8"))
    os.replace(temp, ENV)


def main() -> int:
    parser = argparse.ArgumentParser(description="DB를 새 PostgreSQL로 복사")
    parser.add_argument("--switch", action="store_true", help="비교가 모두 같으면 .env 를 새 DB로 바꿔요")
    args = parser.parse_args()
    values = dotenv_values(ENV)
    old_url, new_url = values.get("DATABASE_URL"), values.get("NEW_DATABASE_URL")
    if not old_url or not new_url:
        print(".env 에 DATABASE_URL과 NEW_DATABASE_URL이 모두 있어야 해요", file=sys.stderr)
        return 1
    with connect(old_url) as old, connect(new_url) as new:
        a, b = old.info, new.info
        print(f"기존: {a.host}\n새 DB: {b.host}")
        if (a.host, a.port, a.user, a.dbname) == (b.host, b.port, b.user, b.dbname):
            print("두 주소가 같아요", file=sys.stderr)
            return 1
        old.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if not args.switch:
            existing = public_tables(new)
            if "users" in existing and new.execute("SELECT count(*) FROM users").fetchone()[0]:
                print("새 DB에 이미 사용자가 있어서 멈췄어요", file=sys.stderr)
                return 1
            if existing - set(TABLES) - {"alembic_version"}:
                print("새 DB에 다른 테이블이 있어요. 빈 프로젝트의 주소인지 확인해 주세요", file=sys.stderr)
                return 1
            new.commit()
            subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=SERVER,
                env={**os.environ, "DATABASE_URL": new_url},
                check=True,
            )
            copy(old, new)
        different = compare(old, new)
        if different:
            new.rollback()
            print("내용이 달라서 저장하지 않았어요: " + ", ".join(different), file=sys.stderr)
            return 1
        new.commit()
    if args.switch:
        switch_env(old_url, new_url)
        print("DATABASE_URL을 새 DB로 바꿨어요. 서버를 다시 켜 주세요.")
    else:
        print("복사와 비교가 끝났어요.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
