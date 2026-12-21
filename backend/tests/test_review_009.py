import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient

from backend.app.agents.contracts import EraRequest, Evidence
from backend.app.agents.graph import ACTIVE_ROLES
from backend.app.agents.llm import LLMReply, ToolCall
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import CatalogRecording, CatalogRepository, CatalogSource
from backend.app.catalog.research_sources import WikimediaSources, select_fragment
from backend.app.catalog.seed import seed_catalog
from backend.app.main import create_app


class Model:
    mode = "fake"

    def __init__(self, scope, role, leak=False):
        self.scope = scope
        self.role = role
        self.leak = leak

    def complete(self, messages, tools, **kwargs):
        context = json.loads(messages[-1]["content"])
        if self.role == "factchecker":
            claim = context["claim"]
            return LLMReply(tool_call=ToolCall("submit_verdict", {
                "claim_id": claim["claim_id"], "status": "supported", "reason": "Текст источника",
                "evidence_ids": claim["evidence_ids"],
            }))
        if messages[-1]["role"] != "function":
            selection = {"work_id": self.scope.work_id} if hasattr(self.scope, "work_id") else self.scope.model_dump()
            return LLMReply(tool_call=ToolCall(tools[0]["name"], selection))
        proof = context["evidence"]
        claims = [{
            "claim_id": f"private-{self.role}", "role": self.role,
            "text": proof[0]["fragment"] if proof else "Неподтверждённое утверждение",
            "evidence_ids": [proof[0]["evidence_id"] if proof else "invented-id"],
        }] if proof or self.leak else []
        return LLMReply(content=json.dumps({
            "role": self.role, "status": "ok" if claims else "empty", "claims": claims,
            "reason_code": None if claims else "NO_FINDINGS",
        }))


class MusicHistoryModel(Model):
    def complete(self, messages, tools, **kwargs):
        reply = super().complete(messages, tools, **kwargs)
        if self.role != "musicologist" or messages[-1]["role"] != "function":
            return reply
        snapshot = json.loads(messages[-1]["content"])
        result = json.loads(reply.content)
        for claim in result["claims"]:
            claim["music_category"] = "premiere"
            claim["music_entity"] = "composition" if snapshot["recordings"] else "classical_work"
            if snapshot["recordings"]:
                claim["recording_id"] = snapshot["recordings"][0]["recording_id"]
        if snapshot["recordings"] and result["claims"]:
            result["claims"].append({**result["claims"][0], "claim_id": "duplicate-wording"})
        return LLMReply(content=json.dumps(result))


def terminal(response):
    assert response.status_code == 200
    frames = response.text.strip().split("\n\n")
    assert frames[-1].startswith("event: research_finished")
    return json.loads(frames[-1].split("\n", 1)[1].removeprefix("data: "))


def test_classical_wikimedia_evidence_reaches_all_roles_and_the_same_publication_gate(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_catalog(repo)
    queries = []

    def document(self, url):
        if "/search/page?" in url:
            queries.append(url)
            return json.dumps({"pages": [{"id": 42, "key": "Moonlight_Sonata", "title": "Moonlight Sonata"}]})
        if "Piano_Sonata_No." in url:
            return "<p>Beethoven completed the Moonlight Sonata in 1801. Its premiere is not documented.</p>"
        return "<p>In 1801, the government in Vienna reviewed trade and opera funding, according to the archives.</p>"

    monkeypatch.setattr(WikimediaSources, "document", document)
    with TestClient(create_app(repository=repo, model_factory=MusicHistoryModel), base_url="http://localhost") as client:
        client.app.state.research.source_provider = WikimediaSources(repo)
        response = client.post("/api/research/classical/stream", json={"work_id": "moonlight"})
        result = terminal(response)
        assert result["country_key"] is None and result["year"] == 1801
        assert result["work_id"] == "moonlight" and result["recordings"] == []
        assert result["verification_status"] == "ok" and result["verified_claims"] == 5
        assert set(item["role"] for item in result["published_claims"]) == set(ACTIVE_ROLES)
        music, = [item for item in result["published_claims"] if item["role"] == "musicologist"]
        assert music["music_category"] == "premiere" and music["music_entity"] == "classical_work"
        assert music["recording_id"] is None
        assert len(set(queries)) == 6
        assert all(agent["source_count"] >= 1 for agent in result["agents"])
        assert all(len(agent["search_queries"]) == (2 if agent["role"] == "musicologist" else 1)
                   for agent in result["agents"])
        checks = [item for item in result["context_inspector"] if item["role"] == "factchecker"]
        assert {item["checked_claim_role"] for item in checks} == set(ACTIVE_ROLES)
        assert len({item["checked_claim_id"] for item in checks}) == 5
        assert "private-" not in response.text
        assert client.get("/api/catalog", params={"country_key": "RU", "year": 1801}).status_code == 422
        assert client.post("/api/research/stream", json={"country_key": "RU", "year": 1801}).status_code == 422
        assert client.post("/api/research/classical/stream", json={"work_id": "invented"}).status_code == 422
        assert len(client.get("/api/catalog", params={"country_key": "RU", "year": 1982}).json()["recordings"]) == 1
        playback = {"country_key": "RU", "year": 1982, "recording_id": "kino-1982-sunny-days"}
        approved = client.post("/api/playback", json=playback).json()["sources"]
        assert [item["embed_url"] for item in approved] == ["https://www.youtube.com/embed/n4VNL7W1Ib4"]
        assert client.post("/api/playback", json={**playback, "excluded_providers": ["youtube"]}).json()["sources"] == []


def test_unavailable_source_cannot_produce_a_publishable_claim(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))

    def offline(self, url):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(WikimediaSources, "document", offline)
    factory = lambda scope, role: Model(scope, role, leak=True)
    with TestClient(create_app(repository=repo, model_factory=factory), base_url="http://localhost") as client:
        client.app.state.research.source_provider = WikimediaSources(repo)
        response = client.post("/api/research/classical/stream", json={"work_id": "moonlight"})
        result = terminal(response)
        assert set(result["unavailable_sources"]) == set(ACTIVE_ROLES)
        assert result["published_claims"] == []
        assert result["source_count"] == 0 and result["verified_claims"] == 0
        assert {item["status"] for item in result["agents"]} == {"invalid"}


