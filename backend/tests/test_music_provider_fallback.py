from unittest.mock import Mock

import pytest

from backend.app.music.cache import MusicCache
from backend.app.music.models import (
    Track,
    Provider,
    PlaybackSource,
)
from backend.app.music.service import MusicService
from backend.app.music.providers.bandcamp import BandcampProvider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.exceptions import ProviderResponseError


class RutubeMock(Mock):
    """Мок RUTUBE с отдельным типом для кэширования."""


class YouTubeMock(Mock):
    """Мок YouTube с отдельным типом для кэширования."""


@pytest.fixture
def track():
    return Track(
        title="Группа крови",
        artist="Кино",
    )


@pytest.fixture
def service(tmp_path):
    """Создаёт изолированный сервис без сетевых запросов."""

    bandcamp = BandcampProvider()

    rutube = RutubeMock(spec=RutubeProvider)
    rutube.search.return_value = [
        PlaybackSource(
            provider=Provider.RUTUBE,
            external_id="rutube-test",
            title="Кино — Группа крови",
            embed_url="https://rutube.ru/play/embed/test/",
            source_url="https://rutube.ru/video/test/",
        )
    ]

    youtube = YouTubeMock(spec=YouTubeProvider)
    youtube.search.return_value = [
        PlaybackSource(
            provider=Provider.YOUTUBE,
            external_id="youtube-test",
            title="Кино — Группа крови",
            embed_url="https://www.youtube.com/embed/test",
            source_url="https://www.youtube.com/watch?v=test",
        )
    ]

    cache = MusicCache(
        db_path=str(tmp_path / "music_cache.db")
    )

    return MusicService(
        metadata_provider=Mock(),
        playback_providers=[bandcamp, rutube, youtube],
        cache=cache,
    )


def test_bandcamp_has_highest_priority(service, track):
    sources = service.search_playback(track)

    assert sources[0].provider == Provider.BANDCAMP
    service.playback_providers[1].search.assert_not_called()
    service.playback_providers[2].search.assert_not_called()


def test_exclude_bandcamp(service, track):
    sources = service.search_playback(
        track,
        excluded_providers={Provider.BANDCAMP},
    )

    assert sources[0].provider == Provider.RUTUBE


def test_exclude_bandcamp_and_rutube(service, track):
    sources = service.search_playback(
        track,
        excluded_providers={
            Provider.BANDCAMP,
            Provider.RUTUBE,
        },
    )

    assert sources[0].provider == Provider.YOUTUBE


def test_exclude_all_providers(service, track):
    sources = service.search_playback(
        track,
        excluded_providers={
            Provider.BANDCAMP,
            Provider.RUTUBE,
            Provider.YOUTUBE,
        },
    )

    assert sources == []


def test_exclusions_do_not_affect_next_request(service, track):
    service.search_playback(
        track,
        excluded_providers={Provider.BANDCAMP},
    )

    sources = service.search_playback(track)

    assert sources[0].provider == Provider.BANDCAMP


def test_excluded_cached_source_is_not_returned(service, track):
    first = service.search_playback(track)

    assert first[0].provider == Provider.BANDCAMP

    second = service.search_playback(
        track,
        excluded_providers={Provider.BANDCAMP},
    )

    assert second[0].provider == Provider.RUTUBE


def test_fallback_when_rutube_fails(service, track):
    service.playback_providers[1].search.side_effect = (
        ProviderResponseError("Test provider failure")
    )

    sources = service.search_playback(
        track,
        excluded_providers={Provider.BANDCAMP},
    )

    assert sources[0].provider == Provider.YOUTUBE