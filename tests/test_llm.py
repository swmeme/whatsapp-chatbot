from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from openai import OpenAIError

from app.agent.llm import (
    LLMError,
    OpenAICompatibleClient,
    TokenUsage,
    ToolCall,
    build_llm,
)
from app.core.config import Settings


class FakeCompletions:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        return self.response


class FakeOpenAI:
    def __init__(self, completions: FakeCompletions) -> None:
        self.chat = SimpleNamespace(completions=completions)


def _completion() -> Any:
    function = SimpleNamespace(name="list_services", arguments='{"service_id": "corte"}')
    tool_call = SimpleNamespace(id="call-1", function=function)
    message = SimpleNamespace(content=None, tool_calls=[tool_call])
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


async def test_completion_parses_tool_calls_and_usage() -> None:
    completions = FakeCompletions(response=_completion())
    client = OpenAICompatibleClient(
        api_key="test-key",
        model="test-model",
        client=FakeOpenAI(completions),
    )

    response = await client.complete(
        messages=[{"role": "user", "content": "Olá"}],
        tools=[{"type": "function", "function": {"name": "list_services"}}],
    )

    assert response.content is None
    assert response.tool_calls == (
        ToolCall(id="call-1", name="list_services", arguments={"service_id": "corte"}),
    )
    assert response.usage == TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    assert completions.kwargs["model"] == "test-model"
    assert completions.kwargs["tool_choice"] == "auto"


class RateLimited(OpenAIError):
    status_code = 429


async def test_rate_limit_is_retryable() -> None:
    completions = FakeCompletions(error=RateLimited("rate limit"))
    client = OpenAICompatibleClient(
        api_key="test-key",
        model="test-model",
        client=FakeOpenAI(completions),
    )

    with pytest.raises(LLMError) as caught:
        await client.complete(messages=[], tools=[])

    assert caught.value.retryable is True


def test_build_llm_without_key_returns_none() -> None:
    settings = Settings(_env_file=None, llm_api_key=None)

    assert build_llm(settings) is None
