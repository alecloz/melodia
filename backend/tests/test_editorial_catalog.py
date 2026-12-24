import json

from backend.app.agents.contracts import EraRequest
from backend.app.catalog.curation import HELD, seed_builtin
from backend.app.catalog.editorial import SNAPSHOT, seed_editorial
from backend.app.catalog.playback_audit import discover, matrix
from backend.app.catalog.repository import CatalogRepository
from backend.app.music.models import PlaybackSource, Provider


def test_editorial_overlay_is_complete_and_idempotent(tmp_path):
    repository = CatalogRepository(str(tmp_path / "catalog.db"), held_ids=tuple(HELD))
    seed_builtin(repository)
    historical_eras = [era for era in repository.list_recorded_eras() if era.year < 1980]
    historical = [repository.find_recordings(era) for era in historical_eras]
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    seed_editorial(repository)
    first = matrix(repository)
    seed_editorial(repository)
    assert matrix(repository) == first
    assert len(first["positions"]) == 369
    assert len({(row["country"], row["year"]) for row in first["positions"]}) == 123
    assert len({row["recording_id"] for row in first["positions"]}) == 369
    assert [repository.find_recordings(era) for era in historical_eras] == historical
    for country, eras in snapshot.items():
        for year, tracks in eras.items():
            records = repository.find_recordings(EraRequest(country_key=country, year=int(year)))
            assert [[record.artist, record.title] for record in records] == tracks
            assert all(record.popularity_year == int(year) for record in records)


def test_browser_failure_is_distinct_from_provider_embed_eligibility(tmp_path):
    from backend.app.catalog.repository import ApprovedPlayback

    repository = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_editorial(repository)
    item = repository.find_recordings(EraRequest(country_key="US", year=1980))[0]
    source = ApprovedPlayback(provider="youtube", embed_url="https://www.youtube.com/embed/testVideo01",
                              source_url="https://www.youtube.com/watch?v=testVideo01")
    repository.save_playback_check(item.recording_id, [source])
    observation = dict(recording_id=item.recording_id, embed_url=str(source.embed_url), status="failed", error=150)
    repository.save_playback_observations([observation], "test browser")
    seed_editorial(repository)
    row = next(row for row in matrix(repository)["positions"] if row["recording_id"] == item.recording_id)
    assert row["playback"] == "failed"
    assert row["browser"][0]["error"] == 150


def test_provider_search_resumes_without_replacing_saved_sources(tmp_path, monkeypatch):
    repository = CatalogRepository(str(tmp_path / "catalog.db"))
    seed_editorial(repository)
    calls = []

    class YouTube:
        def search(self, track, *, region, limit):
            calls.append((track.artist, region, limit))
            return [PlaybackSource(
                provider=Provider.YOUTUBE, external_id="testVideo01", title=f"{track.artist} — {track.title}",
                embed_url="https://www.youtube.com/embed/testVideo01",
                source_url="https://www.youtube.com/watch?v=testVideo01",
            )]

        def embeddable_ids(self, sources, region):
            return {"testVideo01"}

    monkeypatch.setenv("PLAYBACK_YOUTUBE_ENABLED", "true")
    monkeypatch.setattr("backend.app.catalog.playback_audit.YouTubeProvider", YouTube)
    monkeypatch.setattr("backend.app.catalog.playback_audit.time.sleep", lambda _: None)
    for _ in range(2):
        state = matrix(repository)
        assert discover(repository, state["positions"], {"youtube": 1, "rutube": 0, "bandcamp": 0}, None, {}) == {
            "youtube": 1,
        }
    state = matrix(repository)
    assert len({artist for artist, _, _ in calls}) == 2
    assert all(region is None and limit == 10 for _, region, limit in calls)
    assert state["online_search"] == {"processed": 2, "remaining": 367, "without_sources": 367}
    assert sum(row["embeddable"] == 1 for row in state["positions"]) == 2
    assert all(row["playback"] == "unverified" for row in state["positions"])
