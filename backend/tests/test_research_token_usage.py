import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from gigachat.exceptions import ResponseError

from backend.app import api_research
from backend.app.agents import alice_client, gigachat_client
from backend.app.auth import AuthSettings
from backend.app.catalog.repository import CatalogRecording, CatalogRepository
from backend.app.main import create_app


ERA = {"country_key": "RU", "year": 2018}


def giga(prompt=10, completion=4, *, finish="stop", usage=True):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason=finish,
            message=SimpleNamespace(
                content="Подготовленный рассказ о выбранной эпохе.",
                function_call=None,
                functions_state_id=None,
            ),
        )],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion) if usage else None,
    )


def alice(prompt=7, completion=3, *, finish="stop", status=200, usage=True, total=None):
    body = {"choices": [{"finish_reason": finish, "message": {"content": "REVIEW_UNCHANGED"}}]}
    if usage:
        body["usage"] = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}
    return SimpleNamespace(
        ok=status == 200, status_code=status, headers={"Retry-After": "0"},
        json=lambda: body,
    )


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.touch()
    monkeypatch.setattr(gigachat_client, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "test-credential")
    monkeypatch.setenv("GIGACHAT_CA_BUNDLE_FILE", str(bundle))
    monkeypatch.setenv("YANDEX_API_KEY", "test-key")
    monkeypatch.setenv("YANDEX_FOLDER_ID", "test-folder")

    chat = Mock(return_value=giga())
    context = Mock()
    context.__enter__ = Mock(return_value=SimpleNamespace(chat=chat))
    context.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(gigachat_client, "GigaChat", Mock(return_value=context))
    post = Mock(return_value=alice())
    monkeypatch.setattr(alice_client.requests, "post", post)

    repo = CatalogRepository(tmp_path / "research.db")
    for recording_id in ("track-a", "track-b"):
        repo.add_recording(CatalogRecording(
            recording_id=recording_id, title=recording_id, artist="Test artist",
            country_key="RU", release_year=2018, popularity_year=2018, evidence_ids=[],
        ))
    app = create_app(repository=repo, music_service=object(), auth_settings=AuthSettings())
    with TestClient(app, base_url="http://localhost") as client:
        yield SimpleNamespace(client=client, repo=repo, chat=chat, post=post)


def stream(workflow, recording_id="track-a"):
    response = workflow.client.post("/api/research/stream", json={**ERA, "recording_id": recording_id})
    assert response.status_code == 200
    frames = [frame.splitlines() for frame in response.text.strip().split("\n\n")]
    name, data = frames[-1]
    assert name == "event: research_finished"
    return json.loads(data.removeprefix("data: "))


def assert_usage(result, prompt, completion, total, *, calls, measured=None, complete=True):
    assert result["model_calls"] == calls
    assert result["token_usage"] == {
        "prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total,
        "measured_calls": calls if measured is None else measured, "complete": complete,
    }


def assert_archived_usage(workflow, result):
    with closing(sqlite3.connect(workflow.repo.db_path)) as db:
        payload, = db.execute(
            "SELECT payload FROM research_runs WHERE run_id = ?", (result["run_id"],),
        ).fetchone()
    history = json.loads(payload)
    assert history["token_usage"] == result["token_usage"]
    assert history["model_calls"] == result["model_calls"]


def test_five_agents_sum_both_providers_and_ignore_verification_summaries(workflow):
    result = stream(workflow)
    assert (workflow.chat.call_count, workflow.post.call_count) == (5, 5)
    assert len(result["narratives"]) == 5
    assert_usage(result, 85, 35, 120, calls=10)
    assert_archived_usage(workflow, result)

    trace = result["agent_trace"]
    summaries = [event for event in trace if event["event"] == "verification_finished"]
    finished = [event for event in trace if event["event"] == "model_finished"]
    assert len(summaries) == 5 and len(finished) == 10
    assert all(event["prompt_tokens"] == 7 for event in summaries)
    assert sum(event["prompt_tokens"] for event in finished) == 85

    # Even a repeated terminal event for one attempt does not add a second charge.
    events = [api_research.TraceEvent.model_validate(event) for event in trace + [finished[0]]]
    assert api_research.ResearchService._tokens(events, 10).model_dump() == result["token_usage"]


@pytest.mark.parametrize("provider", ["GigaChat", "Alice"])
def test_moderation_counts_reported_usage_without_retry(workflow, provider):
    if provider == "GigaChat":
        workflow.chat.side_effect = [giga(2, 0, finish="blacklist"), *[giga()] * 4]
        expected = (70, 28, 98, 9)
    else:
        workflow.post.side_effect = [alice(2, 0, finish="content_filter"), *[alice()] * 4]
        expected = (80, 32, 112, 10)

    result = stream(workflow)
    prompt, completion, total, calls = expected
    assert_usage(result, prompt, completion, total, calls=calls)
    assert sum(event["event"] == "model_finished" and event["diagnostic_code"] == "MODEL_CONTENT_FILTER"
               for event in result["agent_trace"]) == 1
    assert (workflow.chat.call_count, workflow.post.call_count) == (5, calls - 5)


def test_retry_charges_error_attempts_that_report_usage(workflow):
    error = ResponseError(
        "https://example.test/chat/completions", 503,
        b'{"usage":{"prompt_tokens":2,"completion_tokens":1}}', None,
    )
    workflow.chat.side_effect = [error, *[giga()] * 5]
    workflow.post.side_effect = [alice(3, 0, status=503), *[alice()] * 5]
    result = stream(workflow)
    assert (workflow.chat.call_count, workflow.post.call_count) == (6, 6)
    assert_usage(result, 90, 36, 126, calls=12)
    assert_archived_usage(workflow, result)


@pytest.mark.parametrize("kind", ["missing", "partial", "total-only", "zero"])
def test_missing_partial_and_zero_usage_are_distinct(workflow, kind):
    workflow.chat.return_value = giga(usage=False)
    workflow.post.return_value = alice(usage=False)
    if kind == "partial":
        workflow.post.return_value = alice(7, None)
        workflow.post.side_effect = [alice(status=503, usage=False), *[alice(7, None)] * 5]
    elif kind == "total-only":
        workflow.post.return_value = alice(None, None, total=9)
    elif kind == "zero":
        workflow.chat.return_value = giga(0, 0)
        workflow.post.return_value = alice(0, 0)

    result = stream(workflow)
    if kind == "missing":
        assert result["model_calls"] == 10 and result["token_usage"] is None
    elif kind == "partial":
        assert_usage(result, 35, None, 35, calls=11, measured=5, complete=False)
    elif kind == "total-only":
        assert_usage(result, None, None, 45, calls=10, measured=5, complete=False)
    else:
        assert_usage(result, 0, 0, 0, calls=10)
    assert_archived_usage(workflow, result)


def test_mixed_and_fully_cached_runs_never_reuse_historical_tokens(workflow):
    first = stream(workflow)
    assert_usage(first, 85, 35, 120, calls=10)
    mixed = stream(workflow, "track-b")
    assert_usage(mixed, 17, 7, 24, calls=2)
    assert sum(item["origin"] == "cache" for item in mixed["narratives"]) == 4
    assert_archived_usage(workflow, mixed)

    cached = stream(workflow, "track-a")
    assert_usage(cached, 0, 0, 0, calls=0)
    assert len(cached["narratives"]) == 5 and all(item["origin"] == "cache" for item in cached["narratives"])
    assert (workflow.chat.call_count, workflow.post.call_count) == (6, 6)
    assert_archived_usage(workflow, first)
