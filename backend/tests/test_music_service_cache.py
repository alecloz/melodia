from unittest.mock import Mock

import pytest

from backend.app.music.cache import MusicCache
from backend.app.music.models import (
    Track, PlaybackSource, Provider,
)
from backend.app.music.service import MusicService
from backend.app.music.exceptions import (
    ProviderUnavailableError,
)


TRACK = Track(
    title="Bohemian Rhapsody",
    artist="Queen",
    release_year=1975,
)

SOURCE = PlaybackSource(
    provider=Provider.YOUTUBE,
    external_id="fJ9rUzIMcZQ",
    title="Queen - Bohemian Rhapsody",
    embed_url="https://www.youtube.com/embed/fJ9rUzIMcZQ",
    source_url="https://www.youtube.com/watch?v=fJ9rUzIMcZQ",
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Подготавливаем изолированный кэш и провайдеры."""
    monkeypatch.setattr(
        "backend.app.music.resilience.time.sleep",
        Mock(),
    )

    cache = MusicCache(
        str(tmp_path / "cache.db"),
        ttl=60,
    )

    metadata = Mock()
    playback = Mock()

    metadata.search.return_value = [TRACK]
    playback.search.return_value = [SOURCE]

    service = MusicService(
        metadata, [playback], cache
    )

    return service, metadata, playback, cache


def test_metadata_cache_hit(setup):
    """Повторный поиск не вызывает внешний API."""
    service, metadata, _, _ = setup

    for _ in range(2):
        assert service.search_tracks(
            TRACK.title, TRACK.artist
        ) == [TRACK]

    metadata.search.assert_called_once()


def test_playback_cache_hit(setup):
    """Источники воспроизведения берутся из кэша."""
    service, _, playback, _ = setup

    assert service.search_playback(TRACK) == [SOURCE]
    assert service.search_playback(TRACK) == [SOURCE]

    playback.search.assert_called_once()


def test_cache_normalization(setup):
    """Регистр и пробелы не создают дубликаты ключей."""
    service, metadata, _, _ = setup

    service.search_tracks(TRACK.title, TRACK.artist)
    service.search_tracks(
        " bohemian rhapsody ", " QUEEN "
    )

    metadata.search.assert_called_once()


def test_cache_expiration(setup, monkeypatch):
    """После истечения TTL снова вызывается API."""
    service, _, playback, _ = setup

    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1000,
    )

    service.search_playback(TRACK)

    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1060,
    )

    service.search_playback(TRACK)

    assert playback.search.call_count == 2


def test_empty_result_not_cached(setup):
    """Пустые результаты не сохраняются."""
    service, _, playback, _ = setup

    playback.search.return_value = []

    assert service.search_playback(TRACK) == []
    assert service.search_playback(TRACK) == []

    assert playback.search.call_count == 2


def test_failed_metadata_not_cached(setup):
    """Неподтверждённые метаданные не кэшируются."""
    service, metadata, _, _ = setup

    metadata.search.side_effect = ProviderUnavailableError

    service.search_tracks(TRACK.title, TRACK.artist)

    metadata.search.side_effect = None

    assert service.search_tracks(
        TRACK.title, TRACK.artist
    ) == [TRACK]

    assert metadata.search.call_count == 3


def test_cache_read_failure(setup, monkeypatch):
    """Ошибка чтения кэша не блокирует поиск."""
    import sqlite3

    service, _, playback, cache = setup

    monkeypatch.setattr(
        cache, "get",
        Mock(side_effect=sqlite3.OperationalError),
    )

    assert service.search_playback(TRACK) == [SOURCE]

    playback.search.assert_called_once()


def test_cache_write_failure(setup, monkeypatch):
    """Ошибка записи не мешает вернуть результат."""
    import sqlite3

    service, _, _, cache = setup

    monkeypatch.setattr(
        cache, "set",
        Mock(side_effect=sqlite3.OperationalError),
    )

    assert service.search_playback(TRACK) == [SOURCE]


def test_cache_persistence(setup):
    """Новый экземпляр сервиса использует старый кэш."""
    service, metadata, playback, cache = setup

    service.search_playback(TRACK)

    new_service = MusicService(
        metadata, [playback], cache
    )

    assert new_service.search_playback(TRACK) == [SOURCE]

    playback.search.assert_called_once()