import asyncio
import json
import sqlite3
from contextlib import closing
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from backend.app import api_research, research_cache
from backend.app.agents.contracts import ClassicalScope, EraRequest
from backend.app.agents.graph import ACTIVE_ROLES
from backend.app.agents.llm import FakeLLM, LLMReply, ModelCallError, ModelMetrics
from backend.app.agents.narrative_factchecker import JUDGE_PROMPT
from backend.app.agents.narrative_prompts import ROLE_PROMPTS, SYSTEM_PROMPT
from backend.app.auth import AuthSettings
from backend.app.catalog.classical import WORKS
from backend.app.catalog.repository import CatalogRecording, CatalogRepository
from backend.app.main import create_app


ERA = {"country_key": "RU", "year": 2018}
SELECTION = {**ERA, "recording_id": "track-a"}
ORIGINAL = "## Композиция\nПервоначальный рассказ о треке.\n## История создания\nВ тексте указан ошибочный год."
CORRECTED = "## Композиция\nПервоначальный рассказ о треке.\n## История создания\nВ тексте уточнён год."
GENERATED = LLMReply(content=ORIGINAL, metrics=ModelMetrics(10, 4))
VERIFIED = LLMReply(content="REVIEW_UNCHANGED", metrics=ModelMetrics(7, 3))


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    repo = CatalogRepository(tmp_path / "direct.db")
    for recording_id, artist, country, year in (
        ("track-a", "Test artist", "RU", 2018),
        ("track-b", "Other test artist", "RU", 2018),
        ("track-us", "Test artist", "US", 2018),
        ("track-2019", "Test artist", "RU", 2019),
    ):
        repo.add_recording(CatalogRecording(
            recording_id=recording_id, title=recording_id, artist=artist,
            country_key=country, release_year=year, popularity_year=year, evidence_ids=[],
        ))

    def forbid_default(*args, **kwargs):
        pytest.fail("A provider default must be replaced or explicitly stubbed in this test")

    monkeypatch.setattr(api_research, "GigaChatLLM", forbid_default)
    monkeypatch.setattr(api_research, "AliceClient", forbid_default)

    def make(**kwargs):
        return create_app(
            repository=repo, music_service=object(), auth_settings=AuthSettings(), **kwargs,
        )

    return make


def scripted(replies):
    model = FakeLLM(replies)
    model.complete = Mock(wraps=model.complete)
    return model


def stream(client, selection=SELECTION, *, path="/api/research/stream"):
    response = client.post(path, json=selection)
    assert response.status_code == 200
    frames = []
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        frames.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert frames[0][0] == "research_started" and frames[-1][0] == "research_finished"
    return frames[-1][1], frames


