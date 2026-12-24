from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from gigachat.exceptions import RateLimitError, UnprocessableEntityError

from backend.app.agents.concurrency import GIGACHAT_LIMITER
from backend.app.agents.gigachat_client import GigaChatLLM
from backend.app.agents.llm import ModelCallError
from backend.app.agents.observability import ResearchCancelled, RunControl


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


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_disconnect_while_waiting_for_shared_limiter(mock_giga, adapter, monkeypatch):
    control = RunControl(lambda event: None)
    model = GigaChatLLM(ca_bundle_file=str(adapter.ca_bundle), run_control=control)

    @contextmanager
    def acquire(timeout, checkpoint):
        assert checkpoint == control.checkpoint
        control.cancelled.set()
        yield timeout

    monkeypatch.setattr(GIGACHAT_LIMITER, "acquire", acquire)
    with pytest.raises(ResearchCancelled):
        model.complete(messages=[], tools=[], timeout=2, max_output_tokens=10)
    mock_giga.assert_not_called()


def make_response(
    content="",
    function_call=None,
    state_id=None,
):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    function_call=function_call,
                    functions_state_id=state_id,
                )
            )
        ]
    )


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_text_response(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value

    client.chat.return_value = make_response(
        content='{"result": "ok"}'
    )

    reply = adapter.complete(
        messages=[
            {"role": "user", "content": "Test"}
        ],
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert reply.content == '{"result": "ok"}'
    assert reply.tool_call is None


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_tool_call_response(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value

    client.chat.return_value = make_response(
        function_call=SimpleNamespace(
            name="search_catalog",
            arguments={
                "country_key": "ENGLAND",
                "year": 1975,
            },
        ),
        state_id="test-state",
    )

    reply = adapter.complete(
        messages=[
            {"role": "user", "content": "Test"}
        ],
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert reply.tool_call.name == "search_catalog"
    assert reply.tool_call.arguments["year"] == 1975
    assert reply.state_id == "test-state"


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_secure_connection_settings(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value
    client.chat.return_value = make_response("OK")

    adapter.complete(
        messages=[
            {"role": "user", "content": "Test"}
        ],
        tools=[],
        timeout=7,
        max_output_tokens=100,
    )

    settings = mock_giga.call_args.kwargs

    assert settings["verify_ssl_certs"] is True
    assert settings["max_retries"] == 0
    assert 0 < settings["timeout"] <= 7
    assert settings["base_url"] == "https://api.giga.chat/v1"
    assert settings["ca_bundle_file"] == str(adapter.ca_bundle)


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_timeout(mock_giga, adapter):
    client = mock_giga.return_value.__enter__.return_value

    client.chat.side_effect = httpx.ReadTimeout(
        "Test timeout"
    )

    with pytest.raises(
        TimeoutError,
        match="MODEL_TIMEOUT",
    ):
        adapter.complete(
            messages=[
                {"role": "user", "content": "Test"}
            ],
            tools=[],
            timeout=10,
            max_output_tokens=100,
        )


def test_missing_ca_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "GIGACHAT_CREDENTIALS",
        "synthetic-test-credential",
    )

    with pytest.raises(ValueError):
        GigaChatLLM(
            ca_bundle_file=str(tmp_path / "missing.pem")
        )


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_shared_limiter_across_adapters(
    mock_giga,
    adapter,
):
    """Два экземпляра адаптера используют общий лимит."""

    second_adapter = GigaChatLLM(
        ca_bundle_file=str(adapter.ca_bundle)
    )

    client = mock_giga.return_value.__enter__.return_value

    barrier = Barrier(2, timeout=5)
    lock = Lock()

    active = 0
    peak = 0

    def fake_chat(payload):
        nonlocal active, peak

        with lock:
            active += 1
            peak = max(peak, active)

        try:
            Event().wait(0.1)
            return make_response("OK")
        finally:
            with lock:
                active -= 1

    client.chat.side_effect = fake_chat

    def complete(instance):
        barrier.wait()

        return instance.complete(
            messages=[
                {"role": "user", "content": "Test"}
            ],
            tools=[],
            timeout=5,
            max_output_tokens=100,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(complete, adapter)
        second = pool.submit(complete, second_adapter)

        assert first.result(timeout=10).content == "OK"
        assert second.result(timeout=10).content == "OK"

    assert peak == 1
    assert active == 0
    assert client.chat.call_count == 2


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_queue_timeout_prevents_api_call(
    mock_giga,
    adapter,
):
    """При исчерпании бюджета запрос не отправляется."""

    with GIGACHAT_LIMITER.acquire(timeout=5):

        with pytest.raises(
            TimeoutError,
            match="REQUEST_QUEUE_TIMEOUT",
        ):
            adapter.complete(
                messages=[
                    {"role": "user", "content": "Test"}
                ],
                tools=[],
                timeout=0.05,
                max_output_tokens=100,
            )

    mock_giga.assert_not_called()


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_remaining_budget_passed_to_sdk(
    mock_giga,
    adapter,
    monkeypatch,
):
    """SDK получает оставшийся бюджет после ожидания."""

    class ControlledLimiter:

        @contextmanager
        def acquire(self, timeout):
            assert timeout == 10
            yield 3.5

    monkeypatch.setattr(
        "backend.app.agents.gigachat_client.GIGACHAT_LIMITER",
        ControlledLimiter(),
    )

    client = mock_giga.return_value.__enter__.return_value
    client.chat.return_value = make_response("OK")

    adapter.complete(
        messages=[
            {"role": "user", "content": "Test"}
        ],
        tools=[],
        timeout=10,
        max_output_tokens=100,
    )

    assert mock_giga.call_args.kwargs["timeout"] == 3.5


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_api_failure_releases_shared_permission(
    mock_giga,
    adapter,
):
    """Ошибка API не блокирует следующий запрос."""

    second_adapter = GigaChatLLM(
        ca_bundle_file=str(adapter.ca_bundle)
    )

    client = mock_giga.return_value.__enter__.return_value

    client.chat.side_effect = [
        RuntimeError("Synthetic API failure"),
        make_response("OK"),
    ]

    arguments = {
        "messages": [
            {"role": "user", "content": "Test"}
        ],
        "tools": [],
        "timeout": 1,
        "max_output_tokens": 100,
    }

    with pytest.raises(
        RuntimeError,
        match="Synthetic API failure",
    ):
        adapter.complete(**arguments)

    reply = second_adapter.complete(**arguments)

    assert reply.content == "OK"
    assert client.chat.call_count == 2


@patch("backend.app.agents.gigachat_client.GigaChat")
@pytest.mark.parametrize(("exception", "code", "delay", "stage"), [
    (RateLimitError("https://example.test/api/v2/oauth", 429, b"private", httpx.Headers({"Retry-After": "2"})),
     "MODEL_HTTP_429", 2, "auth"),
    (UnprocessableEntityError("https://example.test/chat/completions", 422, b"private", None),
     "MODEL_HTTP_422", None, "chat"),
    (httpx.ConnectError("private"), "MODEL_TRANSPORT", 0.5, None),
])
def test_provider_diagnostics_are_sanitized_and_retries_are_classified(mock_giga, adapter, exception, code, delay, stage):
    mock_giga.return_value.__enter__.return_value.chat.side_effect = exception
    with pytest.raises(ModelCallError) as caught:
        adapter.complete(messages=[], tools=[], timeout=2, max_output_tokens=10)
    assert str(caught.value) == code
    assert caught.value.retry_after == delay
    assert (caught.value.metrics.provider_stage if caught.value.metrics else None) == stage


@patch("backend.app.agents.gigachat_client.GigaChat")
def test_output_limit_is_not_parsed_as_a_complete_response(mock_giga, adapter):
    response = make_response(content="partial")
    response.choices[0].finish_reason = "length"
    response.usage = SimpleNamespace(prompt_tokens=840, completion_tokens=100)
    mock_giga.return_value.__enter__.return_value.chat.return_value = response
    with pytest.raises(ModelCallError, match="MODEL_OUTPUT_LIMIT") as caught:
        adapter.complete(messages=[], tools=[], timeout=2, max_output_tokens=100)
    fields = caught.value.metrics.trace_fields()
    assert fields.pop("queue_ms") >= 0 and fields.pop("provider_ms") >= 0
    assert fields == {
        "prompt_tokens": 840, "completion_tokens": 100, "finish_reason": "length",
        "provider_model": "GigaChat-3-Ultra",
        "provider_stage": "chat",
    }
