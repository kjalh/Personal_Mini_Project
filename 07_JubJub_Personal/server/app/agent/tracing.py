"""에이전트 실행을 Langfuse로 추적해요. 토큰·비용·걸린 시간을 Langfuse 화면에서 봐요.

키(LANGFUSE_PUBLIC_KEY·LANGFUSE_SECRET_KEY)가 없으면 아무것도 하지 않아요. 추적이 실패해도 에이전트는 그대로 돌아요.
실행 하나가 trace 하나예요. 그 안에 LLM 호출(generation)과 도구 호출(tool)이 순서대로 남아요.
"""

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from langfuse import Langfuse, propagate_attributes
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import AgentRun

logger = logging.getLogger(__name__)


class _NoSpan:
    """추적이 꺼져 있을 때 쓰는 빈 자리예요. update를 불러도 아무 일도 안 해요."""

    def update(self, **_kwargs: Any) -> None:
        return None


@lru_cache
def _langfuse() -> Langfuse | None:
    """키가 있으면 Langfuse 클라이언트예요. 처음 한 번 OpenAI 호출에 추적을 붙여요. 키가 없으면 None이에요."""
    settings = get_settings()
    secret = settings.langfuse_secret_key.get_secret_value()
    if not settings.langfuse_public_key or not secret:
        return None
    try:
        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=secret,
            base_url=settings.langfuse_base_url,
        )
        # 불러오기만 해도 OpenAI 호출(responses.create·parse)이 위 클라이언트로 기록돼요
        import langfuse.openai  # noqa: F401
    except Exception as exc:  # 추적 준비가 실패해도 에이전트는 돌아야 해요
        logger.warning("Langfuse 준비 실패: %s", type(exc).__name__)
        return None
    return client


@contextmanager
def trace_run(db: Session, run: AgentRun, tags: Sequence[str] = ()) -> Iterator[None]:
    """실행 하나를 trace 하나로 묶고, trace id를 agent_runs.trace_id에 저장해요.

    tags는 Langfuse 화면에서 골라 볼 때 써요 (실행 종류·계기는 자동으로 붙어요).
    """
    client = _langfuse()
    if client is None:
        yield
        return

    attributes = propagate_attributes(
        trace_name=run.kind,
        tags=[run.kind, run.trigger, *tags],
        metadata={"run_id": str(run.id), "park_id": str(run.park_id), "robot_id": str(run.robot_id)},
    )
    with attributes, client.start_as_current_observation(as_type="agent", name=run.kind) as span:
        run.trace_id = client.get_current_trace_id()
        db.commit()  # 실행이 실패해 rollback 돼도 trace id는 남아요
        yield
        span.update(output={"status": run.status, "summary": run.summary})


@contextmanager
def tool_span(name: str, arguments: dict) -> Iterator[Any]:
    """도구 호출 하나를 trace 안에 남겨요. 돌려준 span에 update(output=결과)를 불러요."""
    client = _langfuse()
    if client is None:
        yield _NoSpan()
        return
    with client.start_as_current_observation(as_type="tool", name=name, input=arguments) as span:
        yield span


def flush() -> None:
    """모아 둔 기록을 바로 보내요. 금방 끝나는 스크립트(실험)는 끝나기 전에 불러요."""
    client = _langfuse()
    if client is not None:
        client.flush()
