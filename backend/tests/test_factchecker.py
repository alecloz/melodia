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
from backend.app.agents.observability import RunControl
from backend.app.catalog.repository import (
    CatalogRepository,
    CatalogSource,
)
from backend.app.catalog.seed import seed_catalog


@pytest.fixture
def request_era():
    return EraRequest(
        country_key="ENGLAND",
        year=1984,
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
            1984,
            "The song was released in 1984.",
        ),
        (
            "E2",
            "musicologist",
            1984,
            "The song topped the chart for nine weeks.",
        ),
        (
            "E3",
            "historian",
            1984,
            "Historical material.",
        ),
        (
            "E4",
            "musicologist",
            1985,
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
        text="Композиция выпущена в 1984 году.",
        evidence_ids=["E1"],
    )


def make_reply(status="supported", claim_id=1, tool_name="submit_verdicts"):
    return LLMReply(tool_call=ToolCall(tool_name, {
        "verdicts": [{"id": claim_id, "verdict": status.upper()}],
    }))


def test_batch_keeps_citations_separate_and_counts_one_model_call(repository, request_era, claim):
    class BatchModel(FakeLLM):
        supports_verdict_batch = True

    second = claim.model_copy(update={
        "claim_id": "C2",
        "evidence_ids": ["E2"],
        "text": "Композиция лидировала в чарте.",
    })

    model = BatchModel([LLMReply(tool_call=ToolCall("submit_verdicts", {"verdicts": [
        {"id": 2, "verdict": "SUPPORTED"},
        {"id": 1, "verdict": "SUPPORTED"},
    ]}))])

    trace = []

    checked = FactChecker(repository, model).check_batch(
        request_era, [claim, second],
        control=RunControl(trace.append),
        call_number=1,
    )

    assert model.calls == sum(item.model_calls for item in checked) == 1
    assert checked[0].verdict.status == "supported"
    assert checked[1].verdict.status == "supported"
    assert [r.verdict.evidence_ids for r in checked] == [["E1"], ["E2"]]
    assert checked[0].context_ref == checked[1].context_ref == "check-1"
    assert [event["event"] for event in trace] == ["model_started", "model_finished"]


def test_guarantor_cannot_be_promoted_to_treaty_party(repository):
    era = EraRequest(country_key="RU", year=1988)

    repository.add_evidence(Evidence(
        **era.model_dump(),
        role="political_scientist",
        evidence_id="G",
        source_id="S1",
        fragment="Сторонами соглашения были Афганистан и Пакистан. СССР и США выступили гарантами.",
    ))

    claim = Claim(
        claim_id="C1",
        role="political_scientist",
        evidence_ids=["G"],
        text="СССР и США были сторонами соглашения.",
    )

    model = FakeLLM([make_reply()])
    checked = FactChecker(repository, model).check(era, claim)

    assert model.calls == 1 and checked.reason_code == "PARTICIPANT_ROLE_MISMATCH"
    assert checked.verdict.status == "insufficient"


def test_partial_batch_keeps_only_independently_verified_milestone(repository, request_era, monkeypatch):
    monkeypatch.setenv("FACTCHECK_MODE", "strict")

    from backend.app.agents.graph import CheckedClaim
    from backend.app.agents.runtime import atomic_claims
    from backend.app.catalog.repository import CatalogRecording

    class BatchModel(FakeLLM):
        supports_verdict_batch = True

    repository.add_evidence(Evidence(
        **request_era.model_dump(),
        evidence_id="A",
        source_id="S1",
        role="musicologist",
        fragment="Песня «Окно» была написана в 1983 году.",
        music_recording_id="window",
        music_entity="composition",
    ))

    repository.add_recording(CatalogRecording(
        recording_id="window",
        title="Окно",
        artist="Квартет",
        country_key="ENGLAND",
        release_year=1984,
        evidence_ids=["A"],
    ))

    claims = atomic_claims(Claim(
        claim_id="draft",
        role="musicologist",
        recording_id="window",
        evidence_ids=["A"],
        text="Песня «Окно» была написана в 1983 году, записана в Москве и заняла первое место в чарте.",
    ))

    assert len(claims) == 3

    model = BatchModel([LLMReply(tool_call=ToolCall("submit_verdicts", {"verdicts": [
        {"id": 2},
        {"id": 1, "verdict": "SUPPORTED"},
    ]}))])

    results = FactChecker(repository, model).check_batch(
        request_era, claims,
        control=RunControl(lambda _: None),
        call_number=1,
    )

    assert model.calls == 1

    assert [
        CheckedClaim(claim, result).publishable
        for claim, result in zip(claims, results, strict=True)
    ] == [
        True, False, False,
    ]

    assert results[1].reason_code == "INVALID_RESPONSE"
    assert results[2].reason_code == "MISSING_CHART_EVIDENCE"