@pytest.mark.parametrize(("replace_generator", "replace_judge"), [
    (True, False), (False, True), (True, True),
], ids=["generator-only", "judge-only", "both"])
def test_model_substitution_keeps_the_direct_workflow(make_app, monkeypatch, replace_generator, replace_judge):
    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)
    generator_factory = Mock(return_value=generator)
    judge_factory = Mock(return_value=judge)
    kwargs = {}
    if replace_generator:
        kwargs["generator_factory"] = generator_factory
    else:
        monkeypatch.setattr(api_research, "GigaChatLLM", generator_factory)
    if replace_judge:
        kwargs["judge_factory"] = judge_factory
    else:
        monkeypatch.setattr(api_research, "AliceClient", judge_factory)

    with TestClient(make_app(**kwargs), base_url="http://localhost") as client:
        # Also exercise the default recording selection in the direct workflow.
        result, events = stream(client, ERA)

    generator_factory.assert_called_once()
    control = (
        generator_factory.call_args.args[0]
        if replace_generator else generator_factory.call_args.kwargs["run_control"]
    )
    assert isinstance(control, api_research.RunControl)
    judge_factory.assert_called_once_with()
    assert result["recording_id"] == "track-a"
    assert events[0][1].get("recording_id") == result["recording_id"]
    assert generator.calls == judge.calls == 5
    assert result["model_calls"] == 10 and result["tool_calls"] == 0
    assert result["published_claims"] == [] and result["factchecks"] == []
    assert {item["role"] for item in result["narratives"]} == set(ACTIVE_ROLES)
    assert all(item["review_status"] == "model_reviewed" for item in result["narratives"])
    assert result["token_usage"]["total_tokens"] == 120

    for role in ACTIVE_ROLES:
        messages, = [
            call.kwargs["messages"] for call in generator.complete.call_args_list
            if call.kwargs["messages"][1]["content"].startswith(ROLE_PROMPTS[role] + "\n\n")
        ]
        assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
        scope = json.loads(messages[1]["content"].split("Контекст исследования:\n", 1)[1])
        assert {k: scope[k] for k in ERA} == ERA
        if role == "musicologist":
            assert (scope["title"], scope["artist"]) == ("track-a", "Test artist")

    for call in judge.complete.call_args_list:
        system, user = call.kwargs["messages"]
        assert system == {"role": "system", "content": JUDGE_PROMPT}
        assert user["content"].endswith("Рассказ для проверки:\n" + ORIGINAL)
        scope = json.loads(user["content"].split("\n\n", 1)[0].split("\n", 1)[1])
        assert {k: scope[k] for k in ERA} == ERA
    assert all(call.kwargs["tools"] == [] for model in (generator, judge) for call in model.complete.call_args_list)

    checked = [entry for name, entry in events if name == "verification_finished"]
    assert {e["category_role"] for e in checked} == set(ACTIVE_ROLES)
    assert all(e["role"] == "factchecker" and e["status"] == "model_reviewed" for e in checked)
    assert all(e["run_id"] == result["run_id"] for e in checked)


def test_judge_can_replace_a_narrative(make_app):
    corrected = LLMReply(content=CORRECTED)
    generator, judge = scripted([GENERATED] * 5), scripted([corrected] * 5)
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        result, _ = stream(client)
    assert len(result["narratives"]) == 5
    assert all(n["text"] == CORRECTED and n["review_status"] == "model_reviewed" for n in result["narratives"])


LONG_MUSIC_REPORT = (
    "## Композиция\n"
    "В записи слышны фортепиано и струнные. Мелодия возвращается после инструментального вступления.\n\n"
    "## История создания\n"
    "Автор сначала подготовил черновик. Затем музыканты пересмотрели аранжировку и записали студийную версию."
)
MUSIC_CORRECTION = LONG_MUSIC_REPORT.replace("фортепиано", "гитара")
FORMATTED_CORRECTION = (
    MUSIC_CORRECTION.replace("## Композиция", "**1. Композиция:**")
    .replace("## История создания\n", "2) __История создания__: ")
)


