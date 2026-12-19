import json

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.agents.gigachat_client import GigaChatLLM


@pytest.fixture
def adapter(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "GIGACHAT_CREDENTIALS",
        "synthetic-test-credential",
    )

    bundle = tmp_path / "test-ca.pem"
    bundle.write_text("test certificate")

    return GigaChatLLM(
        ca_bundle_file=str(bundle)
    )


def mock_response(arguments):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    function_call=SimpleNamespace(
                        name="submit_result",
                        arguments=arguments,
                    ),
                    functions_state_id=None,
                )
            )
        ]
    )


def messages_with_tool_result():
    return [
        {
            "role": "user",
            "content": "Test",
        },
        {
            "role": "function",
            "name": "search_catalog",
            "content": "{}",
        },
    ]


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_structured_result(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value

    expected = {
        "role": "musicologist",
        "status": "ok",
        "claims": [],
        "recording_ids": ["R1"],
    }

    client.chat.return_value = mock_response(expected)

    reply = adapter.complete(
        messages=messages_with_tool_result(),
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert reply.tool_call is None
    assert json.loads(reply.content) == expected

    payload = client.chat.call_args.args[0]

    assert payload.model_dump(
        mode="json",
        exclude_none=True,
    )["function_call"] == {
        "name": "submit_result"
    }


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_empty_result(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value

    client.chat.return_value = mock_response({
        "role": "historian",
        "status": "empty",
        "claims": [],
        "recording_ids": [],
    })

    reply = adapter.complete(
        messages=messages_with_tool_result(),
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert json.loads(
        reply.content
    )["reason_code"] == "NO_FINDINGS"


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_premature_submission_not_accepted(
    mock_giga,
    adapter,
):
    client = mock_giga.return_value.__enter__.return_value

    client.chat.return_value = mock_response({
        "role": "musicologist",
        "status": "ok",
    })

    reply = adapter.complete(
        messages=[
            {"role": "user", "content": "Test"}
        ],
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert reply.tool_call is not None
    assert reply.tool_call.name == "submit_result"