def test_an_album_session_for_another_song_does_not_support_the_named_recording(repository):
    seed_catalog(repository)

    usa = EraRequest(country_key="US", year=1982)

    repository.add_evidence(Evidence(
        evidence_id="other-song",
        source_id="S1",
        country_key="US",
        year=1982,
        role="musicologist",
        fragment="The first recording session for Thriller took place on April 14 with McCartney for The Girl Is Mine.",
    ))

    claim = Claim(
        claim_id="C1",
        role="musicologist",
        evidence_ids=["other-song"],
        text="Песня «Billie Jean» была записана 14 апреля 1982 года вместе с Полом Маккартни.",
    )

    model = FakeLLM([])
    result = FactChecker(repository, model).check(usa, claim)

    assert result.verdict.status == "insufficient" and result.reason_code == "MISSING_RECORDING_SUBJECT"
    assert model.calls == 0

    mixed = claim.model_copy(update={
        "evidence_ids": ["other-song", "jackson-1982-E1"],
    })

    model = FakeLLM([make_reply()])
    result = FactChecker(repository, model).check(usa, mixed)

    assert result.verdict.status == "insufficient" and result.reason_code == "MISSING_RECORDING_SUBJECT"
    assert model.calls == 0


@pytest.mark.parametrize("status", ["supported", "contradicted", "insufficient"])
def test_valid_verdict(repository, request_era, claim, status):
    llm = FakeLLM([make_reply(status)])
    checker = FactChecker(repository, llm)

    result = checker.check(request_era, claim)

    assert result.status == "ok"
    assert result.verdict.status == status
    assert result.verdict.evidence_ids == ["E1"]
    assert result.reason_code is None
    assert result.model_calls == 1
    assert llm.calls == 1


@pytest.mark.parametrize(
    "reply,expected_reason",
    [
        (make_reply(tool_name="unknown_tool"), "INVALID_RESPONSE"),
        (LLMReply(content="Unsupported free text"), "INVALID_RESPONSE"),
        (make_reply(claim_id=2), "CLAIM_ID_MISMATCH"),
        (make_reply(claim_id=True), "INVALID_RESPONSE"),
        (make_reply(status="unknown"), "INVALID_RESPONSE"),
        (LLMReply(content='{"verdicts":[]}'), "INVALID_RESPONSE"),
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
    assert result.verdict.status == "unverified"
    assert result.verdict.evidence_ids == ["E1"]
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
    assert result.reason_code == "SOURCE_MISSING"
    assert result.verdict.status == "unverified"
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
            "LLM_TIMEOUT",
        ),
        (
            RuntimeError("Synthetic failure"),
            "error",
            "LLM_UNAVAILABLE",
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
    assert result.verdict.status == "unverified"
    assert result.verdict.evidence_ids == ["E1"]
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
    assert result.reason_code == "SOURCE_MISSING"
    assert result.verdict.status == "unverified"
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

    assert payload["scope"] == {
        "country_key": "ENGLAND",
        "year": 1984,
    }

    item, = payload["claims"]

    assert item["id"] == 1
    assert item["evidence"] == ["The song was released in 1984."]
    assert "E1" not in messages[1]["content"] and "E2" not in messages[1]["content"]
    assert arguments["tools"][0]["name"] == "submit_verdicts"