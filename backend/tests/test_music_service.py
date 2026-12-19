from unittest.mock import Mock

import pytest

from backend.app.music.models import (
    Track, PlaybackSource, Provider,
)
from backend.app.music.service import MusicService
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderResponseError,
    ProviderConfigurationError,
    ProviderRateLimitError,
)


TRACK = Track(
    title="Bohemian Rhapsody",
    artist="Queen",
)

SOURCE = PlaybackSource(
    provider=Provider.YOUTUBE,
    external_id="fJ9rUzIMcZQ",
    title="Queen - Bohemian Rhapsody",
    embed_url="https://www.youtube.com/embed/fJ9rUzIMcZQ",
    source_url="https://www.youtube.com/watch?v=fJ9rUzIMcZQ",
)


@pytest.fixture(autouse=True)
def disable_sleep(monkeypatch):
    """Исключаем реальные задержки Retry."""
    monkeypatch.setattr(
        "backend.app.music.resilience.time.sleep",
        Mock(),
    )


@pytest.fixture
def providers():
    """Создаём независимые моки провайдеров."""
    metadata = Mock()
    primary = Mock()
    fallback = Mock()

    metadata.search.return_value = [TRACK]
    primary.search.return_value = [SOURCE]
    fallback.search.return_value = [SOURCE]

    return metadata, primary, fallback


def test_metadata_success(providers):
    metadata, primary, fallback = providers
    service = MusicService(metadata, [primary, fallback])

    assert service.search_tracks(
        TRACK.title, TRACK.artist
    ) == [TRACK]


def test_metadata_empty(providers):
    metadata, primary, fallback = providers
    metadata.search.return_value = []

    service = MusicService(metadata, [primary, fallback])

    assert service.search_tracks(
        TRACK.title, TRACK.artist
    ) == [TRACK]


def test_metadata_unavailable(providers):
    metadata, primary, fallback = providers
    metadata.search.side_effect = ProviderUnavailableError

    service = MusicService(metadata, [primary, fallback])

    assert service.search_tracks(
        TRACK.title, TRACK.artist
    ) == [TRACK]

    assert metadata.search.call_count == 2


@pytest.mark.parametrize("title, artist", [
    ("", "Queen"),
    ("Bohemian Rhapsody", ""),
    ("   ", "Queen"),
])
def test_invalid_input(providers, title, artist):
    metadata, primary, fallback = providers
    service = MusicService(metadata, [primary, fallback])

    with pytest.raises(ValueError):
        service.search_tracks(title, artist)

    metadata.search.assert_not_called()


def test_primary_success(providers):
    metadata, primary, fallback = providers
    service = MusicService(metadata, [primary, fallback])

    assert service.search_playback(TRACK) == [SOURCE]

    primary.search.assert_called_once_with(TRACK)
    fallback.search.assert_not_called()


def test_fallback_on_empty_result(providers):
    metadata, primary, fallback = providers
    primary.search.return_value = []

    service = MusicService(metadata, [primary, fallback])

    assert service.search_playback(TRACK) == [SOURCE]
    fallback.search.assert_called_once_with(TRACK)


@pytest.mark.parametrize("error, attempts", [
    (ProviderUnavailableError, 2),
    (ProviderRateLimitError, 2),
    (ProviderResponseError, 1),
    (ProviderConfigurationError, 1),
])
def test_fallback_on_error(providers, error, attempts):
    metadata, primary, fallback = providers
    primary.search.side_effect = error

    service = MusicService(metadata, [primary, fallback])

    assert service.search_playback(TRACK) == [SOURCE]
    assert primary.search.call_count == attempts
    fallback.search.assert_called_once_with(TRACK)


def test_retry_success(providers):
    metadata, primary, fallback = providers

    primary.search.side_effect = [
        ProviderUnavailableError(),
        [SOURCE],
    ]

    service = MusicService(metadata, [primary, fallback])

    assert service.search_playback(TRACK) == [SOURCE]
    assert primary.search.call_count == 2
    fallback.search.assert_not_called()


def test_all_providers_unavailable(providers):
    metadata, primary, fallback = providers

    primary.search.side_effect = ProviderUnavailableError
    fallback.search.side_effect = ProviderUnavailableError

    service = MusicService(metadata, [primary, fallback])

    assert service.search_playback(TRACK) == []


def test_circuit_breaker_isolation(providers):
    metadata, primary, fallback = providers
    primary.search.side_effect = ProviderUnavailableError

    service = MusicService(metadata, [primary, fallback])

    # Три неудачные операции открывают Circuit Breaker.
    for _ in range(3):
        assert service.search_playback(TRACK) == [SOURCE]

    assert primary.search.call_count == 6

    # Четвёртый запрос сразу переходит к резервному провайдеру.
    assert service.search_playback(TRACK) == [SOURCE]

    assert primary.search.call_count == 6
    assert fallback.search.call_count == 4


def test_no_playback_providers(providers):
    metadata, _, _ = providers
    service = MusicService(metadata, [])

    assert service.search_playback(TRACK) == []