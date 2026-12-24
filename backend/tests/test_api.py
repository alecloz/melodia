import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app.agents.contracts import EraRequest
from backend.app.agents.graph import ACTIVE_ROLES
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.tools import ROLE_TOOLS
from backend.app.catalog.curation import seed_builtin
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog
from backend.app.main import create_app
from backend.app.music.cache import MusicCache
from backend.app.music.models import PlaybackSource, Provider
from backend.app.music.providers.bandcamp import BandcampProvider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.service import MusicService


ENGLAND = {"country_key": "ENGLAND", "year": 1984}
USA = {"country_key": "US", "year": 1982}
PRIVATE = "PRIVATE_AUTH_HEADER_OR_DRAFT"
REJECTED_DRAFT = "The annual inflation rate was 999 percent."


class UnavailableModel(FakeLLM):
    def complete(self, *args, **kwargs):
        raise ConnectionError(PRIVATE)


class GatedModel(FakeLLM):
    def __init__(self, replies, entered, release):
        super().__init__(replies)
        self.entered = entered
        self.release = release

    def complete(self, *args, **kwargs):
        if self.calls == 0:
            self.entered.set()
            assert self.release.wait(8), "Test did not release the fake model"
        return super().complete(*args, **kwargs)


class FixtureJudge(FakeLLM):
    def __init__(self, replies):
        super().__init__([])
        self.by_role = dict(replies)
        self.reject_extra_draft = False

    def complete(self, messages, **kwargs):
        self.calls += 1
        assert kwargs["tools"][0]["name"] == "submit_verdicts"
        claims = json.loads(messages[-1]["content"])["claims"]
        return LLMReply(tool_call=ToolCall("submit_verdicts", {
            "verdicts": [
                {
                    "id": claim["id"],
                    "verdict": (
                        "INSUFFICIENT"
                        if self.reject_extra_draft and claim["text"] == REJECTED_DRAFT
                        else self.by_role[claim["role"]]
                    ),
                }
                for claim in claims
            ],
        }))


class Models:
    def __init__(self, repo):
        self.repo = repo
        self.started = []
        self.instances = []
        self.lock = Lock()
        self.failed_roles = set()
        self.blocked_roles = set()
        self.gates = {}

    def __call__(self, era, role):
        replies = []
        if role == "factchecker":
            with self.lock:
                self.started.append(era)
            for subject in ACTIVE_ROLES:
                items = self.repo.find_evidence(era, subject)
                if subject in self.failed_roles or not items:
                    continue
                blocked = subject in self.blocked_roles
                replies.append((
                    subject,
                    "INSUFFICIENT" if blocked else "SUPPORTED",
                ))
        elif role not in self.failed_roles:
            items = self.repo.find_evidence(era, role)
            recordings = self.repo.find_recordings(era) if role == "musicologist" else []
            result = {
                "role": role, "status": "ok" if items else "empty",
                "claims": [{
                    "role": role, "claim_id": f"{PRIVATE}-{role}-{index}",
                    "text": item.fragment,
                    "evidence_ids": [item.evidence_id],
                } for index, item in enumerate(
                    items[:3] if role == "musicologist" else items[:1]
                )],
                "recording_ids": [recording.recording_id for recording in recordings],
                "reason_code": None if items else "NO_FINDINGS",
            }
            replies = [
                LLMReply(content=PRIVATE, tool_call=ToolCall(ROLE_TOOLS[role], era.model_dump()), state_id=PRIVATE),
                LLMReply(content=json.dumps(result)),
            ]
        if role in self.failed_roles:
            model = UnavailableModel([])
        elif role == "factchecker":
            model = FixtureJudge(replies)
        elif (era.country_key, role) in self.gates:
            model = GatedModel(replies, *self.gates[era.country_key, role])
        else:
            model = FakeLLM(replies)
        with self.lock:
            self.instances.append((era.country_key, role, model))
        return model


