import os
import sys
import json
import math

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx

from dotenv import load_dotenv
from gigachat import GigaChat
from gigachat.exceptions import LengthFinishReasonError, RateLimitError, ResponseError
from gigachat.models import Chat
from pydantic import TypeAdapter

from backend.app.agents.concurrency import GIGACHAT_LIMITER
from backend.app.agents.contracts import MusicCategory, MusicEntity
from backend.app.agents.llm import (
    LLMReply,
    ModelCallError,
    ModelMetrics,
    ToolCall,
)

from backend.app.agents.observability import RunControl


RESULT_TOOL = {
    "name": "submit_result",
    "description": "Submit independent facts grounded in the supplied material.",
    "parameters": {
        "type": "object",
        "properties": {
            "role": {"type": "string"},
            "status": {"type": "string", "enum": ["ok", "empty"]},
            "claims": {"type": "array", "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "One self-contained Russian sentence."}},
                "required": ["text"],
            }},
        },
        "required": ["role", "status", "claims"],
    },
}


def research_result_tool(messages: list[dict]) -> dict:
    snapshot = json.loads(next(msg["content"] for msg in reversed(messages) if msg["role"] == "function"))
    tool = deepcopy(RESULT_TOOL)
    fields = tool["parameters"]["properties"]
    if snapshot.get("role"):
        fields["role"]["enum"] = [snapshot["role"]]
    music = snapshot.get("role") == "musicologist"
    fields["claims"]["maxItems"] = (10 if music else 7) if snapshot.get("evidence") else 0
    if music:
        item = fields["claims"]["items"]
        item["properties"]["music_entity"] = TypeAdapter(MusicEntity).json_schema()
        item["properties"]["music_category"] = TypeAdapter(MusicCategory).json_schema()
        item["required"].extend(("music_entity", "music_category"))
    return tool


def _metrics(response) -> ModelMetrics:
    usage = getattr(response, "usage", None)
    reason = getattr(response.choices[0], "finish_reason", None) if response.choices else None
    return ModelMetrics.from_usage(
        usage,
        provider_stage="chat",
        finish_reason=reason if reason in {"stop", "function_call", "length", "error", "blacklist"} else None,
    )


