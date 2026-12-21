import os
import sys
import json
import math

from copy import deepcopy
from pathlib import Path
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
    "description": (
        "Submit the final research result using only "
        "evidence and recording IDs returned by the search tool."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "role": {
                "type": "string",
                "enum": [
                    "musicologist",
                    "historian",
                    "cultural_expert",
                    "economist",
                    "political_scientist",
                ],
            },
            "status": {
                "type": "string",
                "enum": ["ok", "empty"],
            },
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "claim_id": {
                            "type": "string",
                        },
                        "role": {
                            "type": "string",
                        },
                        "text": {
                            "type": "string",
                            "description": (
                                "One factual statement in Russian"
                            ),
                        },
                        "evidence_ids": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "string",
                            },
                        },
                    },
                    "required": [
                        "claim_id",
                        "role",
                        "text",
                        "evidence_ids",
                    ],
                },
            },
            "recording_ids": {
                "type": "array",
                "items": {
                    "type": "string",
                },
            },
        },
        "required": [
            "role",
            "status",
            "claims",
            "recording_ids",
        ],
    },
}


def research_result_tool(messages: list[dict]) -> dict:
    """Constrain the final function to the last snapshot actually sent to the model."""
    snapshot = json.loads(next(msg["content"] for msg in reversed(messages) if msg["role"] == "function"))
    tool = deepcopy(RESULT_TOOL)
    fields = tool["parameters"]["properties"]
    evidence_ids = [item["evidence_id"] for item in snapshot.get("evidence", [])]
    recording_ids = [item["recording_id"] for item in snapshot.get("recordings", [])]
    claim_fields = fields["claims"]["items"]["properties"]
    if "evidence" in snapshot:
        if evidence_ids:
            claim_fields["evidence_ids"]["items"]["enum"] = evidence_ids
        else:
            fields["claims"]["maxItems"] = 0
    if "recordings" in snapshot:
        if recording_ids:
            fields["recording_ids"]["items"]["enum"] = recording_ids
            claim_fields["recording_id"] = {"type": "string", "enum": recording_ids}
        else:
            fields["recording_ids"]["maxItems"] = 0
    if snapshot.get("role"):
        fields["role"]["enum"] = [snapshot["role"]]
        claim_fields["role"]["enum"] = [snapshot["role"]]
    if snapshot.get("role") == "musicologist":
        claim_fields["music_entity"] = TypeAdapter(MusicEntity).json_schema()
        claim_fields["music_category"] = TypeAdapter(MusicCategory).json_schema()
        required = fields["claims"]["items"]["required"]
        required.extend(("music_entity", "music_category"))
        if recording_ids:
            required.append("recording_id")
    return tool


def _metrics(response) -> ModelMetrics:
    usage = getattr(response, "usage", None)
    reason = getattr(response.choices[0], "finish_reason", None) if response.choices else None
    return ModelMetrics(
        prompt_tokens=getattr(usage, "prompt_tokens", None),
        completion_tokens=getattr(usage, "completion_tokens", None),
        finish_reason=reason if reason in {"stop", "function_call", "length", "error", "blacklist"} else None,
    )


class GigaChatLLM:
    """Адаптер реальной модели GigaChat."""

    mode = "live"
    supports_result_repair = True

    def __init__(
        self,
        model: str = "GigaChat-2",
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
                    "Use exact evidence IDs from the search result. "
                    "Use empty status if no evidence is available. "
                    "Do not invent facts or identifiers."
                ),
            })

        try:
            # Все экземпляры адаптера используют один
            # ограничитель параллельных обращений.
            lease = (GIGACHAT_LIMITER.acquire(timeout, self.run_control.checkpoint)
                     if self.run_control is not None else GIGACHAT_LIMITER.acquire(timeout))
            with lease as remaining:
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
                            temperature=0.1,
                            max_tokens=max_output_tokens,
                        )
                    )

        except httpx.TimeoutException:
            raise TimeoutError("MODEL_TIMEOUT") from None
        except LengthFinishReasonError as error:
            raise ModelCallError("MODEL_OUTPUT_LIMIT", metrics=_metrics(error.completion)) from None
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
            raise ModelCallError(
                f"MODEL_HTTP_{status}", retry_after=delay, metrics=ModelMetrics(provider_stage=stage),
            ) from None
        except httpx.TransportError:
            raise ModelCallError("MODEL_TRANSPORT", retry_after=0.5) from None

        if not response.choices:
            raise ModelCallError("MODEL_INVALID_RESPONSE", retry_after=0)
        metrics = _metrics(response)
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
                result = dict(arguments)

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