def test_fragment_keeps_more_distinct_facts_and_dated_context_without_cutting_sentences():
    paragraphs = [
        "In 1982, manufacturing output declined across the United States. The recession drove household spending down.",
        "In 1982, Congress approved a tax bill that changed government revenue targets and economic forecasts.",
        "In 1982, unemployment increased as employers in several industries cut jobs.",
        "In 1982, falling inflation changed the debate about consumer prices.",
        "In 1989, a separate recession affected unrelated countries and markets.",
        "In 1982, manufacturing output declined across the United States. The recession drove household spending down.",
    ]
    fragment = select_fragment(paragraphs, re.compile(r"\b1982\b"), ("recession", "tax", "inflation", "unemployment"))
    assert all(topic in fragment for topic in ("spending down", "tax bill", "unemployment", "inflation"))
    assert "1989" not in fragment and fragment.count("spending down") == 1
    assert all(line.endswith(".") for line in fragment.splitlines())
    assert len(fragment.encode("utf-8")) <= 2000


def test_date_alone_does_not_make_an_off_topic_fragment_economic_evidence():
    paragraphs = [
        "In 1801, a cavalry officer died in Vienna after serving the monarchy for many years.",
        "In 1801, wartime spending caused the government's debt to increase significantly in Austria.",
        "In 1801, a banking reform in Russia addressed other monetary conditions.",
    ]
    fragment = select_fragment(
        paragraphs, re.compile("1801"), ("debt", "bank"), require_topic=True,
        region=re.compile(r"\b(?:Vienna|Austria)\b"),
    )
    assert "debt" in fragment
    assert "cavalry" not in fragment and "Russia" not in fragment