@pytest.mark.parametrize(("reply", "reason"), [
    pytest.param(LLMReply(content=" \nREVIEW_UNCHANGED\n"), None, id="unchanged"),
    pytest.param(LLMReply(content="REVIEW_UNCERTAIN"), "JUDGE_UNCERTAIN", id="uncertain"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION), None, id="complete-correction"),
    pytest.param(LLMReply(content="   "), "INVALID_JUDGE_RESPONSE", id="empty"),
    pytest.param(LLMReply(content="***\n…"), "INVALID_JUDGE_RESPONSE", id="markup-only"),
    pytest.param(LLMReply(content="**Примечание редактора:** уточнены факты исходного текста."),
                 "JUDGE_EDITORIAL_COMMENT", id="editorial-only"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION + "\n> Примечание: В исходном тексте была ошибка."),
                 "JUDGE_EDITORIAL_COMMENT", id="editorial-suffix"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION + "\nКомментарий: я уточнил год выпуска."),
                 "JUDGE_EDITORIAL_COMMENT", id="generic-editorial-label"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION + " (Комментарий судьи: исправлен год.)"),
                 "JUDGE_EDITORIAL_COMMENT", id="inline-editorial-comment"),
    pytest.param(LLMReply(content="REVIEW_UNCERTAIN\n" + MUSIC_CORRECTION),
                 "JUDGE_SERVICE_MARKERS", id="uncertain-with-body"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION + " **REVIEW_UNCHANGED**"),
                 "JUDGE_SERVICE_MARKERS", id="inline-marker"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION + "\n<!-- заметка -->"),
                 "JUDGE_SERVICE_MARKERS", id="hidden-comment"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION.replace("## История создания\n", "")),
                 "JUDGE_MISSING_MUSIC_SECTIONS", id="missing-section"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION.split("## История создания")[0] + "## История создания\n—"),
                 "JUDGE_MISSING_MUSIC_SECTIONS", id="section-without-body"),
    pytest.param(LLMReply(content="Композиция\nЗвучит музыка.\nИстория создания\nРабота завершилась."),
                 "EXCESSIVE_SHORTENING", id="too-short"),
    pytest.param(LLMReply(content=FORMATTED_CORRECTION), None, id="markdown-variants"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION.replace("## История создания", "### История создания песни «Тест»")),
                 None, id="heading-with-title"),
    pytest.param(ModelCallError("MODEL_CONTENT_FILTER"), "MODEL_CONTENT_FILTER", id="moderation"),
    pytest.param(ModelCallError("MODEL_TIMEOUT"), "MODEL_TIMEOUT", id="provider-error"),
    pytest.param(LLMReply(content=MUSIC_CORRECTION, metrics=ModelMetrics(finish_reason="length")),
                 "MODEL_OUTPUT_LIMIT", id="truncated-provider-output"),
])
def test_judge_contract_and_cache_preserve_the_original_when_needed(make_app, reply, reason):
    generator, judge = scripted([]), scripted([])
    generator.complete.side_effect = lambda *, messages, **kwargs: (
        LLMReply(content=LONG_MUSIC_REPORT) if generator_role(messages) == "musicologist" else GENERATED
    )

    def judge_response(*, messages, **kwargs):
        if not messages[1]["content"].endswith(LONG_MUSIC_REPORT):
            return VERIFIED
        if isinstance(reply, ModelCallError):
            raise reply
        return reply

    judge.complete.side_effect = judge_response
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        result, events = stream(client)
        preview = client.post("/api/research/context", json=SELECTION)
        assert preview.status_code == 200
        cached, _ = stream(client)

    assert generator.complete.call_count == judge.complete.call_count == 5
    narrative, = [n for n in result["narratives"] if n["role"] == "musicologist"]
    expected = LONG_MUSIC_REPORT if reason or reply.content.strip() == "REVIEW_UNCHANGED" else reply.content
    assert narrative["text"] == expected
    assert narrative["review_status"] == ("unchecked" if reason else "model_reviewed")
    assert narrative["review_reason"] == reason
    assert all(n["review_status"] == "model_reviewed" for n in result["narratives"] if n["role"] != "musicologist")

    review, = [entry for name, entry in events
               if name == "verification_finished" and entry["category_role"] == "musicologist"]
    assert (review["status"], review["diagnostic_code"]) == (narrative["review_status"], reason)
    context, = [entry for entry in result["context_inspector"] if entry["checked_claim_role"] == "musicologist"]
    assert context["review_reason"] == reason
    assert context["original_narrative"] == LONG_MUSIC_REPORT and context["reviewed_narrative"] == expected
    for saved in (cached, preview.json()):
        saved_narrative, = [n for n in saved["narratives"] if n["role"] == "musicologist"]
        assert saved_narrative == {**narrative, "origin": "cache"}
        assert saved["model_calls"] == 0


@pytest.mark.parametrize("role", ["generator", "judge"])
def test_moderation_through_injected_clients(make_app, role):
    generator, judge = scripted([GENERATED] * 5), scripted([VERIFIED] * 5)
    failing = generator if role == "generator" else judge
    successful_reply = GENERATED if role == "generator" else VERIFIED
    failing.complete = Mock(side_effect=[ModelCallError("MODEL_CONTENT_FILTER"), *[successful_reply] * 4])
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        result, events = stream(client)

    traces = [entry for name, entry in events if name == "model_finished"]
    assert sum(entry["diagnostic_code"] == "MODEL_CONTENT_FILTER" for entry in traces) == 1
    assert generator.complete.call_count == 5
    if role == "generator":
        assert len(result["narratives"]) == judge.complete.call_count == 4
        assert all(n["review_status"] == "model_reviewed" for n in result["narratives"])
    else:
        assert len(result["narratives"]) == judge.complete.call_count == 5
        unchecked, = [n for n in result["narratives"] if n["review_status"] == "unchecked"]
        assert unchecked["text"] == ORIGINAL and unchecked["review_reason"] == "MODEL_CONTENT_FILTER"


