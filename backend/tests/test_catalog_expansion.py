import json
from unittest.mock import Mock

import pytest
import requests

from backend.app.agents.contracts import EraRequest
from backend.app.catalog.curation import (
    HELD,
    SNAPSHOT,
    catalog_stats,
    discover_batch,
    import_reviewed,
    review_rows,
    reviewed_data,
    seed_builtin,
)
from backend.app.catalog.discovery import (
    DiscoveryPaused,
    MusicBrainzDiscovery,
)
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import SEED_DATA, seed_catalog


@pytest.fixture
def repository(tmp_path):
    return CatalogRepository(
        str(tmp_path / "catalog.db"),
        held_ids=tuple(HELD),
    )


@pytest.fixture
def row():
    return {
        "recording_id": "test-england-1984",
        "country_key": "ENGLAND",
        "year": 1984,
        "title": "Synthetic song",
        "artist": "Synthetic artist",
        "version": "original",
        "provenance": {
            "first_release": "1984",
            "origin_region": "GB-ENG",
        },
        "release": {
            "source_id": "synthetic-release",
            "title": "Synthetic release source",
            "url": "https://example.org/release",
        },
        "release_note": "Synthetic recording released in 1984.",
        "origin": {
            "source_id": "synthetic-origin",
            "title": "Synthetic artist origin",
            "url": "https://example.org/origin",
        },
        "origin_note": "Synthetic artist formed in England.",
    }


def test_packaged_catalog_is_repeatable_and_keeps_conflicting_legacy_recording_held(
    repository,
    tmp_path,
    monkeypatch,
):
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        requests.Session,
        "request",
        Mock(
            side_effect=AssertionError(
                "catalog seed must be offline"
            )
        ),
    )

    seed_builtin(repository)

    stats = catalog_stats(repository)
    rows = reviewed_data(SNAPSHOT)

    available_seed = [
        entry
        for entry in SEED_DATA
        if entry[0] not in HELD
    ]

    expected_ids = {
        row["recording_id"]
        for row in rows
    } | {
        entry[0]
        for entry in available_seed
    }

    assert len(rows) == 165
    assert len(available_seed) == 3

    assert (
        stats["validated"]
        == len(rows) + len(available_seed)
        == 168
    )

    assert stats["filled_eras"] == 123
    assert stats["total_eras"] == 123
    assert stats["held"] == HELD

    actual_ids = {
        recording.recording_id
        for era in repository.list_recorded_eras()
        for recording in repository.find_recordings(era)
    }

    assert actual_ids == expected_ids
    assert actual_ids.isdisjoint(HELD)

    for decades in stats["verified_playback_by_decade"].values():
        assert decades[1980]
        assert decades[2000]

    updated = CatalogRepository(
        tmp_path / "previous.db",
        held_ids=tuple(HELD),
    )

    seed_catalog(CatalogRepository(updated.db_path))

    seed_builtin(updated)
    seed_builtin(updated)

    assert catalog_stats(updated) == stats

    updated_ids = {
        recording.recording_id
        for era in updated.list_recorded_eras()
        for recording in updated.find_recordings(era)
    }

    assert updated_ids == expected_ids

    assert stats["filled_eras"] == sum(
        stats["by_count"].values()
    )

    assert all(
        data["filled"] == 41
        and data["missing"] == []
        for data in stats["by_country"].values()
    )

    records = repository.find_recordings(
        EraRequest(country_key="RU", year=1988)
    )

    assert [
        record.recording_id
        for record in records
    ] == ["go-vse-idet-po-planu"]

    assert [
        record.recording_id
        for record in repository.find_recordings(
            EraRequest(country_key="RU", year=1982)
        )
    ] == [
        "kino-1982-sunny-days",
        "kino-1982-vosmiklassnitsa",
        "kino-1982-elektrichka",
    ]


@pytest.mark.parametrize("changes", [
    {"country_key": "GB"},
    {"year": 1979},
    {"year": 2021},
    {"version": "remaster"},
    {"title": ""},
    {"release": None},
])
def test_rejects_bad_recordings(row, changes):
    accepted, rejected, pending = review_rows(
        [{**row, **changes}],
        None,
    )

    assert not accepted and not pending
    assert rejected[0]["reason"] == "invalid_recording"


