"""LLM 호출(app.agent.llm)을 검증해요. 실제 OpenAI 대신 가짜 클라이언트를 끼워요."""

from types import SimpleNamespace

import pytest
from openai import OpenAIError
from pydantic import BaseModel

from app.agent import llm
from app.core.config import get_settings


class FakeOpenAI:
    """OpenAI 클라이언트 흉내예요. 만들 때 받은 값과 responses.create/parse에 넘긴 값을 모아요."""

    made: list[dict] = []
    calls: list[dict] = []
    fail = False

    def __init__(self, **kwargs):
        FakeOpenAI.made.append(kwargs)
        self.responses = self

    def create(self, **kwargs):
        return self._answer(kwargs, SimpleNamespace(output=["도구 요청"]))

    def parse(self, **kwargs):
        return self._answer(kwargs, SimpleNamespace(output_parsed="요약"))

    def _answer(self, kwargs, answer):
        FakeOpenAI.calls.append(kwargs)
        if FakeOpenAI.fail:
            raise OpenAIError("연결 실패")
        return answer


@pytest.fixture
def fake_openai(monkeypatch):
    """키·모델을 채우고 OpenAI를 가짜로 바꿔요. 끝나면 설정을 원래대로 돌려요."""
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "7")
    get_settings.cache_clear()
    monkeypatch.setattr(llm, "OpenAI", FakeOpenAI)
    FakeOpenAI.made, FakeOpenAI.calls, FakeOpenAI.fail = [], [], False
    yield FakeOpenAI
    get_settings.cache_clear()


TOOLS = [{"type": "function", "name": "finish", "parameters": {"type": "object", "properties": {}}}]


def test_respond_sends_conversation_and_tools(fake_openai):
    items = [{"role": "user", "content": "기본 자료"}]

    response = llm.respond("지시문", items, TOOLS)

    assert response.output == ["도구 요청"]
    assert fake_openai.made == [{"api_key": "test-key", "timeout": 7.0, "max_retries": 1}]
    assert fake_openai.calls == [
        {
            "model": "test-model",
            "instructions": "지시문",
            "input": items,
            "tools": TOOLS,
            "max_output_tokens": 2000,
        }
    ]


def test_respond_returns_none_on_openai_error(fake_openai):
    fake_openai.fail = True

    assert llm.respond("지시문", [], TOOLS) is None
    assert len(fake_openai.calls) == 1  # 불렀다가 실패했어요


def test_respond_returns_none_without_key(monkeypatch):
    """테스트 설정(conftest)은 키가 비어 있어요. 클라이언트를 만들지도 않아요."""
    monkeypatch.setattr(llm, "OpenAI", lambda **_: pytest.fail("키가 없으면 OpenAI를 만들면 안 돼요"))

    assert llm.respond("지시문", [], TOOLS) is None


def test_ask_json_still_works(fake_openai):
    class Text(BaseModel):
        summary: str

    assert llm.ask_json("지시문", "자료", Text) == "요약"
    assert fake_openai.calls[0]["text_format"] is Text
    assert fake_openai.calls[0]["max_output_tokens"] == 1000
