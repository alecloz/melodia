from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ToolCall:
    """Запрос модели на выполнение инструмента."""

    name: str
    arguments: dict


@dataclass(frozen=True)
class ModelMetrics:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    provider_stage: str | None = None
    queue_ms: int | None = None
    provider_ms: int | None = None
    provider_request_id: str | None = None
    provider_model: str | None = None
    provider_http_status: int | None = None
    total_tokens: int | None = None

    @classmethod
    def from_usage(cls, usage, **metadata) -> "ModelMetrics":
        counts = {}
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(field) if isinstance(usage, Mapping) else getattr(usage, field, None)
            if type(value) is int and value >= 0:
                counts[field] = value
        return cls(**counts, **metadata)

    def trace_fields(self) -> dict:
        return {key: value for key, value in vars(self).items() if value is not None}


class ModelCallError(RuntimeError):
    """Sanitized provider failure without request details or response bodies."""

    def __init__(
        self, code: str, *, retry_after: float | None = None, metrics: ModelMetrics | None = None,
    ):
        self.code = code
        self.retry_after = retry_after
        self.metrics = metrics
        super().__init__(code)


@dataclass(frozen=True)
class LLMReply:
    """Унифицированный ответ языковой модели."""

    content: str = ""
    tool_call: ToolCall | None = None
    state_id: str | None = None
    metrics: ModelMetrics | None = None


class LLMClient(Protocol):
    """Единый интерфейс языковых моделей."""

    mode: str

    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        timeout: float,
        max_output_tokens: int,
    ) -> LLMReply:
        ...


class FakeLLM:
    """Детерминированная модель для автономных тестов."""

    mode = "fake"

    def __init__(self, replies: list[LLMReply]):
        self.replies = deque(replies)
        self.calls = 0

    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        timeout: float,
        max_output_tokens: int,
    ) -> LLMReply:
        self.calls += 1

        if not self.replies:
            raise RuntimeError("FAKE_RESPONSES_EXHAUSTED")

        return self.replies.popleft()
