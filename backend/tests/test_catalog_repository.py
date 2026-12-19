import sqlite3

import pytest

from backend.app.agents.contracts import (
    EraRequest,
    Evidence,
)

from backend.app.catalog.repository import (
    CatalogRepository,
    CatalogSource,
    CatalogRecording,
)


@pytest.fixture
def repository(tmp_path):
    return CatalogRepository(
        str(tmp_path / "catalog.db")
    )


@pytest.fixture
def source():
    return CatalogSource(
        source_id="S1",
        title="Synthetic source",
        url="https://example.org/music",
    )


@pytest.fixture
def evidence():
    return Evidence(
        evidence_id="E1",
        source_id="S1",
        country_key="ENGLAND",
        year=1975,
        role="musicologist",
        fragment="Synthetic test evidence",
    )


@pytest.fixture
def recording():
    return CatalogRecording(
        recording_id="R1",
        title="Test song",
        artist="Test artist",
        country_key="ENGLAND",
        release_year=1975,
        evidence_ids=["E1"],
    )


@pytest.fixture
def populated(
    repository,
    source,
    evidence,
    recording,
):
    repository.add_source(source)
    repository.add_evidence(evidence)
    repository.add_recording(recording)

    return repository


def test_source_roundtrip(repository, source):
    repository.add_source(source)

    assert repository.get_source("S1") == source


def test_unknown_source(repository):
    assert repository.get_source("UNKNOWN") is None


def test_duplicate_source(repository, source):
    repository.add_source(source)

    with pytest.raises(sqlite3.IntegrityError):
        repository.add_source(source)


def test_evidence_without_source(repository, evidence):
    with pytest.raises(sqlite3.IntegrityError):
        repository.add_evidence(evidence)


def test_recording_without_evidence(repository, recording):
    with pytest.raises(ValueError):
        repository.add_recording(recording)


def test_find_recording(populated, recording):
    request = EraRequest(
        country_key="ENGLAND",
        year=1975,
    )

    assert populated.find_recordings(request) == [recording]


def test_wrong_country(populated):
    request = EraRequest(
        country_key="US",
        year=1975,
    )

    assert populated.find_recordings(request) == []


def test_wrong_year(populated):
    request = EraRequest(
        country_key="ENGLAND",
        year=1976,
    )

    assert populated.find_recordings(request) == []


def test_find_evidence(populated, evidence):
    request = EraRequest(
        country_key="ENGLAND",
        year=1975,
    )

    assert populated.find_evidence(
        request,
        "musicologist",
    ) == [evidence]


def test_evidence_role_isolation(populated):
    request = EraRequest(
        country_key="ENGLAND",
        year=1975,
    )

    assert populated.find_evidence(
        request,
        "historian",
    ) == []


def test_incompatible_evidence(
    repository,
    source,
    evidence,
    recording,
):
    repository.add_source(source)
    repository.add_evidence(evidence)

    invalid = recording.model_copy(
        update={"release_year": 1976}
    )

    with pytest.raises(ValueError):
        repository.add_recording(invalid)


def test_persistence(populated, recording):
    restored = CatalogRepository(populated.db_path)

    request = EraRequest(
        country_key="ENGLAND",
        year=1975,
    )

    assert restored.find_recordings(request) == [recording]


def test_insecure_source_url():
    with pytest.raises(ValueError):
        CatalogSource(
            source_id="S2",
            title="Insecure source",
            url="http://example.org",
        )