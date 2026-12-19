from unittest.mock import Mock

import pytest
import requests

from backend.app.music.providers.musicbrainz import MusicBrainzProvider
from backend.app.music.models import Track
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)

GET_PATH = "backend.app.music.providers.musicbrainz.requests.get"


def mock_response(monkeypatch, status=200, data=None):
    """Подменяет HTTP-запрос и возвращает управляемый ответ."""
    response = Mock(status_code=status)
    response.json.return_value = data
    get = Mock(return_value=response)
    monkeypatch.setattr(GET_PATH, get)
    return get


def test_successful_search(monkeypatch):
    """Проверяем преобразование ответа API в Track."""
    get = mock_response(monkeypatch, data={
        "recordings": [{
            "id": "test-id",
            "title": "Bohemian Rhapsody",
            "artist-credit": [{"name": "Queen"}],
            "first-release-date": "1975-10-31",
            "length": 354000,
        }]
    })

    result = MusicBrainzProvider().search(
        "Bohemian Rhapsody", "Queen"
    )

    assert result == [Track(
        title="Bohemian Rhapsody",
        artist="Queen",
        release_year=1975,
        duration_seconds=354,
        musicbrainz_id="test-id",
    )]

    params = get.call_args.kwargs["params"]
    assert params["query"] == (
        'recording:"Bohemian Rhapsody" AND artist:"Queen"'
    )


def test_empty_search(monkeypatch):
    """Композиция не найдена."""
    mock_response(monkeypatch, data={"recordings": []})

    assert MusicBrainzProvider().search("Unknown", "Unknown") == []


def test_missing_optional_fields(monkeypatch):
    """Отсутствие необязательных метаданных допустимо."""
    mock_response(monkeypatch, data={
        "recordings": [{
            "id": "test-id",
            "title": "Song",
            "artist-credit": [{"name": "Artist"}],
        }]
    })

    track = MusicBrainzProvider().search("Song", "Artist")[0]

    assert track.release_year is None
    assert track.duration_seconds is None


@pytest.mark.parametrize("status, error", [
    (429, ProviderRateLimitError),
    (500, ProviderUnavailableError),
    (502, ProviderUnavailableError),
    (503, ProviderUnavailableError),
    (504, ProviderUnavailableError),
    (400, ProviderResponseError),
    (403, ProviderResponseError),
])
def test_http_errors(monkeypatch, status, error):
    """Проверяем преобразование HTTP-ошибок."""
    mock_response(monkeypatch, status=status)

    with pytest.raises(error):
        MusicBrainzProvider().search("Song", "Artist")


@pytest.mark.parametrize("error", [
    requests.Timeout,
    requests.ConnectionError,
])
def test_network_errors(monkeypatch, error):
    """Проверяем обработку сетевых ошибок."""
    monkeypatch.setattr(GET_PATH, Mock(side_effect=error))

    with pytest.raises(ProviderUnavailableError):
        MusicBrainzProvider().search("Song", "Artist")


def test_invalid_response(monkeypatch):
    """Ответ API не соответствует ожидаемой структуре."""
    mock_response(monkeypatch, data={"unexpected": []})

    with pytest.raises(ProviderResponseError):
        MusicBrainzProvider().search("Song", "Artist")


def test_invalid_json(monkeypatch):
    """API возвращает невалидный JSON."""
    response = Mock(status_code=200)
    response.json.side_effect = ValueError()
    monkeypatch.setattr(GET_PATH, Mock(return_value=response))

    with pytest.raises(ProviderResponseError):
        MusicBrainzProvider().search("Song", "Artist")