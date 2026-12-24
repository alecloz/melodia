import os
from dataclasses import replace
from time import monotonic

import requests

from backend.app.agents.llm import (
    LLMReply,
    ModelCallError,
    ModelMetrics,
)


class AliceClient:
    """Клиент Alice AI для редакторской проверки рассказов Melodia."""

    mode = "alice"

    BASE_URL = "https://ai.api.cloud.yandex.net/v1"
    MODEL = "aliceai-llm-flash"

    def __init__(
        self,
        api_key: str | None = None,
        folder_id: str | None = None,
        temperature: float = 0.1,
    ):
        self.api_key = api_key or os.getenv("YANDEX_API_KEY")
        self.folder_id = folder_id or os.getenv("YANDEX_FOLDER_ID")
        self.temperature = temperature

        if not self.api_key or not self.folder_id:
            raise ModelCallError("ALICE_CONFIGURATION_ERROR")

    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        timeout: float,
        max_output_tokens: int,
    ) -> LLMReply:
        """Отправляет запрос к Alice и возвращает унифицированный ответ."""

        if tools:
            raise ModelCallError("ALICE_TOOLS_NOT_SUPPORTED")

        if timeout <= 0:
            raise ModelCallError("MODEL_TIMEOUT")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "OpenAI-Project": self.folder_id,
            "Content-Type": "application/json",
        }

        payload = {
            "model": f"gpt://{self.folder_id}/{self.MODEL}",
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_output_tokens,
            "service_tier": "default",
            "stream": False,
        }

        started_at = monotonic()

        try:
            response = requests.post(
                url=f"{self.BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            )

        except requests.Timeout:
            raise ModelCallError(
                "MODEL_TIMEOUT",
                metrics=ModelMetrics(
                    provider_stage="alice",
                    provider_ms=round(
                        (monotonic() - started_at) * 1000
                    ),
                ),
            ) from None

        except requests.RequestException:
            raise ModelCallError(
                "MODEL_TRANSPORT",
                metrics=ModelMetrics(
                    provider_stage="alice",
                    provider_ms=round(
                        (monotonic() - started_at) * 1000
                    ),
                ),
            ) from None

        provider_ms = round(
            (monotonic() - started_at) * 1000
        )

        provider_request_id = response.headers.get("x-request-id")
        try:
            data = response.json()
        except ValueError:
            data = None
        metrics = ModelMetrics.from_usage(
            data.get("usage") if isinstance(data, dict) else None,
            provider_stage="alice",
            provider_ms=provider_ms,
            provider_request_id=provider_request_id,
            provider_model=self.MODEL,
            provider_http_status=response.status_code,
        )

        if not response.ok:
            retry_after = None

            try:
                retry_after = float(
                    response.headers.get("Retry-After", "")
                )

                if retry_after < 0:
                    retry_after = None

            except (ValueError, TypeError):
                pass

            raise ModelCallError(
                f"MODEL_HTTP_{response.status_code}",
                retry_after=retry_after,
                metrics=metrics,
            )

        try:
            choice = data["choices"][0]
            message = choice["message"]

            content = message.get("content") or ""
            finish_reason = choice.get("finish_reason")

            if not isinstance(content, str):
                raise TypeError("Invalid content")

        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelCallError(
                "INVALID_MODEL_RESPONSE",
                metrics=metrics,
            ) from None

        metrics = replace(metrics, finish_reason=finish_reason)

        if finish_reason == "length":
            raise ModelCallError(
                "MODEL_OUTPUT_LIMIT",
                metrics=metrics,
            )

        if finish_reason == "content_filter":
            raise ModelCallError(
                "MODEL_CONTENT_FILTER",
                metrics=metrics,
            )

        if message.get("tool_calls") or message.get("function_call"):
            raise ModelCallError(
                "UNEXPECTED_TOOL_CALL",
                metrics=metrics,
            )

        return LLMReply(
            content=content,
            metrics=metrics,
        )