@pytest.fixture
def components(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_catalog(repo)

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    monkeypatch.setenv("MELODIA_ENV", "development")
    monkeypatch.setenv("FACTCHECK_MODE", "strict")

    for provider in ("YANDEX", "ZVUK", "LOCAL"):
        monkeypatch.setenv(f"PLAYBACK_{provider}_ENABLED", "false")

    for provider in ("BANDCAMP", "RUTUBE", "YOUTUBE"):
        monkeypatch.setenv(f"PLAYBACK_{provider}_ENABLED", "true")

    seed_catalog(
        repo,
        entries=[
            (
                "test-england-1984",
                "ENGLAND",
                1984,
                "Synthetic artist",
                "Synthetic song",
                [
                    (
                        "musicologist",
                        "Synthetic recording source",
                        "https://example.org/music/1",
                        "Synthetic song was released in 1984.",
                    ),
                    (
                        "musicologist",
                        "Synthetic composition source",
                        "https://example.org/music/2",
                        "Synthetic artist composed Synthetic song.",
                    ),
                    (
                        "musicologist",
                        "Synthetic performance source",
                        "https://example.org/music/3",
                        "Synthetic artist performed Synthetic song.",
                    ),
                    (
                        "historian",
                        "Synthetic history source",
                        "https://example.org/history/1",
                        "A synthetic historical exhibition opened in 1984.",
                    ),
                    (
                        "cultural_expert",
                        "Synthetic culture source",
                        "https://example.org/culture/1",
                        "A synthetic cultural festival took place in 1984.",
                    ),
                    (
                        "economist",
                        "Synthetic economy source",
                        "https://example.org/economy/1",
                        "A synthetic economic index increased by 2 percent.",
                    ),
                    (
                        "political_scientist",
                        "Synthetic politics source",
                        "https://example.org/politics/1",
                        "A synthetic administrative reform was announced in 1984.",
                    ),
                ],
            ),
        ],
        approved={},
    )

    bandcamp = BandcampProvider()
    bandcamp.search = Mock(wraps=bandcamp.search)
    rutube = RutubeProvider()
    youtube = YouTubeProvider(api_key="test-key")
    for adapter in (rutube, youtube):
        provider = adapter.provider
        adapter.search = Mock(side_effect=lambda track, provider=provider: [
            PlaybackSource(
                provider=provider, external_id="example", title=f"{track.artist} - {track.title}",
                embed_url=f"https://{provider}.example/embed/example",
                source_url=f"https://{provider}.example/watch/example",
                duration_seconds=300, thumbnail_url=f"https://{provider}.example/image.jpg",
            )
        ])
    music = MusicService(
        Mock(), [bandcamp, rutube, youtube], MusicCache(str(tmp_path / "music_cache.db")),
    )
    return repo, music, Models(repo)


@pytest.fixture
def client(components):
    repo, music, models = components
    app = create_app(repository=repo, music_service=music, workflow="legacy", model_factory=models)
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def sse_events(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        assert event.startswith("event: ") and data.startswith("data: ")
        events.append((event[7:], json.loads(data[6:])))
    return events


def terminal_events(events):
    return [event for event in events if event[0] in {"research_finished", "error"}]


def test_health_and_swagger_do_not_call_model(client, components):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert "Swagger UI" in client.get("/docs").text
    schema = client.get("/openapi.json").json()
    assert set(schema["paths"]) == {
        "/api/health", "/api/catalog", "/api/catalog/eras", "/api/research",
        "/api/research/stream", "/api/research/context", "/api/research/classical/stream", "/api/playback",
        "/api/auth/google/login", "/api/auth/google/callback", "/api/auth/me", "/api/auth/logout",
        "/api/music/local/{filename}",
        "/api/favorites", "/api/favorites/{recording_id}",
        "/api/research/cache",
    }
    stream = schema["paths"]["/api/research/stream"]["post"]["responses"]
    assert set(stream["200"]["content"]) == {"text/event-stream"}
    assert "ErrorResponse" in str(stream["422"])
    assert components[2].started == []


def test_research_runs_fixed_workflow_and_publishes_only_verified_claims(client, components):
    models = components[2]
    models.blocked_roles.add("economist")
    response = client.post("/api/research", json=ENGLAND)
    assert response.status_code == 200
    result = response.json()
    assert (result["country_key"], result["year"], result["mode"]) == ("ENGLAND", 1984, "fake")
    assert result["status"] == "partial"
    assert result["verification_status"] == "ok"
    assert {agent["role"] for agent in result["agents"]} == set(ACTIVE_ROLES)
    assert all(agent["status"] == "ok" for agent in result["agents"] if agent["role"] != "economist")
    assert result["model_calls"] == 15
    assert result["tool_calls"] == 5
    assert result["blocked_claims"] == 1
    assert result["verified_claims"] == 6
    economy, = [agent for agent in result["agents"] if agent["role"] == "economist"]
    assert (economy["formed_claims"], economy["published_claims"], economy["blocked_claims"]) == (1, 0, 1)
    assert economy["publication_diagnostic"] == "ALL_CLAIMS_BLOCKED"
    assert economy["found_documents"] is None
    rejected, = [check for check in result["factchecks"] if check["published_claim_id"] is None]
    assert rejected["role"] == "economist"
    verification, = [context for context in result["context_inspector"]
                     if context["checked_claim_id"] == rejected["context_ref"]]
    assert set(rejected["cited_evidence_ids"]).issubset(verification["selected_evidence_ids"])
    assert "text" not in rejected and "reason" not in rejected
    assert result["token_usage"] is None
    assert [item["recording_id"] for item in result["recordings"]] == ["test-england-1984"]
    assert {claim["role"] for claim in result["published_claims"]} == set(ACTIVE_ROLES) - {"economist"}
    for claim in result["published_claims"]:
        citation, = claim["sources"]
        assert citation["evidence_id"].startswith("test-england-1984-E")
        assert citation["source"]["url"].startswith("https://")
    assert [event["call_count"] for event in result["agent_trace"]
            if event["role"] == "factchecker" and event["event"] == "model_finished"] == [1, 2, 3, 4, 5]
    assert all(event["run_id"] == result["run_id"] for event in result["agent_trace"])
    music_context, = [item for item in result["context_inspector"] if item["role"] == "musicologist"]
    assert music_context["selected_recording_ids"] == ["test-england-1984"]
    assert music_context["selected_evidence_ids"] and music_context["size_bytes"] > 0
    assert music_context["excluded"] == []
    for context in result["context_inspector"]:
        assert [item["evidence_id"] for item in context["materials"]] == context["selected_evidence_ids"]
        for material in context["materials"]:
            assert material["evidence_id"].startswith("test-england-1984-E")
            assert material["fragment"]
            assert material["source"]["url"].startswith("https://")
    assert PRIVATE not in response.text
    for secret in ("payload_json", "functions_state_id", "SYSTEM_PROMPT", "submit_verdict"):
        assert secret not in response.text


def test_blocked_draft_does_not_make_fully_covered_research_partial(client, components):
    models = components[2]
    evidence = components[0].find_evidence(EraRequest(**ENGLAND), "economist")[0]

    def factory(scope, role):
        model = models(scope, role)
        if role == "economist":
            result = json.loads(model.replies.pop().content)
            result["claims"].append({
                "claim_id": "extra-draft", "role": role, "text": REJECTED_DRAFT,
                "evidence_ids": [evidence.evidence_id],
            })
            model.replies.append(LLMReply(content=json.dumps(result)))
        elif role == "factchecker":
            model.reject_extra_draft = True
        return model

    client.app.state.research.model_factory = factory
    response = client.post("/api/research", json=ENGLAND)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == result["verification_status"] == "ok"
    assert result["blocked_claims"] == 1
    assert {claim["role"] for claim in result["published_claims"]} == set(ACTIVE_ROLES)
    assert REJECTED_DRAFT not in response.text
    assert PRIVATE not in response.text


@pytest.mark.parametrize("missing_role", ACTIVE_ROLES)
def test_full_success_requires_a_published_claim_from_each_role(client, components, missing_role):
    models = components[2]

    def factory(scope, role):
        model = models(scope, role)
        if role == missing_role:
            answer = json.loads(model.replies.pop().content)
            answer["claims"] = []
            if not answer["recording_ids"]:
                answer.update(status="empty", reason_code="NO_FINDINGS")
            model.replies.append(LLMReply(content=json.dumps(answer)))
        elif role == "factchecker":
            del model.by_role[missing_role]
        return model

    client.app.state.research.model_factory = factory
    response = client.post("/api/research", json=ENGLAND)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "partial"
    assert result["verification_status"] == "ok"
    assert {claim["role"] for claim in result["published_claims"]} == set(ACTIVE_ROLES) - {missing_role}
    if missing_role == "musicologist":
        assert result["recordings"]
        assert next(agent for agent in result["agents"] if agent["role"] == missing_role)["status"] == "empty"


@pytest.mark.parametrize("route", ["/api/research", "/api/research/stream"])
@pytest.mark.parametrize("body", [
    {"country_key": "UK", "year": 1984},
    {**ENGLAND, "year": 1959},
    {**ENGLAND, "year": 2021},
    {**ENGLAND, "year": "1984"},
    {**ENGLAND, "year": True},
    {**ENGLAND, PRIVATE: "custom model"},
])
def test_invalid_body_rejected_before_start(client, components, route, body):
    response = client.post(route, json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert response.headers["content-type"].startswith("application/json")
    assert PRIVATE not in response.text
    assert components[2].started == []


@pytest.mark.parametrize("year", [1980, 2020])
def test_boundary_years_and_empty_era(client, year):
    response = client.post("/api/research", json={**ENGLAND, "year": year})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == result["verification_status"] == "empty"
    assert result["timing"]["ttfvr_ms"] is None
    assert all(agent["status"] == "empty" for agent in result["agents"])
    assert result["recordings"] == result["published_claims"] == []


def test_partial_agent_failure(client, components):
    components[2].failed_roles.add("historian")
    result = client.post("/api/research", json=ENGLAND).json()
    assert result["status"] == "partial" and result["verification_status"] == "ok"
    history, = [agent for agent in result["agents"] if agent["role"] == "historian"]
    assert history["status"] == "error" and history["diagnostic_code"] == "MODEL_ERROR"
    assert {claim["role"] for claim in result["published_claims"]} == set(ACTIVE_ROLES) - {"historian"}


def test_unavailable_model_returns_sanitized_503(client, components):
    components[2].failed_roles.update(ACTIVE_ROLES)
    response = client.post("/api/research", json=ENGLAND)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_UNAVAILABLE"
    assert PRIVATE not in response.text


def test_catalog_filters_by_country_and_year(client):
    for era, expected in [(ENGLAND, ["test-england-1984"]), (USA, ["jackson-1982"]),
                          ({**USA, "year": 1984}, []), ({**ENGLAND, "year": 1982}, [])]:
        response = client.get("/api/catalog", params=era)
        assert response.status_code == 200
        assert [item["recording_id"] for item in response.json()["recordings"]] == expected
    assert client.get("/api/catalog", params={**ENGLAND, "year": "1984.0"}).status_code == 422
    assert client.get("/api/catalog", params={**ENGLAND, PRIVATE: "1"}).status_code == 422


def test_packaged_catalog_multi_recording_selection_isolates_research(client, components, monkeypatch):
    monkeypatch.setenv("PLAYBACK_YOUTUBE_ENABLED", "true")
    seed_builtin(components[0])
    era = {"country_key": "RU", "year": 1982}
    listed = client.get("/api/catalog", params=era).json()["recordings"]
    assert len(listed) >= 2
    results = []
    for recording in listed[:2]:
        params = {**era, "recording_id": recording["recording_id"]}
        events = sse_events(client.post("/api/research/stream", json=params))
        assert events[0][1]["recording_id"] == params["recording_id"]
        result = events[-1][1]
        assert result["recording_id"] == params["recording_id"]
        context = next(row for row in result["context_inspector"] if row["role"] == "musicologist")
        assert context["selected_recording_ids"] == [params["recording_id"]]
        assert context["selected_evidence_ids"]
        assert set(context["selected_evidence_ids"]).issubset(recording["evidence_ids"])
        results.append(result)
    assert results[0]["run_id"] != results[1]["run_id"]
    assert all(claim["recording_id"] != listed[0]["recording_id"] for claim in results[1]["published_claims"])
    playback = client.post("/api/playback", json={**era, "recording_id": "kino-1982-vosmiklassnitsa"})
    assert playback.status_code == 200 and playback.json()["sources"][0]["provider"] == "youtube"
    assert playback.json()["search_available"] is True
    assert playback.json()["sources"][0]["verification"] == "playback_verified"
    wrong_era = {**era, "year": 1981, "recording_id": listed[0]["recording_id"]}
    assert client.post("/api/playback", json=wrong_era).status_code == 404
    assert client.post("/api/research/stream", json=wrong_era).status_code == 404


def test_catalog_eras_lists_only_distinct_eras_with_recordings(client, components):
    repo = components[0]
    original, = repo.find_recordings(EraRequest(**ENGLAND))
    repo.add_recording(original.model_copy(update={"recording_id": "another-test-england-recording"}))
    response = client.get("/api/catalog/eras")
    assert response.status_code == 200
    assert response.json() == [
        ENGLAND, {"country_key": "RU", "year": 1982}, {"country_key": "RU", "year": 1988},
        {"country_key": "RU", "year": 1997}, USA,
    ]
    assert components[2].started == []


def test_playback_priority_exclusions_and_unknown_era(client, components):
    bandcamp, rutube, youtube = components[1].playback_providers
    body = {"country_key": "RU", "year": 1988, "recording_id": "kino-1988"}
    response = client.post("/api/playback", json=body)
    assert response.status_code == 200
    result = response.json()
    source, = result["sources"]
    assert result["status"] == "candidates_found"
    assert result["search_available"] is True
    assert source["verification"] == "source_found"
    assert source["provider"] == "bandcamp" and source["media_type"] == "audio"
    assert source["embed_url"].startswith("https://bandcamp.com/")
    assert source["duration_seconds"] == 288
    rutube.search.assert_not_called()
    youtube.search.assert_not_called()

    # Start with a cold cache for an excluded provider on a different era.
    england = {**ENGLAND, "recording_id": "test-england-1984", "excluded_providers": ["bandcamp"]}
    result = client.post("/api/playback", json=england).json()
    source, = result["sources"]
    assert source["provider"] == "rutube" and source["media_type"] == "video"
    assert source["thumbnail_url"] and source["source_url"]
    bandcamp.search.assert_called_once()
    youtube.search.assert_not_called()

    result = client.post("/api/playback", json={
        **england, "excluded_providers": ["bandcamp", "rutube"],
    }).json()
    assert result["sources"][0]["provider"] == "youtube"
    assert rutube.search.call_count == 1 and youtube.search.call_count == 1
    response = client.post("/api/playback", json={**england, "year": 1985})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RECORDING_NOT_FOUND"
    result = client.post("/api/playback", json={
        **england, "excluded_providers": ["bandcamp", "rutube", "youtube"],
    }).json()
    assert result["status"] == "unavailable" and result["sources"] == []


def test_unreviewed_playback_is_searched_for_a_packaged_recording(client, components):
    seed_builtin(components[0])
    body = {"country_key": "US", "year": 1993, "recording_id": "wd-q4769551"}
    result = client.post("/api/playback", json=body).json()
    assert result["sources"][0]["provider"] == "rutube"
    assert result["sources"][0]["verification"] == "source_found"
    fallback = client.post("/api/playback", json={**body, "excluded_providers": ["rutube"]}).json()
    assert fallback["sources"][0]["provider"] == "youtube"


def test_sse_sequence_and_single_shared_result(client, components):
    events = sse_events(client.post("/api/research/stream", json=ENGLAND))
    names = [name for name, _ in events]
    assert names[0] == "research_started"
    assert names[-2:] == ["verification_finished", "research_finished"]
    assert len(terminal_events(events)) == 1
    assert names.index("verification_started") < max(i for i, name in enumerate(names) if name == "agent_finished")
    starts = [data["role"] for name, data in events if name == "agent_started"]
    assert starts[0] == "musicologist" and set(starts) == set(ACTIVE_ROLES)
    running = set()
    for name, data in events:
        if name == "agent_started":
            running.add(data["role"])
            assert len(running) <= 2
        if name == "agent_finished":
            running.remove(data["role"])
    categories = [data for name, data in events if name == "category_processed"]
    assert [data["role"] for data in categories] == list(ACTIVE_ROLES)
    for role in ACTIVE_ROLES:
        assert [name for name, data in events if data.get("role") == role] == [
            "agent_started", "model_started", "model_finished", "tool_started", "tool_finished",
            "model_started", "model_finished", "agent_preparing", "agent_finished", "category_processed",
        ]
    result = events[-1][1]
    assert result["published_claims"] == [claim for item in categories for claim in item["claims"]]
    assert result["timing"]["ttfvr_ms"] == categories[0]["run_elapsed_ms"] < result["timing"]["total_ms"]
    assert result["status"] == result["verification_status"] == "ok"
    assert [data for _, data in events[1:-1]] == result["agent_trace"]
    assert all(data["run_id"] == result["run_id"] for _, data in events)
    assert len(components[2].started) == 1
    assert PRIVATE not in json.dumps(events)


def test_partial_sse_keeps_completed_agents(client, components):
    components[2].failed_roles.add("economist")
    events = sse_events(client.post("/api/research/stream", json=ENGLAND))
    terminal, = terminal_events(events)
    assert terminal[0] == "research_finished" and terminal[1]["status"] == "partial"
    assert any(event == "model_finished" and data["status"] == "error"
               and data["role"] == "economist" for event, data in events)


def test_sse_model_error_has_one_terminal_event(client, components):
    components[2].failed_roles.update(ACTIVE_ROLES)
    events = sse_events(client.post("/api/research/stream", json=ENGLAND))
    assert terminal_events(events) == [events[-1]]
    event, data = events[-1]
    assert event == "error" and data["error"]["status"] == 503
    assert PRIVATE not in json.dumps(events)


def test_internal_errors_are_sanitized(client, components, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(components[0], "find_recordings", fail)
        response = client.get("/api/catalog", params=ENGLAND)
        assert response.status_code == 500 and PRIVATE not in response.text

    # A worker failure happens after the stream opens.
    monkeypatch.setattr(client.app.state.research, "model_factory", fail)
    events = sse_events(client.post("/api/research/stream", json=ENGLAND))
    assert terminal_events(events) == [events[-1]]
    assert events[-1][0] == "error" and events[-1][1]["error"]["status"] == 500
    assert PRIVATE not in json.dumps(events)


def test_parallel_runs_are_isolated_and_both_endpoints_share_limit(client, components):
    models = components[2]
    release = Event()
    england_started, us_started = Event(), Event()
    models.gates = {
        ("ENGLAND", "historian"): (england_started, release),
        ("US", "historian"): (us_started, release),
    }
    with ThreadPoolExecutor(2) as pool:
        england_request = pool.submit(client.post, "/api/research/stream", json=ENGLAND)
        us_request = pool.submit(client.post, "/api/research", json=USA)
        try:
            assert england_started.wait(5) and us_started.wait(5)
            assert client.get("/api/health").status_code == 200
            for path in ("/api/research", "/api/research/stream"):
                refused = client.post(path, json=ENGLAND)
                assert refused.status_code == 429
                assert refused.json()["error"]["code"] == "RESEARCH_LIMIT"
        finally:
            release.set()
        england = sse_events(england_request.result())[-1][1]
        us = us_request.result().json()
    assert england["run_id"] != us["run_id"]
    assert len(models.started) == 2
    for result, recording in [(england, "test-england-1984"), (us, "jackson-1982")]:
        assert [item["recording_id"] for item in result["recordings"]] == [recording]
        assert all(event["run_id"] == result["run_id"] for event in result["agent_trace"])
        assert all(context["country_key"] == result["country_key"] for context in result["context_inspector"])
        assert all(item["evidence_id"].startswith(recording)
                   for claim in result["published_claims"] for item in claim["sources"])


def test_sse_disconnect_keeps_slot_until_inflight_calls_return(components):
    repo, music, models = components
    release = Event()
    entered = [Event() for _ in ACTIVE_ROLES]
    client_id = uuid4()
    models.gates = {("ENGLAND", role): (event, release) for role, event in zip(ACTIVE_ROLES, entered)}
    app = create_app(repository=repo, music_service=music, workflow="legacy", model_factory=models, max_researches=1)

    async def scenario():
        body = json.dumps(ENGLAND).encode()
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/api/research/stream", "query_string": b"", "root_path": "",
            "headers": [(b"host", b"localhost"), (b"content-type", b"application/json"),
                        (b"x-melodia-research-client", str(client_id).encode())],
        }
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": body})
        sent = []

        async def send(message):
            sent.append(message)

        async with app.router.lifespan_context(app):
            task = asyncio.create_task(app(scope, incoming.get, send))
            try:
                assert await asyncio.to_thread(entered[0].wait, 5)
                assert await asyncio.to_thread(entered[1].wait, 5)
                assert not any(event.is_set() for event in entered[2:])
                assert any(b"event: model_started" in message.get("body", b"") for message in sent)
                incoming.put_nowait({"type": "http.disconnect"})
                await asyncio.wait_for(task, 2)
                assert app.state.research.start(ENGLAND).error.status == 429
            finally:
                release.set()
            # Shutdown waits for the executor so the call counts below include any accidental follow-up.

        assert all(b"event: research_finished" not in msg.get("body", b"") for msg in sent)

    asyncio.run(scenario())
    assert len(models.instances) == 3
    assert app.state.research.cancelled_runs == 1
    assert all(model.calls == (0 if role == "factchecker" else 1)
               for _, role, model in models.instances)

    async def restart():
        job = app.state.research.start(EraRequest(**USA), client_id=client_id)
        outcome = await asyncio.wait_for(asyncio.shield(job.result), 5)
        assert outcome.country_key == "US"

    asyncio.run(restart())
    assert len(models.started) == 2


def test_publishes_first_verified_category_while_last_subject_is_blocked(client, components):
    models = components[2]
    entered, release, published = Event(), Event(), Event()
    models.gates[("ENGLAND", "political_scientist")] = (entered, release)

    async def scenario():
        def capture(name, data):
            if name == "category_processed" and data.role == "musicologist" and data.claims:
                published.set()

        service = client.app.state.research
        job = service.start(EraRequest(**ENGLAND), capture)
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            assert await asyncio.to_thread(published.wait, 5)
            assert not job.result.done()
        finally:
            release.set()
        outcome = await asyncio.wait_for(job.result, 5)
        assert outcome.timing.ttfvr_ms <= outcome.timing.total_ms
        assert [event.role for event in outcome.agent_trace if event.event == "category_processed"] == list(ACTIVE_ROLES)

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["exception", "timeout"])
def test_research_slot_and_tab_key_are_released_after_worker_failure(client, components, monkeypatch, failure):
    models = components[2]
    headers = {"X-Melodia-Research-Client": str(uuid4())}

    class TimedOutModel(FakeLLM):
        def complete(self, *args, **kwargs):
            raise TimeoutError("fixture")

    def fail(era, role):
        if failure == "exception":
            raise RuntimeError("fixture")
        return models(era, role) if role == "factchecker" else TimedOutModel([])

    service = client.app.state.research
    with monkeypatch.context() as patch:
        patch.setattr(service, "model_factory", fail)
        response = client.post("/api/research/stream", json=ENGLAND, headers=headers)
        expected = 500 if failure == "exception" else 503
        assert terminal_events(sse_events(response))[-1][1]["error"]["status"] == expected

    recovered = client.post("/api/research/stream", json=ENGLAND, headers=headers)
    assert terminal_events(sse_events(recovered))[-1][0] == "research_finished"


def test_same_tab_cannot_start_another_worker_while_its_previous_stream_drains(client, components):
    models = components[2]
    entered, release = Event(), Event()
    models.gates = {("ENGLAND", "historian"): (entered, release)}
    headers = {"X-Melodia-Research-Client": str(uuid4())}
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.post, "/api/research/stream", json=ENGLAND, headers=headers)
        try:
            assert entered.wait(5)
            duplicate = client.post("/api/research/stream", json=USA, headers=headers)
            assert duplicate.status_code == 429
            assert duplicate.json()["error"]["code"] == "RESEARCH_IN_PROGRESS"
            assert duplicate.headers["retry-after"] == "2"
            assert len(models.started) == 1
        finally:
            release.set()
        assert terminal_events(sse_events(first.result()))[-1][0] == "research_finished"

    assert terminal_events(sse_events(client.post("/api/research/stream", json=USA, headers=headers)))[-1][0] == "research_finished"
    assert len(models.started) == 2


def test_cors_is_local_and_rebinding_host_is_denied(client):
    headers = {"Access-Control-Request-Method": "POST", "Origin": "http://localhost:5173"}
    allowed = client.options("/api/research", headers=headers)
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    denied = client.options("/api/research", headers={**headers, "Origin": "https://external.example"})
    assert "access-control-allow-origin" not in denied.headers
    assert client.get("/api/health", headers={"Host": "external.example"}).status_code == 400


@pytest.mark.parametrize(
    "year,expected",
    [
        (1959, 422),
        (1960, 422),
        (1975, 422),
        (1979, 422),
        (1980, 200),
        (1982, 200),
        (1984, 200),
        (2020, 200),
        (2021, 422),
        ("1984.0", 422),
    ],
)
def test_catalog_year_validation_regression(client, components, year, expected):
    """BUG-001: invalid catalog years must not produce HTTP 500."""
    response = client.get(
        "/api/catalog",
        params={"country_key": "ENGLAND", "year": str(year)},
    )
    assert response.status_code == expected
    if expected == 422:
        assert response.json()["error"]["code"] == "INVALID_REQUEST"
    else:
        assert response.json()["year"] == int(year)
    assert components[2].started == []
