import json

from unittest.mock import Mock

import pytest

from backend.app.agents.contracts import (
    Claim,
    EraRequest,
    Evidence,
)
from backend.app.agents.factchecker import FactChecker
from backend.app.agents.llm import FakeLLM, LLMReply, ToolCall
from backend.app.catalog.repository import (
    CatalogRepository,
    CatalogSource,
)
from backend.app.catalog.seed import seed_catalog


@pytest.fixture
def request_era():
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
            title="Synthetic test source",
            url="https://example.com/evidence",
        )
    )

    for evidence_id, role, year, fragment in [
        (
            "E1",
            "musicologist",
            1975,
            "The song was released in 1975.",
        ),
        (
            "E2",
            "musicologist",
            1975,
            "The song topped the chart for nine weeks.",
        ),
        (
            "E3",
            "historian",
            1975,
            "Historical material.",
        ),
        (
            "E4",
            "musicologist",
            1976,
            "Material from another year.",
        ),
    ]:
        repo.add_evidence(
            Evidence(
                evidence_id=evidence_id,
                source_id="S1",
                country_key="ENGLAND",
                year=year,
                role=role,
                fragment=fragment,
            )
        )

    return repo


@pytest.fixture
def claim():
    return Claim(
        claim_id="C1",
        role="musicologist",
        text="Композиция выпущена в 1975 году.",
        evidence_ids=["E1"],
    )


def make_reply(
    status="supported",
    evidence_ids=None,
    claim_id="C1",
    tool_name="submit_verdict",
):
    return LLMReply(
        tool_call=ToolCall(
            name=tool_name,
            arguments={
                "claim_id": claim_id,
                "status": status,
                "evidence_ids": (
                    ["E1"]
                    if evidence_ids is None
                    else evidence_ids
                ),
                "reason": "Synthetic verification result",
            },
        )
    )


def test_an_album_session_for_another_song_does_not_support_the_named_recording(repository):
    seed_catalog(repository)
    usa = EraRequest(country_key="US", year=1982)
    repository.add_evidence(Evidence(
        evidence_id="other-song", source_id="S1", country_key="US", year=1982, role="musicologist",
        fragment="The first recording session for Thriller took place on April 14 with McCartney for The Girl Is Mine.",
    ))
    claim = Claim(
        claim_id="C1", role="musicologist", evidence_ids=["other-song"],
        text="Песня «Billie Jean» была записана 14 апреля 1982 года вместе с Полом Маккартни.",
    )
    model = FakeLLM([])
    result = FactChecker(repository, model).check(usa, claim)
    assert result.verdict.status == "insufficient" and result.reason_code == "MISSING_RECORDING_SUBJECT"
    assert model.calls == 0

    mixed = claim.model_copy(update={"evidence_ids": ["other-song", "jackson-1982-E1"]})
    model = FakeLLM([make_reply(evidence_ids=["other-song"])])
    result = FactChecker(repository, model).check(usa, mixed)
    assert result.verdict.status == "insufficient" and result.reason_code == "MISSING_RECORDING_SUBJECT"
    assert model.calls == 1


@pytest.mark.parametrize(
    "status,evidence_ids",
    [
        ("supported", ["E1"]),
        ("contradicted", ["E2"]),
        ("insufficient", []),
    ],
)
def test_valid_verdict(
    repository,
    request_era,
    claim,
    status,
    evidence_ids,
):
    llm = FakeLLM([
        make_reply(
            status=status,
            evidence_ids=evidence_ids,
        )
    ])

    checker = FactChecker(repository, llm)

    result = checker.check(request_era, claim)

    assert result.status == "ok"
    assert result.verdict.status == status
    assert result.verdict.evidence_ids == evidence_ids
    assert result.reason_code is None
    assert result.model_calls == 1
    assert llm.calls == 1


