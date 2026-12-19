from unittest.mock import Mock

import pytest

from backend.app.music.cache import MusicCache
from backend.app.music.models import (
    Track, PlaybackSource, Provider,
)
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.service import MusicService


TRACK = Track(
    title="Bohemian Rhapsody",
    artist="Queen",
    duration_seconds=355,
)


def make_source(title, duration=355):
    return PlaybackSource(
        provider=Provider.YOUTUBE,
        external_id="test",
        title=title,
        embed_url="https://www.youtube.com/embed/test",
        source_url="https://www.youtube.com/watch?v=test",
        duration_seconds=duration,
    )


ORIGINAL = make_source(
    "Queen - Bohemian Rhapsody Official Video"
)

STANDARD = make_source(
    "Queen - Bohemian Rhapsody"
)

COVER = make_source(
    "Queen - Bohemian Rhapsody Cover"
)

UNRELATED = make_source("Random video")

MOVIE = make_source(
    "Queen - Bohemian Rhapsody", 7200
)


class PrimaryProvider(PlaybackProvider):
    search = Mock()


class FallbackProvider(PlaybackProvider):
    search = Mock()


@pytest.fixture
def setup(tmp_path):
    primary = PrimaryProvider()
    fallback = FallbackProvider()

    primary.search = Mock(return_value=[ORIGINAL])
    fallback.search = Mock(return_value=[ORIGINAL])

    cache = MusicCache(str(tmp_path / "cache.db"))

    service = MusicService(
        Mock(), [primary, fallback], cache
    )

    return service, primary, fallback


def test_ranking_order(setup):
    service, primary, fallback = setup

    primary.search.return_value = [
        STANDARD, ORIGINAL
    ]

    assert service.search_playback(TRACK) == [
        ORIGINAL, STANDARD
    ]

    fallback.search.assert_not_called()


def test_filter_irrelevant_sources(setup):
    service, primary, fallback = setup

    primary.search.return_value = [
        COVER, UNRELATED, MOVIE, ORIGINAL
    ]

    assert service.search_playback(TRACK) == [ORIGINAL]

    fallback.search.assert_not_called()


def test_fallback_on_irrelevant_sources(setup):
    service, primary, fallback = setup

    primary.search.return_value = [COVER, UNRELATED]

    assert service.search_playback(TRACK) == [ORIGINAL]

    fallback.search.assert_called_once_with(TRACK)


def test_all_sources_irrelevant(setup):
    service, primary, fallback = setup

    primary.search.return_value = [COVER]
    fallback.search.return_value = [UNRELATED]

    assert service.search_playback(TRACK) == []


def test_cached_sources_are_ranked(setup):
    service, primary, fallback = setup

    primary.search.return_value = [
        STANDARD, COVER, ORIGINAL
    ]

    expected = [ORIGINAL, STANDARD]

    assert service.search_playback(TRACK) == expected
    assert service.search_playback(TRACK) == expected

    primary.search.assert_called_once()
    fallback.search.assert_not_called()


def test_provider_priority_preserved(setup):
    service, primary, fallback = setup

    primary.search.return_value = [STANDARD]
    fallback.search.return_value = [ORIGINAL]

    assert service.search_playback(TRACK) == [STANDARD]

    fallback.search.assert_not_called()


def test_minimum_score_boundary(setup):
    service, primary, _ = setup

    source = make_source(
        "Queen - Bohemian Rhapsody",
        duration=None,
    )

    primary.search.return_value = [source]

    # Ровно 80 баллов — запись допускается.
    assert service.search_playback(TRACK) == [source]