def test_both_injected_clients_retry_temporary_errors(make_app):
    generator, judge = scripted([]), scripted([])
    generator.complete.side_effect = [ModelCallError("MODEL_HTTP_503", retry_after=0), *[GENERATED] * 5]
    judge.complete.side_effect = [ModelCallError("MODEL_HTTP_429", retry_after=0), *[VERIFIED] * 5]
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        result, events = stream(client)
    assert result["model_calls"] == 12
    assert generator.complete.call_count == judge.complete.call_count == 6
    assert judge.complete.call_args_list[0].kwargs["messages"] == judge.complete.call_args_list[1].kwargs["messages"]
    failures = {entry["diagnostic_code"] for name, entry in events if name == "model_finished" and entry["status"] == "error"}
    assert failures == {"MODEL_HTTP_503", "MODEL_HTTP_429"}


def test_cache_hits_keep_direct_orchestration_and_skip_client_creation_when_full(make_app):
    generator, judge = scripted([GENERATED] * 6), scripted([VERIFIED] * 6)
    generator_factory = Mock(return_value=generator)
    judge_factory = Mock(return_value=judge)
    app = make_app(generator_factory=generator_factory, judge_factory=judge_factory)
    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)
        cached, _ = stream(client)
        mixed, events = stream(client, {**SELECTION, "recording_id": "track-b"})

    assert [initial["model_calls"], cached["model_calls"], mixed["model_calls"]] == [10, 0, 2]
    assert generator.calls == judge.calls == 6
    assert generator_factory.call_count == judge_factory.call_count == 2
    assert all(n["origin"] == "cache" for n in cached["narratives"])
    assert [data["role"] for event, data in events if event == "agent_started"] == ["musicologist"]
    assert sum(n["origin"] == "cache" for n in mixed["narratives"]) == 4


def prompt_scope(messages):
    context = messages[1]["content"].split("Контекст исследования:\n", 1)[1]
    return json.JSONDecoder().raw_decode(context)[0]


def generator_role(messages):
    return next(role for role, instructions in ROLE_PROMPTS.items()
                if messages[1]["content"].startswith(instructions + "\n\n"))