@pytest.mark.parametrize(
    "reply,expected_reason",
    [
        (
            make_reply(tool_name="unknown_tool"),
            "INVALID_VERDICT_TOOL",
        ),
        (
            LLMReply(content="Unsupported free text"),
            "INVALID_VERDICT_TOOL",
        ),
        (
            make_reply(claim_id="UNKNOWN"),
            "CLAIM_ID_MISMATCH",
        ),
        (
            make_reply(evidence_ids=["UNKNOWN"]),
            "INVALID_EVIDENCE_REFERENCE",
        ),
        (
            make_reply(evidence_ids=[]),
            "INVALID_VERDICT_SCHEMA",
        ),
        (
            make_reply(evidence_ids=["E2"]),
            "UNCITED_SUPPORT",
        ),
    ],
)
def test_invalid_model_output(
    repository,
    request_era,
    claim,
    reply,
    expected_reason,
):
    llm = FakeLLM([reply])

    result = FactChecker(
        repository, llm
    ).check(request_era, claim)

    assert result.status == "invalid"
    assert result.reason_code == expected_reason
    assert result.verdict.status == "insufficient"
    assert result.verdict.evidence_ids == []
    assert result.model_calls == 1


@pytest.mark.parametrize(
    "evidence_id",
    ["UNKNOWN", "E3", "E4"],
)
def test_missing_or_out_of_scope_evidence(
    repository,
    request_era,
    claim,
    evidence_id,
):
    claim = claim.model_copy(
        update={"evidence_ids": [evidence_id]}
    )

    llm = FakeLLM([])

    result = FactChecker(
        repository, llm
    ).check(request_era, claim)

    assert result.status == "skipped"
    assert result.reason_code == (
        "MISSING_OR_OUT_OF_SCOPE_EVIDENCE"
    )
    assert result.verdict.status == "insufficient"
    assert result.model_calls == 0
    assert llm.calls == 0


def test_context_budget(
    repository,
    request_era,
    claim,
):
    llm = FakeLLM([])

    checker = FactChecker(
        repository,
        llm,
        max_context_bytes=10,
    )

    result = checker.check(request_era, claim)

    assert result.status == "skipped"
    assert result.reason_code == "CONTEXT_LIMIT_EXCEEDED"
    assert result.verdict.status == "insufficient"
    assert result.context_size_bytes > 10
    assert llm.calls == 0


@pytest.mark.parametrize(
    "error,status,reason",
    [
        (
            TimeoutError("Synthetic timeout"),
            "timeout",
            "MODEL_TIMEOUT",
        ),
        (
            RuntimeError("Synthetic failure"),
            "error",
            "MODEL_ERROR",
        ),
    ],
)
def test_model_failure(
    repository,
    request_era,
    claim,
    error,
    status,
    reason,
):
    llm = Mock()
    llm.complete.side_effect = error

    result = FactChecker(
        repository, llm
    ).check(request_era, claim)

    assert result.status == status
    assert result.reason_code == reason
    assert result.verdict.status == "insufficient"
    assert result.verdict.evidence_ids == []
    assert result.model_calls == 1


def test_evidence_retrieval_failure(
    request_era,
    claim,
):
    repository = Mock()

    repository.find_evidence.side_effect = RuntimeError(
        "Synthetic database failure"
    )

    llm = FakeLLM([])

    result = FactChecker(
        repository, llm
    ).check(request_era, claim)

    assert result.status == "error"
    assert result.reason_code == "EVIDENCE_RETRIEVAL_ERROR"
    assert result.verdict.status == "insufficient"
    assert result.model_calls == 0
    assert llm.calls == 0


def test_context_isolation(
    repository,
    request_era,
    claim,
):
    llm = Mock()
    llm.complete.return_value = make_reply()

    result = FactChecker(
        repository, llm
    ).check(request_era, claim)

    assert result.status == "ok"

    arguments = llm.complete.call_args.kwargs
    messages = arguments["messages"]

    payload = json.loads(messages[1]["content"])

    assert payload["request"] == {
        "country_key": "ENGLAND",
        "year": 1975,
    }

    assert payload["claim"]["claim_id"] == "C1"

    assert [
        item["evidence_id"]
        for item in payload["evidence"]
    ] == ["E1"]

    assert [
        item["evidence_id"]
        for item in payload["additional_evidence"]
    ] == ["E2"]

    assert arguments["tools"][0]["name"] == "submit_verdict"
