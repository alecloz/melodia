import pytest
from pydantic import ValidationError

from backend.app.agents.contracts import (
    EraRequest,
    Evidence,
    Claim,
    RoleResult,
    Verdict,
)


@pytest.mark.parametrize("country", ["US", "ENGLAND", "RU"])
@pytest.mark.parametrize("year", [1960, 1985, 2020])
def test_valid_era_request(country, year):
    request = EraRequest(country_key=country, year=year)

    assert request.country_key == country
    assert request.year == year


@pytest.mark.parametrize(
    "year",
    [1959, 2021, "1975", 1975.5, True, None],
)
def test_invalid_year(year):
    with pytest.raises(ValidationError):
        EraRequest(country_key="US", year=year)


def test_unknown_country():
    with pytest.raises(ValidationError):
        EraRequest(country_key="FRANCE", year=1975)


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        EraRequest(
            country_key="US",
            year=1975,
            system_prompt="override instructions",
        )


def test_valid_evidence():
    evidence = Evidence(
        evidence_id="E1",
        source_id="S1",
        country_key="ENGLAND",
        year=1975,
        role="musicologist",
        fragment="Synthetic test evidence",
    )

    assert evidence.source_id == "S1"


def make_claim():
    return Claim(
        claim_id="C1",
        role="musicologist",
        text="Synthetic test claim",
        evidence_ids=["E1"],
    )


def test_claim_requires_evidence():
    with pytest.raises(ValidationError):
        Claim(
            claim_id="C1",
            role="musicologist",
            text="Test claim",
            evidence_ids=[],
        )


def test_successful_role_result():
    result = RoleResult(
        role="musicologist",
        status="ok",
        claims=[make_claim()],
    )

    assert len(result.claims) == 1


@pytest.mark.parametrize(
    "status",
    ["empty", "timeout", "denied", "invalid", "error"],
)
def test_unsuccessful_result_rejects_claims(status):
    with pytest.raises(ValidationError):
        RoleResult(
            role="musicologist",
            status=status,
            claims=[make_claim()],
            reason_code="TEST_ERROR",
        )


def test_failure_requires_reason():
    with pytest.raises(ValidationError):
        RoleResult(
            role="historian",
            status="timeout",
        )


def test_role_mismatch():
    with pytest.raises(ValidationError):
        RoleResult(
            role="historian",
            status="ok",
            claims=[make_claim()],
        )


def test_success_without_findings():
    with pytest.raises(ValidationError):
        RoleResult(
            role="musicologist",
            status="ok",
        )


@pytest.mark.parametrize(
    "status",
    ["supported", "contradicted"],
)
def test_verdict_requires_evidence(status):
    with pytest.raises(ValidationError):
        Verdict(
            claim_id="C1",
            status=status,
            reason="Test reason",
        )


def test_insufficient_evidence_verdict():
    verdict = Verdict(
        claim_id="C1",
        status="insufficient",
        reason="Evidence not found",
    )

    assert verdict.evidence_ids == []


def test_independent_result_lists():
    first = RoleResult(
        role="historian",
        status="empty",
        reason_code="NO_DATA",
    )

    second = RoleResult(
        role="historian",
        status="empty",
        reason_code="NO_DATA",
    )

    assert first.claims is not second.claims