def test_song_switch_changes_only_music_context_for_generator_and_judge(make_app):
    # Distinct text lets us associate actual judge calls with their roles.
    # A cultural event about music is valid without the selected track in the scope.
    stories = {
        role: f"Рассказ роли {role}. Музыкальные события входят в историю эпохи."
        for role in ACTIVE_ROLES
    }
    generator = scripted([])
    generator.complete.side_effect = lambda *, messages, **kwargs: LLMReply(
        content=stories[generator_role(messages)],
    )
    judge = scripted([VERIFIED] * 11)
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)

    def captured(result):
        generator_messages = {
            generator_role(call.kwargs["messages"]): call.kwargs["messages"]
            for call in generator.complete.call_args_list
        }
        judge_messages = {
            role: next(call.kwargs["messages"] for call in judge.complete.call_args_list
                       if call.kwargs["messages"][1]["content"].endswith(stories[role]))
            for role in generator_messages
        }
        assert generator_messages == {
            context["role"]: context["generation_messages"]
            for context in result["context_inspector"]
            if context["generation_messages"]
            and context["diagnostic_origin"] == "fresh"
        }
        assert judge_messages == {
            context["checked_claim_role"]: context["judge_messages"]
            for context in result["context_inspector"]
            if context["judge_messages"]
            and context["diagnostic_origin"] == "fresh"
        }
        assert all(
            context["source_run_id"] == result["run_id"]
            for context in result["context_inspector"]
            if context["diagnostic_origin"] == "fresh"
        )
        generator.complete.reset_mock()
        judge.complete.reset_mock()
        return generator_messages, judge_messages

    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)
        first = captured(initial)
        other = {**SELECTION, "recording_id": "track-b"}
        mixed, events = stream(client, other)
        assert [data["role"] for name, data in events if name == "agent_started"] == ["musicologist"]
        assert generator.complete.call_count == judge.complete.call_count == 1
        assert {n["role"] for n in mixed["narratives"] if n["origin"] == "cache"} == set(ACTIVE_ROLES) - {"musicologist"}
        cached_contexts = [
            context
            for context in mixed["context_inspector"]
            if context["diagnostic_origin"] == "cache"
        ]

        assert len(cached_contexts) == 8

        assert {
            context["role"]: context["generation_messages"]
            for context in cached_contexts
            if context["generation_messages"]
        } == {
            role: messages
            for role, messages in first[0].items()
            if role != "musicologist"
        }

        assert {
            context["checked_claim_role"]: context["judge_messages"]
            for context in cached_contexts
            if context["judge_messages"]
        } == {
            role: messages
            for role, messages in first[1].items()
            if role != "musicologist"
        }

        assert all(
            context["source_run_id"] == initial["run_id"]
            and context["recording_id"] is None
            for context in cached_contexts
        )

        mixed_prompts = captured(mixed)
        refreshed, _ = stream(client, {**other, "force_refresh": True})
        second = captured(refreshed)

    epoch = {**ERA, "country": "Россия"}
    for before, after in zip(first, second, strict=True):
        assert set(before) == set(after) == set(ACTIVE_ROLES)
        for role in ACTIVE_ROLES:
            if role == "musicologist":
                assert prompt_scope(before[role]) == {**epoch, "title": "track-a", "artist": "Test artist"}
                assert prompt_scope(after[role]) == {**epoch, "title": "track-b", "artist": "Other test artist"}
            else:
                assert prompt_scope(before[role]) == epoch
                assert before[role] == after[role]
    assert mixed_prompts == tuple({"musicologist": prompts["musicologist"]} for prompts in second)
    assert next(n["text"] for n in mixed["narratives"] if n["role"] == "cultural_expert") == stories["cultural_expert"]


def test_epoch_cache_isolated_by_country_and_year(make_app):
    generator, judge = scripted([GENERATED] * 15), scripted([VERIFIED] * 15)
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        for selection in (
            SELECTION,
            {"country_key": "US", "year": 2018, "recording_id": "track-us"},
            {"country_key": "RU", "year": 2019, "recording_id": "track-2019"},
        ):
            result, _ = stream(client, selection)
            assert result["model_calls"] == 10 and result["context_cache"]["epoch"] == "miss"
        cached, _ = stream(client)
    assert generator.calls == judge.calls == 15
    assert cached["model_calls"] == 0 and cached["context_cache"]["epoch"] == "hit"


def test_old_epoch_cache_is_ignored_without_losing_song_or_deleting_history(make_app):
    generator, judge = scripted([GENERATED] * 9), scripted([VERIFIED] * 9)
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)
        path = app.state.catalog.db_path
        scope_version = ":" + research_cache.DIRECT_EPOCH_SCOPE_VERSION
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute(
                "UPDATE verified_research SET context_version = replace(context_version, ?, '') "
                "WHERE role <> 'musicologist' AND instr(context_version, ?) > 0",
                (scope_version, scope_version),
            ).rowcount == 4
            old_rows = db.execute("SELECT * FROM verified_research").fetchall()
        assert len(old_rows) == 5

        preview = client.post("/api/research/context", json=SELECTION)
        assert preview.status_code == 200
        assert preview.json()["context_cache"]["epoch"] == "miss"
        assert preview.json()["context_cache"]["music"] == "hit"
        assert [n["role"] for n in preview.json()["narratives"]] == ["musicologist"]
        result, events = stream(client)
        cached, _ = stream(client)
        with closing(sqlite3.connect(path)) as db:
            assert set(old_rows) <= set(db.execute("SELECT * FROM verified_research"))
            assert db.execute(
                "SELECT 1 FROM research_runs WHERE run_id = ?", (initial["run_id"],),
            ).fetchone() == (1,)

    assert {e["role"] for name, e in events if name == "agent_started"} == set(ACTIVE_ROLES) - {"musicologist"}
    assert result["model_calls"] == 8 and cached["model_calls"] == 0
    assert generator.calls == judge.calls == 9


