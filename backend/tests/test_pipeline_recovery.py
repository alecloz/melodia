import json
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest, Evidence
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.graph import ResearchOrchestrator
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource
from backend.app.catalog.research_sources import ResearchLibrary, WikimediaSources
from backend.app.main import create_app


ERA = EraRequest(country_key="ENGLAND", year=1998)
TRACK = CatalogRecording(recording_id="demo-arc", title="The Arc", artist="August Quartet",
                         country_key=ERA.country_key, release_year=ERA.year, popularity_year=ERA.year,
                         evidence_ids=["song-doc"])


def test_creation_and_credits_survive_chart_heavy_page(tmp_path, monkeypatch):
    repo = CatalogRepository(tmp_path / "catalog.db")
    provider = WikimediaSources(repo)
    library = ResearchLibrary(repo, ERA, TRACK)
    html = (
        "<table><tr><th>Producer(s)</th><td>June Rivers</td></tr></table>"
        "<p>The Arc is a song by August Quartet released in 1998. It was written by Marina Lane. "
        "Its musical structure is similar to “Blue Window”.</p>"
        "<h2>Recording</h2><p>The musicians recorded the vocals in a warehouse.</p>"
        "<h2>Reviews</h2><p>Critic Lee Jones praised the song The Arc for its arrangement.</p>"
        "<p>The song The Arc peaked at number two on the UK Singles Chart.</p>"
    ) + "".join(f"<p>The song The Arc peaked at number {i} on a regional chart.</p>" for i in range(3, 55))

    def document(url, *, store=True):
        if "duckduckgo" in url:
            return '<div class="no-results"></div>'
        if "/search/page?" in url:
            return json.dumps({"pages": [{"key": "Arc", "title": "The Arc (song)"}]})
        return html

    monkeypatch.setattr(provider, "document", document)
    library.collect_role(provider, RunControl(lambda _: None), "musicologist")
    snapshot = ContextBuilder(library).build(ERA, "musicologist")
    row, = json.loads(snapshot.payload_json)["evidence"]
    for term in ("June Rivers", "Marina Lane", "musical structure", "warehouse", "Lee Jones", "UK Singles Chart"):
        assert term in row["fragment"]
    assert len(row["fragment"].encode()) <= 2000
    assert row["source_id"] == "wikipedia-en-Arc"


def test_recover_publisher_when_initial_results_are_irrelevant(tmp_path, monkeypatch):
    repo = CatalogRepository(tmp_path / "catalog.db")
    repo.add_recording(TRACK.model_copy(update={"evidence_ids": []}))
    provider = WikimediaSources(repo)
    library = ResearchLibrary(repo, ERA)
    queries = []

    def document(url, *, store=True):
        if "duckduckgo" in url:
            queries.append(parse_qs(urlsplit(url).query)["q"][0])
            return '<a class="result-link" href="https://www.bbc.com/irrelevant">Result</a>'
        if "bbc.com" in url:
            return "<p>A film was released in France in 1996.</p>"
        if "/search/page?" in url:
            return json.dumps({"pages": [{"key": "Archive", "title": "Archive"}]})
        if "wikipedia.org" in url:
            return '<p>Programme index</p><a href="https://www.bfi.org.uk/archive/film">Source</a>'
        assert url == "https://www.bfi.org.uk/archive/film"
        return "<p>In 1998 British cinema audiences watched a record number of new films nationwide.</p>"

    monkeypatch.setattr(provider, "document", document)
    library.collect_role(provider, RunControl(lambda _: None), "cultural_expert")
    search = library.searches["cultural_expert"]
    context = ContextBuilder(library).build(ERA, "cultural_expert")
    assert len(set(queries)) == len(queries) == 2
    assert dict(search.provider_counts)["publisher_references"] == 1
    assert dict(search.issues)["https://www.bbc.com/irrelevant"] == "TOPIC_OR_PERIOD_MISMATCH"
    assert search.refinement_added == 1
    assert "bfi.org.uk" in context.payload_json and "France" not in context.payload_json


def test_national_changes_outrank_specialist_competition(tmp_path, monkeypatch):
    provider = WikimediaSources(CatalogRepository(tmp_path / "catalog.db"))

    def document(url, *, store=True):
        if "/search/page?" in url:
            return json.dumps({"pages": [{"key": key, "title": key} for key in ("Match", "Reform")]})
        if "/Match/" in url:
            return "<p>In 1998 a British sports league stopped broadcasting a local tournament.</p>"
        if "/Reform/" in url:
            return "<p>In 1998 a British national reform changed public services for millions of households.</p>"
        return ""

    monkeypatch.setattr(provider, "document", document)
    search = provider.find(ERA, "historian", RunControl(lambda _: None))
    assert "public services" in search.materials[0][1].fragment