@pytest.mark.parametrize("changes", [
    {"first_release": "1985"},
    {"first_release": "1984-02-31"},
    {"origin_region": "US"},
    {"origin_region": "GB"},
    {"first_performance": "1985-01-01"},
])
def test_rejects_wrong_release_and_artist_origin(row, changes):
    row["provenance"].update(changes)

    assert (
        review_rows([row], None)[1][0]["reason"]
        == "invalid_recording"
    )


def test_conflicts_and_duplicates_use_separate_review_outcomes(row):
    duplicate = {
        **row,
        "recording_id": "some-other-id",
        "title": " Synthetic song! ",
    }

    conflicting = {
        **row,
        "recording_id": "date-conflict",
        "conflicting_sources": [row["release"]],
    }

    accepted, rejected, pending = review_rows(
        [row, duplicate, conflicting],
        None,
    )

    assert len(accepted) == 1

    assert rejected == [{
        "row": 2,
        "reason": "duplicate",
        "recording_id": "some-other-id",
    }]

    assert pending[0]["recording_id"] == "date-conflict"
    assert pending[0]["sources"] == [row["release"]["url"]]


def test_review_dry_run_and_reimport(tmp_path, repository, row):
    path = tmp_path / "reviewed.json"

    path.write_text(
        json.dumps([row]),
        encoding="utf-8",
    )

    assert import_reviewed(
        path,
        repository,
        dry_run=True,
    )["accepted"] == 1

    assert repository.list_recorded_eras() == []

    assert import_reviewed(path, repository)["accepted"] == 1
    assert import_reviewed(path, repository)["accepted"] == 1

    era, = repository.list_recorded_eras()
    recording, = repository.find_recordings(era)

    assert recording.approved_playback == []
    assert recording.provenance.origin_region == "GB-ENG"

    assert repository.find_recordings(
        EraRequest(country_key="ENGLAND", year=1985)
    ) == []


def test_seed_conflict_rolls_back_whole_batch(tmp_path, repository, row):
    path = tmp_path / "reviewed.json"

    path.write_text(
        json.dumps([row]),
        encoding="utf-8",
    )

    import_reviewed(path, repository)

    additional = {
        **row,
        "recording_id": "test-us-1984",
        "country_key": "US",
        "title": "Another synthetic song",
        "artist": "Another synthetic artist",
        "provenance": {
            "first_release": "1984",
            "origin_region": "US",
        },
        "release": {
            "source_id": "additional-release",
            "title": "Additional release source",
            "url": "https://example.org/additional-release",
        },
        "release_note": "Another synthetic recording released in 1984.",
        "origin": {
            "source_id": "additional-origin",
            "title": "Additional origin source",
            "url": "https://example.org/additional-origin",
        },
        "origin_note": "Synthetic artist formed in the United States.",
    }

    path.write_text(
        json.dumps([
            additional,
            {
                **row,
                "release_note": "Conflicting metadata",
            },
        ]),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="conflict"):
        import_reviewed(path, repository)

    assert repository.find_recordings(
        EraRequest(country_key="US", year=1984)
    ) == []

    assert repository.get_source(
        additional["recording_id"] + "-S1"
    ) is None


def test_refresh_playback_preserves_validated_recording_and_evidence(
    tmp_path,
    repository,
    row,
):
    path = tmp_path / "reviewed.json"

    path.write_text(
        json.dumps([row]),
        encoding="utf-8",
    )

    import_reviewed(path, repository)

    era, = repository.list_recorded_eras()
    before, = repository.find_recordings(era)

    row["playback"] = [{
        "provider": "youtube",
        "embed_url": "https://www.youtube.com/embed/example",
        "source_url": "https://www.youtube.com/watch?v=example",
    }]

    path.write_text(
        json.dumps([row]),
        encoding="utf-8",
    )

    import_reviewed(
        path,
        repository,
        refresh_playback=True,
    )

    after, = repository.find_recordings(era)

    assert after.approved_playback

    assert (
        before.model_dump(exclude={"approved_playback"})
        == after.model_dump(exclude={"approved_playback"})
    )

    row["release_note"] = "Changed evidence"

    path.write_text(
        json.dumps([row]),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="conflict"):
        import_reviewed(
            path,
            repository,
            refresh_playback=True,
        )


def response(status, data=None, retry_after=None):
    result = Mock(
        status_code=status,
        ok=status < 400,
        headers=(
            {"Retry-After": retry_after}
            if retry_after
            else {}
        ),
    )

    result.json.return_value = data

    return result