def test_classical_work_keeps_its_context_and_cache(make_app):
    generator, judge = scripted([GENERATED] * 5), scripted([VERIFIED] * 5)
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge)
    work_id = "moonlight"
    expected = ClassicalScope(work_id=work_id, **vars(WORKS[work_id])).model_dump()
    with TestClient(app, base_url="http://localhost") as client:
        result, _ = stream(client, {"work_id": work_id}, path="/api/research/classical/stream")
        repeated, _ = stream(client, {"work_id": work_id}, path="/api/research/classical/stream")
        with closing(sqlite3.connect(app.state.catalog.db_path)) as db:
            versions = dict(db.execute("SELECT role, context_version FROM verified_research"))

    assert result["model_calls"] == 10 and len(result["narratives"]) == 5
    assert generator.calls == judge.calls == 5 and repeated["model_calls"] == 0
    for model in (generator, judge):
        for call in model.complete.call_args_list:
            assert prompt_scope(call.kwargs["messages"]) == expected
    assert versions == {
        **dict.fromkeys(set(ACTIVE_ROLES) - {"musicologist"}, research_cache.CONTEXT_VERSION),
        "musicologist": f"{research_cache.CONTEXT_VERSION}:{research_cache.MUSIC_SOURCE_VERSION}",
    }


def test_disconnect_cancels_the_injected_direct_run_and_releases_the_slot(make_app):
    entered, release = Event(), Event()
    judge = scripted([VERIFIED] * 5)
    generator = scripted([GENERATED] * 5)

    def block(**kwargs):
        entered.set()
        assert release.wait(5)
        return GENERATED

    generator.complete.side_effect = block
    app = make_app(generator_factory=lambda control: generator, judge_factory=lambda: judge, max_researches=1)

    async def scenario():
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/api/research/stream", "query_string": b"", "root_path": "",
            "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")],
        }
        incoming, sent, jobs = asyncio.Queue(), [], []
        incoming.put_nowait({"type": "http.request", "body": json.dumps(SELECTION).encode()})

        async def send(message):
            sent.append(message)

        async with app.router.lifespan_context(app):
            service = app.state.research
            start = service.start

            def capture(*args, **kwargs):
                job = start(*args, **kwargs)
                jobs.append(job)
                return job

            service.start = capture
            task = asyncio.create_task(app(scope, incoming.get, send))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                incoming.put_nowait({"type": "http.disconnect"})
                await asyncio.wait_for(task, 3)
                job, = jobs
                assert job.control.cancelled.is_set()
                assert start(EraRequest(**ERA)).error.status == 429
            finally:
                release.set()
            assert await asyncio.wait_for(job.result, 3) is None
            assert service.cancelled_runs == 1
            assert all(b"event: research_finished" not in msg.get("body", b"") for msg in sent)
            judge.complete.assert_not_called()

            generator.complete.side_effect = None
            next_job = start(EraRequest(**ERA), recording_id="track-a")
            result = await asyncio.wait_for(next_job.result, 3)
            assert result.model_calls == 10 and len(result.narratives) == 5

    asyncio.run(scenario())


@pytest.mark.parametrize("kwargs", [
    {"model_factory": Mock()},
    {"workflow": "legacy"},
    {"workflow": "legacy", "model_factory": Mock(), "generator_factory": Mock()},
])
def test_invalid_workflow_configuration_is_rejected(make_app, kwargs):
    with pytest.raises(ValueError, match="workflow"):
        with TestClient(make_app(**kwargs), base_url="http://localhost"):
            pytest.fail("Invalid configuration unexpectedly started")


# BUG-004: prompt observability and archived diagnostics.

def prompt_diagnostics(result):
    return [
        context
        for context in result["context_inspector"]
        if context["generation_messages"] or context["judge_messages"]
    ]


