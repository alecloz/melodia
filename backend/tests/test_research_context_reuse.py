import asyncio
import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace
from threading import Event

import pytest
from fastapi.testclient import TestClient

from backend.app import research_cache
from backend.app.agents.contracts import EraRequest, Evidence
from backend.app.agents.graph import ACTIVE_ROLES
from backend.app.agents.llm import LLMReply, ModelMetrics, ToolCall
from backend.app.agents.tools import ROLE_TOOLS
from backend.app.auth import AuthSettings
from backend.app.auth_store import Profile
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource
from backend.app.main import create_app


ERA = {"country_key": "ENGLAND", "year": 1975}
EPOCH_ROLES = set(ACTIVE_ROLES) - {"musicologist"}
PRIVATE_DRAFT = "Публикация этого черновика не допущена."
USAGE = ModelMetrics(prompt_tokens=20, completion_tokens=5)


class FixtureModel:
    mode = "fake"

    def __init__(self, era, role, calls, blocked):
        self.era = era
        self.role = role
        self.calls = calls
        self.blocked = blocked

    def complete(self, messages, tools, **kwargs):
        self.calls.append(self.role)
        if self.role == "factchecker":
            payload = json.loads(messages[-1]["content"])
            verdicts = [{"id": item["id"], "verdict": "INSUFFICIENT" if item["role"] in self.blocked else "SUPPORTED"}
                        for item in payload["claims"]]
            return LLMReply(tool_call=ToolCall("submit_verdicts", {"verdicts": verdicts}), metrics=USAGE)
        if messages[-1]["role"] != "function":
            return LLMReply(tool_call=ToolCall(ROLE_TOOLS[self.role], self.era.model_dump()), metrics=USAGE)
        payload = json.loads(messages[-1]["content"])
        evidence, = payload["evidence"]
        claim = {
            "role": self.role, "claim_id": self.role,
            "text": PRIVATE_DRAFT if self.role in self.blocked else evidence["fragment"],
        }
        return LLMReply(content=json.dumps({
            "role": self.role, "status": "ok", "claims": [claim],
        }), metrics=USAGE)


def add_evidence(repo, key, role, scope, fragment):
    repo.add_source(CatalogSource(source_id=key, title=key, url=f"https://example.org/{key}"))
    repo.add_evidence(Evidence(**scope, evidence_id=key, source_id=key, role=role, fragment=fragment))


@pytest.fixture
def workflow(tmp_path, request):
    repo = CatalogRepository(tmp_path / "reuse.db")
    eras = getattr(request, "param", (("ENGLAND", 1975), ("ENGLAND", 1976), ("US", 1975)))
    for country, year in eras:
        scope = {"country_key": country, "year": year}
        prefix = f"{country}-{year}"
        for role in EPOCH_ROLES:
            scope_id = f"{prefix}-{role}"
            add_evidence(repo, scope_id, role, scope, f"Событие {scope_id}.")
        for suffix in ("one", "two", "three"):
            recording_id = f"{prefix}-{suffix}"
            title = f"Песня {suffix}"
            add_evidence(repo, recording_id, "musicologist", scope, f"{title} была выпущена в {year} году.")
            repo.add_recording(CatalogRecording(
                country_key=country, release_year=year, recording_id=recording_id,
                title=title, artist="Группа", evidence_ids=[recording_id],
            ))
    calls = []
    blocked = set()

    def factory(era, role):
        return FixtureModel(era, role, calls, blocked)

    def app():
        settings = AuthSettings(
            db_path=str(tmp_path / "auth.db"), client_id="fixture-client", client_secret="fixture-secret",
        )
        return create_app(repository=repo, workflow="legacy", model_factory=factory, auth_settings=settings)

    with TestClient(app(), base_url="http://localhost") as client:
        yield client, calls, blocked, app


def selection(suffix="one", *, era=ERA):
    return {**era, "recording_id": f"{era['country_key']}-{era['year']}-{suffix}"}


