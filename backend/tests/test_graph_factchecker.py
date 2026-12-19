import json

import pytest

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest, Evidence
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.graph import ResearchOrchestrator
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.catalog.repository import (
    CatalogRepository,
    CatalogRecording,
    CatalogSource,
)


@pytest.fixture
def era():
    return EraRequest(
        country_key="ENGLAND",
        year=1975,
    )


@pytest.fixture
def repository(tmp_path):
    repo = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    repo.add_source(
        CatalogSource(
            source_id="S1",
            title="Synthetic source",
            url="https://example.com/source",
        )
    )

    repo.add_evidence(
        Evidence(
            evidence_id="E1",
            source_id="S1",
            country_key="ENGLAND",
            year=1975,
            role="musicologist",
            fragment="The song was released in 1975.",
        )
    )

    repo.add_evidence(
        Evidence(
            evidence_id="E2",
            source_id="S1",
            country_key="ENGLAND",
            year=1975,
            role="historian",
            fragment="A historical event occurred in 1975.",
        )
    )

    repo.add_recording(
        CatalogRecording(
            recording_id="R1",
            title="Test song",
            artist="Test artist",
            country_key="ENGLAND",
            release_year=1975,
            evidence_ids=["E1"],
        )
    )

    return repo


def research_llm(role):
    is_music = role == "musicologist"

    evidence_id = "E1" if is_music else "E2"

    tool_name = (
        "search_catalog"
        if is_music
        else "search_history"
    )

    return FakeLLM([
        LLMReply(
            tool_call=ToolCall(
                name=tool_name,
                arguments={
                    "country_key": "ENGLAND",
                    "year": 1975,
                },
            )
        ),
        LLMReply(
            content=json.dumps({
                "role": role,
                "status": "ok",
                "claims": [
                    {
                        "claim_id": "C1",
                        "role": role,
                        "text": "Synthetic claim",
                        "evidence_ids": [evidence_id],
                    }
                ],
                "recording_ids": (
                    ["R1"] if is_music else []
                ),
            })
        ),
    ])


def verdict_reply(status, evidence_id):
    return LLMReply(
        tool_call=ToolCall(
            name="submit_verdict",
            arguments={
                "claim_id": "C1",
                "status": status,
                "evidence_ids": (
                    [evidence_id]
                    if evidence_id
                    else []
                ),
                "reason": "Synthetic verdict",
            },
        )
    )


def build_graph(repository, verdicts=None):
    checker = None

    if verdicts is not None:
        checker = FactChecker(
            repository=repository,
            llm=FakeLLM(verdicts),
        )

    return ResearchOrchestrator(
        active_roles=("musicologist", "historian"),
        context_builder=ContextBuilder(repository),
        llm_factory=research_llm,
        factchecker=checker,
    )


def test_only_supported_claim_is_published(
    repository,
    era,
):
    graph = build_graph(
        repository,
        [
            verdict_reply("supported", "E1"),
            verdict_reply("contradicted", "E2"),
        ],
    )

    result = graph.run(era)

    assert result.status == "ok"
    assert result.verification_status == "ok"

    assert len(result.checked_claims) == 2
    assert len(result.published_claims) == 1

    assert result.published_claims[0].role == "musicologist"
    assert result.published_claims[0].evidence_ids == ["E1"]

    assert result.research_model_calls == 4
    assert result.verification_model_calls == 2
    assert result.model_calls == 6
    assert result.tool_calls == 2


def test_unverified_claims_are_blocked(
    repository,
    era,
):
    graph = build_graph(
        repository,
        [
            verdict_reply("insufficient", None),
            verdict_reply("contradicted", "E2"),
        ],
    )

    result = graph.run(era)

    assert result.verification_status == "ok"
    assert len(result.checked_claims) == 2
    assert result.published_claims == []


def test_partial_verification_failure(
    repository,
    era,
):
    graph = build_graph(
        repository,
        [verdict_reply("supported", "E1")],
    )

    result = graph.run(era)

    assert result.verification_status == "partial"

    assert len(result.published_claims) == 1
    assert result.published_claims[0].role == "musicologist"

    second = result.checked_claims[1]

    assert second.verification.status == "error"
    assert second.verification.reason_code == "MODEL_ERROR"
    assert not second.publishable


def test_total_verification_failure(
    repository,
    era,
):
    graph = build_graph(repository, [])

    result = graph.run(era)

    assert result.status == "ok"
    assert result.verification_status == "failed"

    assert len(result.checked_claims) == 2
    assert result.published_claims == []


def test_graph_without_factchecker(
    repository,
    era,
):
    graph = build_graph(repository)

    result = graph.run(era)

    assert result.status == "ok"
    assert result.verification_status == "not_run"

    assert result.checked_claims == []
    assert result.published_claims == []
    assert result.verification_model_calls == 0
    assert result.model_calls == 4


def test_equal_claim_ids_from_independent_roles(
    repository,
    era,
):
    graph = build_graph(
        repository,
        [
            verdict_reply("supported", "E1"),
            verdict_reply("supported", "E2"),
        ],
    )

    result = graph.run(era)

    assert len(result.published_claims) == 2

    assert {
        item.role
        for item in result.published_claims
    } == {
        "musicologist",
        "historian",
    }

    assert all(
        item.claim_id == "C1"
        for item in result.published_claims
    )

    assert {
        tuple(item.evidence_ids)
        for item in result.published_claims
    } == {
        ("E1",),
        ("E2",),
    }