def test_bug004_full_cache_restores_exact_prompt_diagnostics(make_app):
    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)

    app = make_app(
        generator_factory=lambda control: generator,
        judge_factory=lambda: judge,
    )

    with TestClient(app, base_url="http://localhost") as client:
        initial, events = stream(client)

        response = client.post(
            "/api/research/context",
            json=SELECTION,
        )
        assert response.status_code == 200

        preview = response.json()
        cached, _ = stream(client)

    fresh = prompt_diagnostics(initial)

    assert len(fresh) == 10

    assert {
        context["role"]: context["generation_messages"]
        for context in fresh
        if context["generation_messages"]
    } == {
        generator_role(call.kwargs["messages"]): call.kwargs["messages"]
        for call in generator.complete.call_args_list
    }

    assert all(
        context["source_run_id"] == initial["run_id"]
        and context["diagnostic_origin"] == "fresh"
        for context in fresh
    )

    expected = sorted(
        json.dumps(
            {**context, "diagnostic_origin": "cache"},
            sort_keys=True,
        )
        for context in fresh
    )

    for restored in (preview, cached):
        assert restored["model_calls"] == 0
        assert restored["tool_calls"] == 0

        actual = sorted(
            json.dumps(context, sort_keys=True)
            for context in prompt_diagnostics(restored)
        )

        assert actual == expected

    assert preview["context_cache"]["snapshot_only"] is True

    assert generator.complete.call_count == 5
    assert judge.complete.call_count == 5

    for name, event in events:
        if name != "research_finished":
            assert "generation_messages" not in event
            assert "judge_messages" not in event
            assert "context" not in event

    for context in fresh:
        for message in (
            context["generation_messages"] + context["judge_messages"]
        ):
            assert set(message) == {"role", "content"}


def test_bug004_history_lookup_is_owner_scoped(make_app):
    from hashlib import sha256

    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)

    app = make_app(
        generator_factory=lambda control: generator,
        judge_factory=lambda: judge,
    )

    browser_a = "A" * 43
    browser_b = "B" * 43

    owner_a = sha256(f"{browser_a}:".encode()).hexdigest()
    owner_b = sha256(f"{browser_b}:".encode()).hexdigest()

    with TestClient(app, base_url="http://localhost") as client:
        client.cookies.set("melodia_research", browser_a)

        initial, _ = stream(client)

        own = client.post("/api/research/context", json=SELECTION)

        assert own.status_code == 200
        assert len(prompt_diagnostics(own.json())) == 10

        client.cookies.clear()
        client.cookies.set("melodia_research", browser_b)

        foreign = client.post("/api/research/context", json=SELECTION)

        assert foreign.status_code == 200
        assert foreign.json()["narratives"] == []
        assert prompt_diagnostics(foreign.json()) == []

        # Simulate an archive row with the same run ID
        # belonging to another owner.
        with closing(sqlite3.connect(app.state.catalog.db_path)) as db, db:
            changed = db.execute(
                "UPDATE research_runs SET owner = ? "
                "WHERE owner = ? AND run_id = ?",
                (owner_b, owner_a, initial["run_id"]),
            ).rowcount

            assert changed == 1

        client.cookies.clear()
        client.cookies.set("melodia_research", browser_a)

        restored = client.post("/api/research/context", json=SELECTION)

        assert restored.status_code == 200
        assert len(restored.json()["narratives"]) == 5
        assert prompt_diagnostics(restored.json()) == []
        assert restored.json()["model_calls"] == 0

    assert generator.complete.call_count == 5
    assert judge.complete.call_count == 5


