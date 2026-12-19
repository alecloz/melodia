import json

import pytest

from backend.app.agents.context import ContextBuilder
from backend.app.agents.contracts import EraRequest
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import seed_catalog


@pytest.fixture
def repository(tmp_path):
    repo = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    seed_catalog(repo)

    return repo


@pytest.fixture
def request_era():
    return EraRequest(
        country_key="ENGLAND",
        year=1975,
    )


def test_musicologist_context(repository, request_era):
    snapshot = ContextBuilder(repository).build(
        request_era,
        "musicologist",
    )

    payload = json.loads(snapshot.payload_json)

    assert len(payload["recordings"]) == 1
    assert len(payload["evidence"]) == 2

    assert (
        payload["recordings"][0]["title"]
        == "Bohemian Rhapsody"
    )


def test_historian_context(repository, request_era):
    snapshot = ContextBuilder(repository).build(
        request_era,
        "historian",
    )

    payload = json.loads(snapshot.payload_json)

    assert len(payload["evidence"]) == 1
    assert payload["recordings"] == []

    assert all(
        item["role"] == "historian"
        for item in payload["evidence"]
    )


def test_country_and_year_isolation(repository, request_era):
    snapshot = ContextBuilder(repository).build(
        request_era,
        "musicologist",
    )

    payload = json.loads(snapshot.payload_json)

    assert all(
        item["country_key"] == "ENGLAND"
        and item["year"] == 1975
        for item in payload["evidence"]
    )


def test_empty_context(repository):
    request = EraRequest(
        country_key="US",
        year=1960,
    )

    snapshot = ContextBuilder(repository).build(
        request,
        "historian",
    )

    payload = json.loads(snapshot.payload_json)

    assert payload["evidence"] == []
    assert payload["recordings"] == []


def test_context_budget(repository, request_era):
    snapshot = ContextBuilder(
        repository,
        max_bytes=150,
    ).build(
        request_era,
        "musicologist",
    )

    assert snapshot.size_bytes <= 150

    assert any(
        reason == "context_limit"
        for _, reason in snapshot.excluded
    )


def test_recording_requires_selected_evidence(
    repository,
    request_era,
):
    snapshot = ContextBuilder(
        repository,
        max_bytes=150,
    ).build(
        request_era,
        "musicologist",
    )

    assert snapshot.selected_recording_ids == ()

    assert (
        "queen-1975",
        "missing_evidence",
    ) in snapshot.excluded


def test_invalid_budget(repository):
    with pytest.raises(ValueError):
        ContextBuilder(repository, max_bytes=0)


def test_budget_smaller_than_base_context(
    repository,
    request_era,
):
    with pytest.raises(ValueError):
        ContextBuilder(
            repository,
            max_bytes=1,
        ).build(
            request_era,
            "historian",
        )


def test_context_is_deterministic(
    repository,
    request_era,
):
    builder = ContextBuilder(repository)

    first = builder.build(request_era, "musicologist")
    second = builder.build(request_era, "musicologist")

    assert first == second


def test_trace_contains_no_evidence_content(
    repository,
    request_era,
):
    snapshot = ContextBuilder(repository).build(
        request_era,
        "historian",
    )

    trace = snapshot.trace_summary()

    assert trace["selected_evidence_ids"]
    assert "evidence" not in trace
    assert "payload_json" not in trace
    assert "референдум" not in str(trace)