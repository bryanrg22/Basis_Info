"""The real model providers over a mock HTTP transport, for the ledger's attempt tests
(EVAL_REPORT 168): ``tests/unit/llm/test_call_attempts.py`` and
``tests/integration/db/test_llm_attempt_rows.py``.

The OpenAI, Azure OpenAI and Anthropic providers are built by their own ``from_settings``
(so the SDK's retry setting is the one production uses) with an ``httpx2`` client whose
``MockTransport`` answers from a queue. No request leaves the process; no key is real.
"""

from __future__ import annotations

from typing import Any

import httpx2
from pydantic import BaseModel, SecretStr

from basis.config import Settings
from basis.llm.cost import cost_decimal
from basis.llm.pool import ProviderPool
from basis.llm.provider import ChatRequest, Message, Usage
from basis.llm.providers import AzureOpenAIProvider, OpenAIProvider

ANSWER_USAGE = Usage(input_tokens=1200, output_tokens=80)
ANSWER_COST = cost_decimal("gpt-4o-mini-2024-07-18", ANSWER_USAGE)


class Answer(BaseModel):
    bucket: str


def completion(content: str = '{"bucket": "5"}', refusal: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini-2024-07-18",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
                "finish_reason": "stop",
                "logprobs": None,
            }
        ],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280},
    }


def claude(stop: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": '{"bucket": "5"}'}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 80},
    }


class Host:
    """One host's answers in order (the last repeats): a status code, a JSON body, or an
    exception the transport raises. Counts the requests sent to it."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.sent = 0

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.sent += 1
        item = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, int):
            return httpx2.Response(item, json={"error": {"message": f"HTTP {item}"}})
        return httpx2.Response(200, json=item)

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))


def settings() -> Settings:
    return Settings(
        env="test",
        openai_api_key=SecretStr("sk-test-not-real-000000"),
        anthropic_api_key=SecretStr("sk-ant-test-not-real-0000"),
        azure_openai_endpoint="https://azure.test",
        azure_openai_api_key=SecretStr("0" * 32),
        azure_openai_deployment_name="dep",
        llm_primary="azure",
    )


class Waits:
    def __init__(self) -> None:
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


def pool(primary: Host, secondary: Host, waits: Waits | None = None) -> ProviderPool:
    sleep = (waits or Waits()).sleep
    azure = AzureOpenAIProvider.from_settings(settings(), http_client=primary.client(), sleep=sleep)
    openai = OpenAIProvider.from_settings(settings(), http_client=secondary.client(), sleep=sleep)
    assert azure is not None and openai is not None
    return ProviderPool([azure, openai])


def request(model: str = "gpt-4o-mini") -> ChatRequest:
    return ChatRequest(
        model=model,
        system="s",
        messages=(Message(role="user", content="u"),),
        response_model=Answer,
        max_tokens=100,
        prompt_version="p/v1",
        study_id="s",
        activity="probe",
    )