def test_bug004_old_history_restores_only_genuinely_saved_prompts(make_app):
    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)

    app = make_app(
        generator_factory=lambda control: generator,
        judge_factory=lambda: judge,
    )

    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)

        expected = {
            context["checked_claim_role"]: context["judge_messages"]
            for context in prompt_diagnostics(initial)
            if context["judge_messages"]
        }

        with closing(sqlite3.connect(app.state.catalog.db_path)) as db, db:
            row = db.execute(
                "SELECT payload FROM research_runs WHERE run_id = ?",
                (initial["run_id"],),
            ).fetchone()

            history = json.loads(row[0])

            history["context_inspector"] = [
                context
                for context in history["context_inspector"]
                if not context.get("generation_messages")
            ]

            for context in history["context_inspector"]:
                context.pop("source_run_id", None)
                context.pop("diagnostic_origin", None)
                context.pop("generation_messages", None)
                context.pop("generation_call", None)

                for message in context.get("judge_messages", []):
                    # Synthetic metadata must not escape the history.
                    message["authorization"] = "TEST_METADATA_SENTINEL"

            db.execute(
                "UPDATE research_runs SET payload = ? WHERE run_id = ?",
                (json.dumps(history), initial["run_id"]),
            )

        response = client.post(
            "/api/research/context",
            json=SELECTION,
        )

        assert response.status_code == 200

        restored = response.json()
        contexts = prompt_diagnostics(restored)

        assert len(contexts) == 5

        assert all(
            not context["generation_messages"]
            and context["diagnostic_origin"] == "cache"
            and context["source_run_id"] == initial["run_id"]
            for context in contexts
        )

        assert {
            context["checked_claim_role"]: context["judge_messages"]
            for context in contexts
        } == expected

        assert "TEST_METADATA_SENTINEL" not in response.text
        assert restored["model_calls"] == 0

    assert generator.complete.call_count == 5
    assert judge.complete.call_count == 5


@pytest.mark.parametrize(
    "damage",
    [
        "malformed-json",
        "invalid-context-collection",
        "invalid-context-items",
        "wrong-run-scope",
        "wrong-context-scope",
    ],
)
def test_bug004_damaged_history_does_not_break_cached_results(make_app, damage):
    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)

    app = make_app(
        generator_factory=lambda control: generator,
        judge_factory=lambda: judge,
    )

    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)

        with closing(sqlite3.connect(app.state.catalog.db_path)) as db, db:
            row = db.execute(
                "SELECT payload FROM research_runs WHERE run_id = ?",
                (initial["run_id"],),
            ).fetchone()

            history = json.loads(row[0])

            if damage == "malformed-json":
                modified = "{broken"
            else:
                if damage == "invalid-context-collection":
                    history["context_inspector"] = 42

                elif damage == "invalid-context-items":
                    history["context_inspector"] = [
                        None,
                        42,
                        {"role": "invalid"},
                    ]

                elif damage == "wrong-run-scope":
                    history["year"] = 2019

                elif damage == "wrong-context-scope":
                    for context in history["context_inspector"]:
                        context["year"] = 2019

                modified = json.dumps(history)

            db.execute(
                "UPDATE research_runs SET payload = ? WHERE run_id = ?",
                (modified, initial["run_id"]),
            )

        response = client.post(
            "/api/research/context",
            json=SELECTION,
        )

        assert response.status_code == 200

        restored = response.json()

        assert len(restored["narratives"]) == 5
        assert prompt_diagnostics(restored) == []
        assert restored["model_calls"] == 0

    assert generator.complete.call_count == 5
    assert judge.complete.call_count == 5


def test_bug004_clear_cache_never_restores_diagnostics_from_history_alone(make_app):
    generator = scripted([GENERATED] * 5)
    judge = scripted([VERIFIED] * 5)

    app = make_app(
        generator_factory=lambda control: generator,
        judge_factory=lambda: judge,
    )

    with TestClient(app, base_url="http://localhost") as client:
        initial, _ = stream(client)

        with closing(sqlite3.connect(app.state.catalog.db_path)) as db:
            owner, = db.execute(
                "SELECT owner FROM research_runs WHERE run_id = ?",
                (initial["run_id"],),
            ).fetchone()

        assert app.state.research.clear_cache(owner) == 5

        response = client.post(
            "/api/research/context",
            json=SELECTION,
        )

        assert response.status_code == 200
        assert response.json()["narratives"] == []
        assert prompt_diagnostics(response.json()) == []
        assert response.json()["model_calls"] == 0

        with closing(sqlite3.connect(app.state.catalog.db_path)) as db:
            assert db.execute(
                "SELECT 1 FROM research_runs "
                "WHERE owner = ? AND run_id = ?",
                (owner, initial["run_id"]),
            ).fetchone() == (1,)

    assert generator.complete.call_count == 5
    assert judge.complete.call_count == 5
