"""Langfuse 추적을 검증해요. 진짜 Langfuse SDK를 쓰되, 기록은 밖으로 보내지 않고 메모리에 모아요.

OpenAI도 진짜 클라이언트를 쓰고, 네트워크만 가짜(MockTransport)로 바꿔서 토큰 사용량이 trace에 붙는지 봐요.
"""

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from app.agent import advisor, llm, tracing
from app.agent.advisor import run_advisor
from app.models import AgentRun, Robot
from app.services.reports import make_report
from tests import patrol_fixtures
from tests.advisor_test import TODAY, FakeLLM
from tests.daily_report_test import DAY, fake_llm, setup_park

setup_client = patrol_fixtures.setup_client


@pytest.fixture(scope="module")
def langfuse_memory():
    """메모리에 기록하는 Langfuse 클라이언트예요. 모듈에서 하나만 만들어요 (여럿이면 OpenAI 추적이 꺼져요)."""
    from langfuse import Langfuse

    exporter = InMemorySpanExporter()
    client = Langfuse(
        public_key="pk-test",
        secret_key="sk-test",
        base_url="http://localhost:1",
        span_exporter=exporter,
        tracer_provider=TracerProvider(),
    )
    import langfuse.openai  # noqa: F401  # 진짜 _langfuse()처럼 OpenAI 호출에 추적을 붙여요

    return SimpleNamespace(client=client, exporter=exporter)


@pytest.fixture
def traced(langfuse_memory, monkeypatch):
    """이 테스트 동안 추적을 켜요. spans()로 지금까지 끝난 기록을 꺼내요."""
    langfuse_memory.exporter.clear()
    monkeypatch.setattr(tracing, "_langfuse", lambda: langfuse_memory.client)

    def spans():
        langfuse_memory.client.flush()
        return langfuse_memory.exporter.get_finished_spans()

    return spans


def trace_hex(span) -> str:
    return format(span.context.trace_id, "032x")


def observation_type(span) -> str:
    return span.attributes["langfuse.observation.type"]


def openai_response(item: dict, input_tokens: int, output_tokens: int) -> dict:
    """Responses API 응답 하나예요. 도구 요청 항목 하나와 토큰 사용량이 들어 있어요."""
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": "gpt-test",
        "output": [item],
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }


def function_call(call_id: str, name: str, **args) -> dict:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": json.dumps(args, ensure_ascii=False),
        "status": "completed",
    }


def fake_openai(monkeypatch, *responses: dict) -> None:
    """llm.py가 진짜 OpenAI 클라이언트를 쓰되, 응답은 정해 둔 것을 차례로 받게 해요."""
    queue = list(responses)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=queue.pop(0))

    client = OpenAI(api_key="sk-test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(llm, "_client", lambda: (client, "gpt-test"))


def test_no_keys_means_no_tracing(setup_client, monkeypatch):
    """키가 없으면(테스트 기본값) 추적하지 않고, 실행은 그대로 돌아요."""
    client, db = setup_client
    setup_park(client, db)
    FakeLLM(monkeypatch, None)
    tracing._langfuse.cache_clear()

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    assert tracing._langfuse() is None
    assert run.trace_id is None
    tracing.flush()  # 꺼져 있어도 오류 없이 넘어가요


def test_advisor_run_is_one_trace_with_tokens_and_tools(setup_client, monkeypatch, traced):
    """실행 하나가 trace 하나예요. LLM 호출의 토큰 수와 도구 호출이 그 안에 남고, trace id가 실행에 저장돼요."""
    client, db = setup_client
    setup_park(client, db)
    fake_openai(
        monkeypatch,
        openai_response(function_call("c1", "get_detection_stats", why="탐지를 보려고요", group_by="point"), 120, 30),
        openai_response(function_call("c2", "finish", why="마무리해요", summary="제안할 게 없어요"), 200, 15),
    )

    run = run_advisor(db, db.get(Robot, 1), today=TODAY)

    saved = db.get(AgentRun, run.id)
    assert saved.status == "done"
    spans = traced()
    assert {trace_hex(s) for s in spans} == {saved.trace_id}

    generations = [s for s in spans if observation_type(s) == "generation"]
    usages = [json.loads(s.attributes["langfuse.observation.usage_details"]) for s in generations]
    assert [(u["input_tokens"], u["output_tokens"]) for u in usages] == [(120, 30), (200, 15)]

    tools = [s.name for s in spans if observation_type(s) == "tool"]
    assert tools == ["get_detection_stats", "finish"]

    [agent] = [s for s in spans if observation_type(s) == "agent"]
    assert agent.name == "advisor"
    assert agent.attributes["langfuse.trace.tags"] == ("advisor", "manual")
    assert json.loads(agent.attributes["langfuse.trace.metadata.run_id"]) == str(run.id)
    assert json.loads(agent.attributes["langfuse.observation.output"]) == {
        "status": "done",
        "summary": "제안할 게 없어요",
    }


def test_trace_id_survives_failed_run(setup_client, monkeypatch, traced):
    """단계 하나 저장하기 전에 실패해서 rollback 돼도, trace id는 먼저 저장해 둬서 남아요."""
    client, db = setup_client
    setup_park(client, db)

    def broken(*_args, **_kwargs):
        raise RuntimeError("기록을 못 읽었어요")

    monkeypatch.setattr(advisor, "collect_basics", broken)

    with pytest.raises(RuntimeError):
        run_advisor(db, db.get(Robot, 1), today=TODAY)

    saved = db.query(AgentRun).one()
    assert saved.status == "failed"
    assert saved.trace_id
    assert saved.trace_id in {trace_hex(s) for s in traced()}


def test_daily_report_is_traced(setup_client, monkeypatch, traced):
    client, db = setup_client
    ctx = setup_park(client, db)
    fake_llm(monkeypatch, None)

    make_report(db, ctx["park_id"], DAY, trigger="schedule")

    run = db.query(AgentRun).filter_by(kind="daily_report").one()
    [agent] = [s for s in traced() if observation_type(s) == "agent"]
    assert trace_hex(agent) == run.trace_id
    assert agent.attributes["langfuse.trace.tags"] == ("daily_report", "schedule")


def test_tracing_setup_failure_turns_tracing_off(monkeypatch, caplog):
    """키가 있어도 Langfuse 준비가 실패하면 추적만 꺼지고 에이전트는 그대로 돌아요."""
    settings = SimpleNamespace(
        langfuse_public_key="pk-test", langfuse_secret_key=SecretStr("sk-test"), langfuse_base_url="http://localhost:1"
    )
    monkeypatch.setattr(tracing, "get_settings", lambda: settings)

    def broken(**_kwargs):
        raise RuntimeError("연결 실패")

    monkeypatch.setattr(tracing, "Langfuse", broken)
    tracing._langfuse.cache_clear()
    try:
        assert tracing._langfuse() is None
        assert "Langfuse 준비 실패: RuntimeError" in caplog.text
    finally:
        tracing._langfuse.cache_clear()
