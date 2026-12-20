"""LLM 호출을 한 곳에서 해요. 키가 없거나 실패하면 None을 돌려줘요."""

import logging
from typing import Any, TypeVar

from openai import OpenAI, OpenAIError
from openai.types.responses import Response
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)


def _client() -> tuple[OpenAI, str] | None:
    """키와 모델이 있으면 (클라이언트, 모델 이름)이에요. 없으면 None (LLM을 안 써요)."""
    settings = get_settings()
    key = settings.llm_api_key.get_secret_value()
    if not key or not settings.llm_model:
        return None
    return OpenAI(api_key=key, timeout=settings.llm_timeout_seconds, max_retries=1), settings.llm_model


def available() -> bool:
    """LLM 키와 모델이 설정돼 있는지예요. 없으면 에이전트 실행을 시작하지 않아요."""
    settings = get_settings()
    return bool(settings.llm_api_key.get_secret_value() and settings.llm_model)


def ask_json(instructions: str, data: str, schema: type[T]) -> T | None:
    """한 번 물어서 정해진 모양(schema)으로 답을 받아요. 일일 보고 요약에 써요."""
    ready = _client()
    if ready is None:
        return None
    client, model = ready

    try:
        response = client.responses.parse(
            model=model,
            instructions=instructions,
            input=data,
            text_format=schema,
            max_output_tokens=1000,
        )
        return response.output_parsed

    except (OpenAIError, ValidationError) as exc:
        logger.warning("LLM 호출 실패: %s", type(exc).__name__)
        return None


def respond(instructions: str, input_items: list[Any], tools: list[dict]) -> Response | None:
    """도구를 쓸 수 있는 LLM에 지금까지의 대화를 보내고 응답 하나를 받아요. 제안 에이전트가 반복해서 불러요.

    input_items는 지금까지 주고받은 항목(처음 자료, LLM의 도구 요청, 도구 결과)이에요.
    응답의 output에 도구 요청(type="function_call")이 있으면 에이전트가 실행하고 결과를 붙여 다시 불러요.
    """
    ready = _client()
    if ready is None:
        return None
    client, model = ready

    try:
        return client.responses.create(
            model=model,
            instructions=instructions,
            input=input_items,
            tools=tools,
            max_output_tokens=2000,
        )

    except OpenAIError as exc:
        logger.warning("LLM 호출 실패: %s", type(exc).__name__)
        return None
