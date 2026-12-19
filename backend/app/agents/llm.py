from collections import deque
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ToolCall:
    """Запрос модели на выполнение инструмента."""

    name: str
    arguments: dict


@dataclass(frozen=True)
class LLMReply:
    """Унифицированный ответ языковой модели."""

    content: str = ""
    tool_call: ToolCall | None = None
    state_id: str | None = None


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