def stream(client, body):
    response = client.post("/api/research/stream", json=body)
    assert response.status_code == 200
    events = []
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert events[0][0] == "research_started" and events[-1][0] == "research_finished"
    return events[-1][1], events


def preview(client, body):
    response = client.post("/api/research/context", json=body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


def active(events):
    return [data["role"] for name, data in events if name == "agent_started"]


def test_reopen_without_ttl_or_external_calls(workflow, monkeypatch):
    client, calls, _, app = workflow
    initial, _ = stream(client, selection())
    path = client.app.state.catalog.db_path
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM verified_research WHERE expires_at=-1").fetchone()[0] == 5
        db.execute("UPDATE verified_research SET stored_at=1, expires_at=1")
        assert db.execute("SELECT count(*) FROM research_runs").fetchone()[0] == 1
    before = len(calls)
    with TestClient(app(), base_url="http://localhost", cookies=client.cookies) as reopened:
        service = reopened.app.state.research
        service.repository = CatalogRepository(path)
        monkeypatch.setattr(service, "_run", lambda *args: pytest.fail("unexpected search or generation"))
        result, events = stream(reopened, selection())
    assert not active(events) and result["model_calls"] == 0 and len(calls) == before
    assert result["context_cache"]["avoided_agents"] == 5
    assert all(agent["original_run_id"] == initial["run_id"] for agent in result["agents"])


@pytest.mark.parametrize("workflow", [(("ENGLAND", 1980),)], indirect=True)
def test_three_recordings_use_seven_roles_and_reselect_without_llm(workflow):
    client, calls, _, _ = workflow
    era = {"country_key": "ENGLAND", "year": 1980}
    first = selection(era=era)
    cold = preview(client, first)
    assert cold["context_cache"]["epoch"] == cold["context_cache"]["music"] == "miss"
    assert not calls
    results = [stream(client, first)]
    for suffix in ("two", "three"):
        target = selection(suffix, era=era)
        previous = preview(client, target)
        assert previous["context_cache"]["epoch"] == "hit"
        assert {claim["role"] for claim in previous["published_claims"]} == EPOCH_ROLES
        results.append(stream(client, target))
    assert [len(active(events)) for _, events in results] == [5, 1, 1]
    assert Counter(calls) == {**dict.fromkeys(EPOCH_ROLES, 2), "musicologist": 6, "factchecker": 7}
    for index, (result, events) in enumerate(results):
        count = 15 if index == 0 else 3
        assert result["status"] == "ok" and result["model_calls"] == count
        assert result["token_usage"] == {
            "prompt_tokens": 20 * count, "completion_tokens": 5 * count,
            "total_tokens": 25 * count, "measured_calls": count, "complete": True,
        }
        if index:
            assert active(events) == ["musicologist"]
            assert result["context_cache"]["avoided_agents"] == 4
            assert sum(name == "model_started" and data["role"] == "factchecker" for name, data in events) == 1
            assert ("cache_hit", "epoch") in [(name, data.get("cache_scope")) for name, data in events]
            assert {claim["role"] for claim in result["published_claims"] if claim["origin"] == "cache"} == EPOCH_ROLES
    before = len(calls)
    back = preview(client, first)
    assert back["context_cache"]["music"] == "hit"
    assert {claim["recording_id"] for claim in back["published_claims"]} == {None, first["recording_id"]}
    cached_only, events = stream(client, first)
    assert len(calls) == before and not active(events)
    assert cached_only["model_calls"] == 0 and cached_only["context_cache"]["avoided_agents"] == 5
    assert all(claim["origin"] == "cache" for claim in cached_only["published_claims"])
    assert all(check["verdict"] == "supported" for check in cached_only["factchecks"])
    assert all(not context["recording_id"] for context in cached_only["context_inspector"] if context["role"] in EPOCH_ROLES)
    assert all(context["materials"] for context in cached_only["context_inspector"])


@pytest.mark.parametrize("era", [{"country_key": "ENGLAND", "year": 1976}, {"country_key": "US", "year": 1975}])
def test_scope_and_browser_isolation(workflow, era):
    client, calls, _, app = workflow
    first, _ = stream(client, selection())
    target = selection(era=era)
    view = preview(client, target)
    assert view["context_cache"]["epoch"] == "miss" and not view["published_claims"]
    result, events = stream(client, target)
    assert set(active(events)) == set(ACTIVE_ROLES)
    assert {claim["text"] for claim in first["published_claims"] if claim["role"] in EPOCH_ROLES}.isdisjoint(
        claim["text"] for claim in result["published_claims"] if claim["role"] in EPOCH_ROLES
    )
    before = len(calls)
    with TestClient(app(), base_url="http://localhost") as other:
        assert not preview(other, selection())["published_claims"]
        other.cookies.clear()
        other.cookies.set("melodia_research", client.cookies["melodia_research"])
        assert preview(other, selection())["context_cache"]["music"] == "hit"
    assert len(calls) == before


def test_partial_epoch_retries_only_missing_category_and_preserves_gate(workflow):
    client, _, blocked, _ = workflow
    blocked.add("economist")
    first, _ = stream(client, selection())
    assert first["status"] == "partial" and first["blocked_claims"] == 1
    cached = preview(client, selection())
    assert cached["context_cache"]["epoch"] == cached["status"] == "partial"
    assert not any(claim["role"] == "economist" for claim in cached["published_claims"])
    assert PRIVATE_DRAFT not in json.dumps(cached, ensure_ascii=False)
    with closing(sqlite3.connect(client.app.state.catalog.db_path)) as db:
        assert all(PRIVATE_DRAFT not in payload for payload, in db.execute("SELECT payload FROM verified_research"))
    assert all(check["published_claim_id"] and check["verdict"] == "supported" for check in cached["factchecks"])
    blocked.clear()
    _, music_events = stream(client, {**selection("two"), "part": "music"})
    assert active(music_events) == ["musicologist"]
    retry, epoch_events = stream(client, {**selection("two"), "part": "epoch"})
    assert active(epoch_events) == ["economist"] and retry["status"] == "ok"
    assert preview(client, selection("two"))["context_cache"]["epoch"] == "hit"


@pytest.mark.parametrize("version", ["CONTEXT_VERSION", "VERIFICATION_VERSION"])
def test_incompatible_versions_invalidate_both_contexts(workflow, monkeypatch, version):
    client, _, _, _ = workflow
    stream(client, selection())
    monkeypatch.setattr(research_cache, version, "next-version")
    cached = preview(client, selection())
    assert cached["context_cache"]["epoch"] == cached["context_cache"]["music"] == "miss"
    assert not cached["published_claims"]
    _, events = stream(client, selection())
    assert set(active(events)) == set(ACTIVE_ROLES)


def test_forced_updates_execute_only_requested_context(workflow):
    client, _, _, _ = workflow
    stream(client, selection())
    result, events = stream(client, {**selection(), "part": "music", "force_refresh": True})
    assert active(events) == ["musicologist"] and result["context_cache"]["music"] == "miss"
    result, events = stream(client, {**selection(), "part": "epoch", "force_refresh": True})
    assert set(active(events)) == EPOCH_ROLES and result["context_cache"]["music"] == "hit"


def test_new_source_rules_invalidate_music_without_missing_the_epoch(workflow, monkeypatch):
    client, calls, _, _ = workflow
    stream(client, selection())
    before = len(calls)
    monkeypatch.setattr(research_cache, "MUSIC_SOURCE_VERSION", "next-song-sources")
    cached = preview(client, selection())
    assert cached["context_cache"]["epoch"] == "hit"
    assert cached["context_cache"]["music"] == "miss"
    assert {claim["role"] for claim in cached["published_claims"]} == EPOCH_ROLES
    assert len(calls) == before
    _, events = stream(client, selection())
    assert active(events) == ["musicologist"]


def test_same_browser_does_not_share_results_between_accounts(workflow):
    client, calls, _, _ = workflow
    store = client.app.state.auth_store

    def session(subject):
        state = "login-" + subject
        attempt = store.begin_login(state, "nonce", "verifier")
        assert store.claim_login(attempt, state)
        return store.finish_login(attempt, "", subject, Profile("Пользователь", None))

    account_a, account_b = session("first-account"), session("second-account")
    client.cookies.set("melodia_session", account_a)
    stream(client, selection())
    assert preview(client, selection())["context_cache"]["music"] == "hit"
    before = len(calls)
    client.cookies.set("melodia_session", account_b)
    assert not preview(client, selection())["published_claims"]
    store.logout(account_a, [])
    client.cookies.set("melodia_session", account_a)
    assert not preview(client, selection())["published_claims"]
    assert len(calls) == before


def test_expired_epoch_categories_can_be_updated_separately(workflow):
    client, _, _, _ = workflow
    stream(client, selection())
    with closing(sqlite3.connect(client.app.state.catalog.db_path)) as db, db:
        db.execute("UPDATE verified_research SET expires_at = 0 WHERE role = 'historian'")
    cached = preview(client, selection())
    assert cached["context_cache"]["epoch"] == "partial" and cached["context_cache"]["music"] == "hit"
    assert "historian" not in cached["context_cache"]["ready_roles"]
    result, events = stream(client, {**selection(), "part": "epoch"})
    assert active(events) == ["historian"] and result["status"] == "ok"


def test_epoch_cannot_publish_or_cache_music_classified_by_a_subject_agent(workflow, monkeypatch):
    original = FixtureModel.complete

    def mistagged(self, *args, **kwargs):
        reply = original(self, *args, **kwargs)
        if self.role != "historian" or reply.tool_call is not None:
            return reply
        result = json.loads(reply.content)
        result["claims"][0].update(music_entity="composition", music_category="release")
        return replace(reply, content=json.dumps(result))

    monkeypatch.setattr(FixtureModel, "complete", mistagged)
    client, _, _, _ = workflow
    result, _ = stream(client, selection())
    assert any(check["role"] == "historian" and check["verdict"] == "supported" for check in result["factchecks"])
    assert not any(claim["role"] == "historian" for claim in result["published_claims"])
    next_track = preview(client, selection("two"))
    assert "historian" not in next_track["context_cache"]["ready_roles"]
    assert not any(claim["role"] == "historian" for claim in next_track["published_claims"])


def test_parallel_check_can_finish_early_but_publication_waits_for_music(workflow, monkeypatch):
    original = FixtureModel.complete
    music = Event()
    historian = Event()
    release = Event()

    def held(self, messages, tools, **kwargs):
        if self.role == "musicologist":
            music.set()
            assert release.wait(5)
        if self.role == "factchecker" and json.loads(messages[-1]["content"])["claims"][0]["role"] == "historian":
            historian.set()
        return original(self, messages, tools, **kwargs)

    monkeypatch.setattr(FixtureModel, "complete", held)
    client, _, _, _ = workflow
    async def verify():
        publications = []
        job = client.app.state.research.start(
            EraRequest(**ERA), lambda name, event: publications.append(event.role) if name == "category_processed" else None,
            recording_id=selection()["recording_id"],
        )
        try:
            assert await asyncio.to_thread(music.wait, 5)
            assert await asyncio.to_thread(historian.wait, 5)
            assert publications == [] and not job.result.done()
        finally:
            release.set()
        result = await asyncio.wait_for(job.result, 5)
        assert publications == list(ACTIVE_ROLES)
        assert [claim["role"] for claim in result.model_dump()["published_claims"]] == publications
    asyncio.run(verify())