class ApproveEverything(FakeLLM):
    supports_verdict_batch = True

    def complete(self, messages, tools, **kwargs):
        self.calls += 1
        body = json.loads(messages[-1]["content"])
        return LLMReply(tool_call=ToolCall("submit_verdicts", {"verdicts": [
            {"id": item["id"], "verdict": "SUPPORTED"} for item in body["claims"]
        ]}))


def music_result(tmp_path, fragment, drafts):
    repo = CatalogRepository(tmp_path / "catalog.db")
    repo.add_source(CatalogSource(source_id="article", title="Weekly charts", url="https://example.org/song"))
    repo.add_evidence(Evidence(**ERA.model_dump(), source_id="article", evidence_id="song-doc", role="musicologist",
                               fragment=fragment, music_recording_id=TRACK.recording_id, music_entity="composition"))
    repo.add_recording(TRACK)
    claims = [
        {"role": "musicologist", "claim_id": str(i), "text": text, "evidence_ids": ["song-doc"],
         "recording_id": TRACK.recording_id, "music_entity": "composition", "music_category": "popularity"}
        for i, text in enumerate(drafts)
    ]
    artist = FakeLLM([
        LLMReply(tool_call=ToolCall("search_catalog", ERA.model_dump())),
        LLMReply(content=json.dumps({"role": "musicologist", "status": "ok", "claims": claims,
                                     "recording_ids": [TRACK.recording_id]})),
    ])
    checker = ApproveEverything([])
    app = create_app(repository=repo, workflow="legacy", model_factory=lambda _, role: checker if role == "factchecker" else artist)
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/api/research/stream", json={
            **ERA.model_dump(), "part": "music", "recording_id": TRACK.recording_id,
        })
        assert response.status_code == 200
        final = response.text.strip().split("\n\n")[-1]
        assert final.startswith("event: research_finished")
        assert checker.calls == 1
        return json.loads(final.split("\n", 1)[1].removeprefix("data: "))


def test_wrong_peak_is_blocked_despite_supported(tmp_path):
    correct = "Песня заняла второе место в UK Singles Chart."
    result = music_result(
        tmp_path, "The Arc peaked at number two on the UK Singles Chart in 1998. "
        "In 2025 the song ranked 12th in a critics' poll.",
        ["Песня заняла 12-е место в UK Singles Chart.", correct],
    )
    assert [claim["text"] for claim in result["published_claims"]] == [correct]
    assert result["factchecks"][0]["diagnostic_code"] == "CHART_POSITION_MISMATCH"
    assert result["factchecks"][0]["verdict"] == "contradicted"


def test_partial_support_keeps_only_two_us_positions(tmp_path):
    result = music_result(
        tmp_path, "The Arc reached number two on the US Adult Contemporary Chart and number one on Dance Club Songs.",
        ["В Великобритании песня достигла 12-го места в чарте UK Singles Chart, "
         "в то время как в США она стала второй по популярности на Adult Contemporary Chart и первой на Dance Club Songs.",
         "Это был единственный раз, когда обе песни одновременно входили в чарт."],
    )
    published = [claim["text"] for claim in result["published_claims"]]
    assert len(published) == 2 and "Adult Contemporary" in published[0] and "Dance Club Songs" in published[1]
    assert all("Великобритании" not in text and "единственный" not in text for text in published)
    assert {row["diagnostic_code"] for row in result["factchecks"] if not row["published_claim_id"]} == {
        "MISSING_CHART_EVIDENCE", "DEPENDENT_CLAIM",
    }
    assert "PARTIALLY_SUPPORTED_CLAIM" in result["agents"][0]["quality_codes"]


def test_exhausted_empty_search_finishes_without_llm(tmp_path, monkeypatch):
    repo = CatalogRepository(tmp_path / "catalog.db")
    provider = WikimediaSources(repo)
    monkeypatch.setattr(provider, "document", lambda url, **kwargs: '{"pages":[]}' if "/search/page" in url else "")
    library = ResearchLibrary(repo, ERA)
    model = FakeLLM([])
    events = []
    completed = []
    control = RunControl(events.append)
    graph = ResearchOrchestrator(
        ContextBuilder(library), lambda _: model, factchecker=FactChecker(library, model),
        active_roles=("cultural_expert",), prepare_role=lambda role: library.collect_role(provider, control, role),
    )
    result = graph.run(ERA, control=control, on_category=lambda role, run, checks, *_: completed.append((role, run.result.status, checks)))
    assert model.calls == result.model_calls == 0
    assert completed == [("cultural_expert", "empty", [])]
    assert any(event["event"] == "tool_finished" and not event["context"]["selected_evidence_ids"] for event in events)
    assert not any(event["event"] in {"model_started", "verification_started"} for event in events)