def test_discovery_retries_caches_and_rejects_wrong_first_release(repository):
    session = Mock()

    session.get.side_effect = [
        requests.Timeout(),
        response(429, retry_after="3"),
        response(200, {
            "recordings": [
                {
                    "id": "candidate-a",
                    "title": "A",
                    "first-release-date": "1984",
                },
                {
                    "id": "candidate-b",
                    "title": "B",
                    "first-release-date": "1985",
                },
                {
                    "id": "candidate-b",
                    "title": "B",
                    "first-release-date": "1985",
                },
            ],
        }),
    ]

    pause = Mock()

    source = MusicBrainzDiscovery(
        repository,
        session=session,
        pause=pause,
        clock=lambda: 0,
    )

    era = EraRequest(
        country_key="ENGLAND",
        year=1984,
    )

    candidates = source.discover(era)

    assert [
        item["status"]
        for item in candidates
    ] == ["needs_review", "rejected"]

    assert source.discover(era) == candidates
    assert session.get.call_count == 3

    assert any(
        call.args == (3,)
        for call in pause.call_args_list
    )


def test_discovery_quota_stops_without_waiting_past_budget(repository):
    session = Mock()

    session.get.return_value = response(
        429,
        retry_after="120",
    )

    source = MusicBrainzDiscovery(
        repository,
        session=session,
        pause=Mock(),
    )

    with pytest.raises(DiscoveryPaused, match="http_429"):
        source.discover(
            EraRequest(country_key="US", year=1984)
        )

    assert session.get.call_count == 1


@pytest.mark.parametrize(
    ("subdivision", "expected"),
    [
        ("GB-ENG", "needs_review"),
        ("GB-SCT", "rejected"),
    ],
)
def test_targeted_discovery_resolves_birth_or_formation_area(
    repository,
    subdivision,
    expected,
):
    session = Mock()

    session.get.side_effect = [
        response(200, {
            "recordings": [{
                "id": "candidate-a",
                "title": "Synthetic song",
                "first-release-date": "1984",
                "artist-credit": [{
                    "name": "Synthetic artist",
                    "artist": {"id": "artist-id"},
                }],
            }],
        }),
        response(200, {
            "begin-area": {"id": "city-id"},
            "area": {"iso-3166-1-codes": ["GB"]},
        }),
        response(200, {
            "relations": [{
                "type": "part of",
                "direction": "backward",
                "area": {"id": "region-id"},
            }],
        }),
        response(200, {
            "iso-3166-2-codes": [subdivision],
        }),
    ]

    source = MusicBrainzDiscovery(
        repository,
        session=session,
        pause=Mock(),
    )

    era = EraRequest(
        country_key="ENGLAND",
        year=1984,
    )

    candidate, = source.discover(
        era,
        title="Synthetic song",
        artist="Synthetic artist",
    )

    assert candidate["origin_region"] == subdivision
    assert candidate["status"] == expected


def test_uk_country_code_alone_is_not_english_origin(repository):
    session = Mock()

    session.get.return_value = response(200, {
        "begin-area": {
            "iso-3166-1-codes": ["GB"],
        },
    })

    source = MusicBrainzDiscovery(
        repository,
        session=session,
        pause=Mock(),
    )

    assert source.origin_region("artist-id") is None


def test_batch_resume_retries_only_the_unfinished_era(tmp_path):
    checkpoint = tmp_path / "progress.json"

    jobs = [
        EraRequest(country_key="US", year=year)
        for year in (1984, 1985, 1986)
    ]

    source = Mock()

    source.discover.side_effect = [
        [{"status": "needs_review"}],
        DiscoveryPaused("http_429"),
    ]

    first = discover_batch(
        source,
        jobs,
        checkpoint,
        limit=3,
    )

    assert first["paused"] == "http_429"
    assert first["checkpoints"] == 1

    source.reset_mock(side_effect=True)
    source.discover.return_value = []

    second = discover_batch(
        source,
        jobs,
        checkpoint,
        limit=3,
    )

    assert second["paused"] is None
    assert second["checkpoints"] == 3

    assert [
        call.args[0]
        for call in source.discover.call_args_list
    ] == jobs[1:]

    assert second["candidates"] == {
        "needs_review": 1,
    }