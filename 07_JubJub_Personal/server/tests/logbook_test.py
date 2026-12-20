"""판단 로그 기록(app/agent/logbook.py)을 검증해요.

logbook은 함수마다 바로 저장(commit)해요. 그래서 기록을 확인할 때는 **다른 세션**으로 읽어요.
같은 세션으로 읽으면 저장하지 않은 것도 보여서, commit을 빠뜨린 실수를 못 잡아요.
파일 SQLite를 쓰는 것도 같은 이유예요 (메모리 SQLite는 세션끼리 연결을 같이 써요).
"""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import logbook
from app.core.db import Base
from app.models import AgentRun, AgentStep

PARK_ID = 1  # SQLite는 FK를 검사하지 않아서 공원 행 없이도 기록할 수 있어요


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'logbook.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    with Session(engine, expire_on_commit=False) as session:
        yield session


def saved_run(engine, run_id: int) -> AgentRun:
    """다른 세션으로 저장된 실행을 읽어요."""
    with Session(engine) as other:
        return other.get(AgentRun, run_id)


def saved_steps(engine, run_id: int) -> list[AgentStep]:
    """다른 세션으로 저장된 단계를 seq 순서로 읽어요."""
    with Session(engine) as other:
        return list(other.scalars(select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)))


def test_start_run_saves_running_run(db, engine):
    run = logbook.start_run(db, kind="daily_report", trigger="manual", park_id=PARK_ID)

    saved = saved_run(engine, run.id)
    assert saved.kind == "daily_report"
    assert saved.trigger == "manual"
    assert saved.park_id == PARK_ID
    assert saved.robot_id is None  # 일일 보고는 로봇이 없어요
    assert saved.status == "running"
    assert saved.started_at is not None
    assert saved.ended_at is None


def test_add_step_numbers_steps_from_zero_and_saves_them(db, engine):
    run = logbook.start_run(db, kind="advisor", trigger="manual", park_id=PARK_ID, robot_id=7)

    logbook.add_step(db, run, step_type="collect", title="최근 7일 기록을 모았어요")
    logbook.add_step(
        db,
        run,
        step_type="query",
        title="지점 15 기록을 봤어요",
        reason="연속으로 건너뛴 지점이라서요",
        tool="get_point_detail",
        input={"point_id": 15, "days": 7},
        output={"skipped": 3},
    )
    logbook.add_step(db, run, step_type="report", title="실행을 마쳤어요")

    steps = saved_steps(engine, run.id)
    # 0 다음에 또 0이 되지 않아요 (if last: 처럼 쓰면 0을 '없음'으로 봐요)
    assert [s.seq for s in steps] == [0, 1, 2]
    assert [s.step_type for s in steps] == ["collect", "query", "report"]
    assert steps[1].tool == "get_point_detail"
    assert steps[1].reason == "연속으로 건너뛴 지점이라서요"
    assert steps[1].input == {"point_id": 15, "days": 7}
    assert steps[1].output == {"skipped": 3}
    # 입력·결과를 안 넘기면 null이 아니라 빈 객체로 저장해요
    assert steps[0].input == {}
    assert steps[0].output == {}
    assert steps[0].tool is None


def test_add_step_numbers_each_run_separately(db, engine):
    first = logbook.start_run(db, kind="advisor", trigger="manual", park_id=PARK_ID)
    second = logbook.start_run(db, kind="advisor", trigger="manual", park_id=PARK_ID)

    logbook.add_step(db, first, step_type="collect", title="첫 실행 1")
    logbook.add_step(db, first, step_type="decide", title="첫 실행 2")
    logbook.add_step(db, second, step_type="collect", title="두 번째 실행 1")

    assert [s.seq for s in saved_steps(engine, first.id)] == [0, 1]
    assert [s.seq for s in saved_steps(engine, second.id)] == [0]


def test_finish_run_marks_done(db, engine):
    run = logbook.start_run(db, kind="daily_report", trigger="schedule", park_id=PARK_ID)

    logbook.finish_run(db, run, "일일 보고를 만들었어요")

    saved = saved_run(engine, run.id)
    assert saved.status == "done"
    assert saved.summary == "일일 보고를 만들었어요"
    assert saved.ended_at is not None
    # 새 실행을 만들지 않고 원래 실행을 고쳐요
    assert db.scalar(select(AgentRun.id).where(AgentRun.id != run.id)) is None


def test_fail_run_after_db_error_keeps_run_and_earlier_steps(db, engine):
    run = logbook.start_run(db, kind="advisor", trigger="manual", park_id=PARK_ID)
    logbook.add_step(db, run, step_type="collect", title="최근 7일 기록을 모았어요")

    # 허용하지 않는 step_type이라 DB(CHECK 제약)가 저장을 막아요. 이제 세션은 오류 난 상태예요.
    with pytest.raises(IntegrityError):
        logbook.add_step(db, run, step_type="wrong", title="잘못된 단계")

    # 오류 난 세션이어도 fail_run이 되돌린(rollback) 뒤 실패를 기록해요
    logbook.fail_run(db, run, "도구를 부르다 실패했어요")

    saved = saved_run(engine, run.id)
    assert saved.status == "failed"
    assert saved.summary == "도구를 부르다 실패했어요"
    assert saved.ended_at is not None
    # 실패 전에 저장한 단계는 남아 있어요
    assert [s.title for s in saved_steps(engine, run.id)] == ["최근 7일 기록을 모았어요"]


def test_fail_run_discards_unsaved_changes_of_caller(db, engine):
    run = logbook.start_run(db, kind="daily_report", trigger="manual", park_id=PARK_ID)
    # 부른 쪽이 저장하기 전에 실패한 상황: 세션에만 있고 아직 commit 안 된 변경
    db.add(AgentStep(run_id=run.id, seq=0, step_type="report", title="저장 안 된 단계"))

    logbook.fail_run(db, run, "보고를 만들다 실패했어요")

    assert saved_run(engine, run.id).status == "failed"
    assert saved_steps(engine, run.id) == []
