import os
import sys
import json

from pathlib import Path

import httpx

from dotenv import load_dotenv
from gigachat import GigaChat
from gigachat.models import Chat

from backend.app.agents.concurrency import GIGACHAT_LIMITER
from backend.app.agents.llm import (
    LLMReply,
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


class GigaChatLLM:
    """Адаптер реальной модели GigaChat."""

    mode = "live"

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
            request_tools.append(RESULT_TOOL)

            function_call = {
                "name": "submit_result",
            }

            request_messages.append({
                "role": "user",
                "content": (
                    "Submit your final result using submit_result. "
                    "Write factual claims in Russian. "
                    "Use exact evidence IDs from the search result. "
                    "Use empty status if no evidence is available. "
                    "Do not invent facts or identifiers."
                ),
            })

        try:
            # Все экземпляры адаптера используют один
            # ограничитель параллельных обращений.
            with GIGACHAT_LIMITER.acquire(timeout) as remaining:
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

        message = response.choices[0].message

        tool_call = None

        if message.function_call is not None:

            name = message.function_call.name
            arguments = message.function_call.arguments

            if isinstance(arguments, str):
                arguments = json.loads(arguments)

            if name == "submit_result" and has_tool_result:
                result = dict(arguments)

                if result.get("status") == "empty":
                    result["reason_code"] = "NO_FINDINGS"

                return LLMReply(
                    content=json.dumps(
                        result,
                        ensure_ascii=False,
                    )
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
        )