def test_search_ranks_relevant_sources_deduplicates_and_runs_one_follow_up(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    provider = WikimediaSources(repo)
    queries = []
    weak = "В 1987 году комиссия обсудила исполнение решений правительства СССР."
    strong = "В 1987 году правительство СССР обсуждало политические реформы и выборы в местные советы."
    html = {
        "Foreign": "<p>В 1987 году парламент Франции назначил новые выборы.</p>",
        "Weak": f"<p>{weak}</p>",
        "Mirror": f"<p>{weak}</p>",
        "Strong": f"<p>{strong}</p>",
    }

    def document(url):
        path = urlsplit(url)
        if path.query:
            queries.append(parse_qs(path.query)["q"][0])
            keys = ["Weak", "Foreign", "Mirror"] if len(queries) == 1 else ["Weak", "Strong"]
            return json.dumps({"pages": [{"key": key, "title": key} for key in keys]})
        return html[path.path.split("/")[-2]]

    monkeypatch.setattr(provider, "document", document)
    found = provider.find(EraRequest(country_key="RU", year=1987), "political_scientist", RunControl(lambda _: None))
    assert found.queries == tuple(queries) and len(queries) == 2
    assert all('"СССР" "1987"' in query for query in queries)
    assert "дипломатия" in queries[1]
    assert found.found_documents == 4 and not found.unavailable
    assert [item.fragment for _, item in found.materials] == [strong, weak]
    assert [item.evidence_id for _, item in found.materials] == ["W-P1", "W-P2"]


def test_song_search_keeps_creation_chronology_and_rejects_another_song(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_catalog(repo)
    provider = WikimediaSources(repo)

    def document(url):
        path = urlsplit(url)
        if path.query:
            return json.dumps({"pages": [{"key": "other", "title": "Другая песня"}]})
        if "%D0%BF%D0%B5%D1%81%D0%BD%D1%8F" in path.path:
            return "<p>«Гру́ппа кро́ви» — песня советской группы «Кино», впервые исполненная в 1987 году.</p>"
        return "<p>В 1988 году «Кино» включило другую песню в альбом «Группа крови».</p>"

    monkeypatch.setattr(provider, "document", document)
    found = provider.find(EraRequest(country_key="RU", year=1988), "musicologist", RunControl(lambda _: None))
    assert len(found.queries) == 2
    assert all(query.startswith('"Группа крови" "Кино"') and "1988" not in query for query in found.queries)
    assert "аранжировка" in found.queries[0] and "songwriting" in found.queries[1]
    assert "впервые исполненная в 1987 году" in found.materials[0][1].fragment
    assert found.materials[0][1].music_entity == "composition"
    assert all(source.title != "Другая песня · Wikipedia (CC BY-SA)" for source, _ in found.materials)


def test_catalog_document_extracts_song_creation_from_publisher_article(tmp_path, monkeypatch):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    provider = WikimediaSources(repo)
    recording = CatalogRecording(recording_id="demo", title="Контур", artist="Трио", country_key="RU",
                                 release_year=1988, evidence_ids=["E1"])
    html = (
        '<meta property="og:title" content="Интервью"> <p>Посторонняя навигация.</p>'
        '<div itemprop="articleBody"><p>Участники трио вспоминали, как написали песню «Контур» в 1986 году.</p>'
        '<div><p>При подготовке аранжировки музыканты несколько раз меняли партии инструментов.</p></div>'
        '</div><p>Другая песня группы вышла в 1988 году.</p>'
    )
    monkeypatch.setattr(provider, "document", lambda url: html)
    material = provider.publisher_material("https://www.nashe.ru/news/example-interview", recording)
    assert material
    source, fragment = material
    assert source.title == "Интервью"
    assert "1986" in fragment and "меняли партии инструментов" in fragment
    assert "навигация" not in fragment and "Другая песня" not in fragment
    unrelated = recording.model_copy(update={"title": "Другая песня"})
    assert provider.publisher_material("https://www.nashe.ru/news/example-interview", unrelated) is None


def test_selected_recording_history_survives_publication_gate_and_stays_in_scope(tmp_path):
    repo = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_catalog(repo)
    era = EraRequest(country_key="RU", year=1988)
    repo.add_source(CatalogSource(source_id="demo", title="Архив", url="https://example.test/"))
    repo.add_evidence(Evidence(
        **era.model_dump(), source_id="demo", evidence_id="demo-premiere", role="musicologist",
        fragment="Песня «Новый мотив» была впервые исполнена ансамблем «Пример» в 1986 году.",
        music_entity="composition", music_recording_id="new-motif",
    ))
    repo.add_recording(CatalogRecording(
        **era.model_dump(exclude={"year"}), release_year=era.year, recording_id="new-motif",
        title="Новый мотив", artist="Пример", evidence_ids=["demo-premiere"],
    ))
    with TestClient(create_app(repository=repo, model_factory=MusicHistoryModel), base_url="http://localhost") as client:
        target = {**era.model_dump(), "recording_id": "new-motif"}
        response = client.post("/api/research/stream", json=target)
        result = terminal(response)
        assert result["recording_id"] == target["recording_id"]
        music, = [claim for claim in result["published_claims"] if claim["role"] == "musicologist"]
        assert music["recording_id"] == target["recording_id"] and music["music_category"] == "premiere"
        assert music["sources"][0]["evidence_id"] == "demo-premiere"
        assert "1986" in music["text"]
        assert sum(check["role"] == "musicologist" for check in result["factchecks"]) == 1
        context, = [entry for entry in result["context_inspector"] if entry["role"] == "musicologist"]
        assert context["selected_recording_ids"] == ["new-motif"]
        assert context["selected_evidence_ids"] == ["demo-premiere"]
        assert client.post("/api/research/stream", json={**target, "year": 1987}).status_code == 404