class GigaChatLLM:
    """Адаптер реальной модели GigaChat."""

    mode = "live"
    supports_result_repair = True
    supports_verdict_batch = True

    def __init__(
        self,
        model: str = "GigaChat-3-Ultra",
        ca_bundle_file: str | None = None,
        *,
        run_control: RunControl | None = None,
    ):
        load_dotenv(dotenv_path=Path.cwd() / ".env")

        if not os.getenv("GIGACHAT_CREDENTIALS"):
            raise ValueError("GigaChat credentials not configured")

        self.model = model
        self.run_control = run_control
        self.ca_bundle = Path(
            ca_bundle_file
            or os.getenv("GIGACHAT_CA_BUNDLE_FILE")
            or (
                Path(sys.prefix)
                / "certs"
                / "gigachat-ca.pem"
            )
        )

        if not self.ca_bundle.is_file():
            raise ValueError("GigaChat CA bundle not found")

    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        timeout: float,
        max_output_tokens: int,
    ) -> LLMReply:

        has_tool_result = any(
            message.get("role") == "function"
            for message in messages
        )

        request_messages = list(messages)
        request_tools = list(tools)
        function_call = "auto" if tools else "none"

        if len(tools) == 1 and tools[0]["name"] == "submit_verdicts":
            function_call = {"name": "submit_verdicts"}
        if has_tool_result:
            request_tools.append(research_result_tool(messages))

            function_call = {
                "name": "submit_result",
            }

            request_messages.append({
                "role": "user",
                "content": (
                    "Submit your final result using submit_result. "
                    "Cover the distinct evidenced facts in Russian in narrative order. "
                    "Use empty status if no evidence is available. "
                    "Do not invent facts."
                ),
            })

        queued_at = monotonic()
        queue_ms = None
        call_at = None

        def timed(metrics):
            return replace(metrics, queue_ms=queue_ms,
                           provider_model=self.model,
                           provider_ms=round((monotonic() - call_at) * 1000) if call_at is not None else None)

        try:
            # Все экземпляры адаптера используют один
            # ограничитель параллельных обращений.
            lease = (GIGACHAT_LIMITER.acquire(timeout, self.run_control.checkpoint)
                     if self.run_control is not None else GIGACHAT_LIMITER.acquire(timeout))
            with lease as remaining:
                call_at = monotonic()
                queue_ms = round((call_at - queued_at) * 1000)
                if self.run_control is not None:
                    self.run_control.checkpoint()

                with GigaChat(
                    model=self.model,
                    base_url="https://api.giga.chat/v1",
                    verify_ssl_certs=True,
                    ca_bundle_file=str(self.ca_bundle),
                    timeout=remaining,
                    max_retries=0,
                ) as client:

                    response = client.chat(
                        Chat(
                            messages=request_messages,
                            functions=request_tools,
                            function_call=function_call,
                            temperature=0.1 if (
                                any(tool.get("name") == "submit_verdicts" for tool in tools)
                                or any(
                                    message.get("role") == "system"
                                    and message.get("content", "").startswith(
                                        "Ты фактчекер проекта Melodia."
                                    )
                                    for message in messages
                                )
                            ) else 0.4,
                            max_tokens=max_output_tokens,
                        )
                    )

        except httpx.TimeoutException:
            raise TimeoutError("MODEL_TIMEOUT") from None
        except LengthFinishReasonError as error:
            raise ModelCallError("MODEL_OUTPUT_LIMIT", metrics=timed(_metrics(error.completion))) from None
        except ResponseError as error:
            status = error.status_code
            stage = "auth" if "oauth" in urlsplit(str(error.url)).path.casefold() else "chat"
            delay = None
            if 500 <= status < 600 or status == 408:
                delay = 0.5
            elif isinstance(error, RateLimitError):
                requested = error.retry_after
                if math.isfinite(requested) and requested > 0:
                    delay = requested
            try:
                body = json.loads(error.content) if error.content else None
            except ValueError:
                body = None
            usage = body.get("usage") if stage == "chat" and isinstance(body, dict) else None
            raise ModelCallError(
                f"MODEL_HTTP_{status}", retry_after=delay,
                metrics=timed(ModelMetrics.from_usage(usage, provider_stage=stage, provider_http_status=status)),
            ) from None
        except httpx.TransportError:
            raise ModelCallError("MODEL_TRANSPORT", retry_after=0.5, metrics=timed(ModelMetrics())) from None

        metrics = timed(_metrics(response))
        if not response.choices:
            raise ModelCallError("MODEL_INVALID_RESPONSE", retry_after=0, metrics=metrics)
        if metrics.finish_reason == "length":
            raise ModelCallError("MODEL_OUTPUT_LIMIT", metrics=metrics)
        if metrics.finish_reason == "error":
            raise ModelCallError("MODEL_INVALID_RESPONSE", retry_after=0, metrics=metrics)
        if metrics.finish_reason == "blacklist":
            raise ModelCallError("MODEL_CONTENT_FILTER", metrics=metrics)
        message = response.choices[0].message

        tool_call = None

        if message.function_call is not None:

            name = message.function_call.name
            arguments = message.function_call.arguments

            try:
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if not isinstance(arguments, dict):
                    raise ValueError("function arguments must be an object")
            except ValueError:
                raise ModelCallError("MODEL_INVALID_RESPONSE", retry_after=0, metrics=metrics) from None

            if name == "submit_result" and has_tool_result:
                # Ignore any unsolicited references. The runtime binds prose to its snapshot.
                result = {key: arguments[key] for key in ("role", "status", "claims") if key in arguments}
                if isinstance(result.get("claims"), list):
                    result["claims"] = [
                        {key: row[key] for key in ("text", "music_entity", "music_category") if key in row}
                        if isinstance(row, dict) else row for row in result["claims"]
                    ]

                if result.get("status") == "empty":
                    result["reason_code"] = "NO_FINDINGS"

                return LLMReply(
                    content=json.dumps(
                        result,
                        ensure_ascii=False,
                    ),
                    metrics=metrics,
                )

            tool_call = ToolCall(
                name=name,
                arguments=arguments,
            )

        state_id = getattr(
            message,
            "functions_state_id",
            None,
        )

        return LLMReply(
            content=message.content or "",
            tool_call=tool_call,
            state_id=str(state_id) if state_id else None,
            metrics=metrics,
        )
