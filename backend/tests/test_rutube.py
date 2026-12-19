from unittest.mock import Mock

import pytest
import requests

from backend.app.music.models import Track, Provider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)

GET_PATH = "backend.app.music.providers.rutube.requests.get"
TRACK = Track(title="Bohemian Rhapsody", artist="Queen")
VIDEO_ID = "5041d7a5abf4aba2f631e2eca558d432"


def make_video(**kwargs):
    """Создаёт тестовую видеозапись."""
    return {
        "id": VIDEO_ID,
        "title": "Queen - Bohemian Rhapsody",
        "duration": 367,
        **kwargs,
    }


def mock_response(monkeypatch, status=200, data=None):
    """Подменяет запрос к RUTUBE."""
    response = Mock(status_code=status)
    response.json.return_value = data
    get = Mock(return_value=response)
    monkeypatch.setattr(GET_PATH, get)
    return get


def test_successful_search(monkeypatch):
    """Проверяем преобразование ответа API."""
    mock_response(monkeypatch, data={
        "results": [make_video()]
    })

    result = RutubeProvider().search(TRACK)

    assert len(result) == 1
    assert result[0].provider == Provider.RUTUBE
    assert result[0].external_id == VIDEO_ID
    assert result[0].duration_seconds == 367
    assert result[0].embed_url == (
        f"https://rutube.ru/play/embed/{VIDEO_ID}/"
    )


def test_empty_search(monkeypatch):
    """Пустой результат поиска."""
    mock_response(monkeypatch, data={"results": []})

    assert RutubeProvider().search(TRACK) == []


@pytest.mark.parametrize("flag", [
    "is_paid",
    "is_deleted",
    "is_hidden",
    "is_locked",
    "is_adult",
])
def test_unavailable_video(monkeypatch, flag):
    """Недоступные записи исключаются."""
    mock_response(monkeypatch, data={
        "results": [make_video(**{flag: True})]
    })

    assert RutubeProvider().search(TRACK) == []


def test_result_limit(monkeypatch):
    """Возвращается не более пяти записей."""
    mock_response(monkeypatch, data={
        "results": [
            make_video(id=f"{i:032x}")
            for i in range(10)
        ]
    })

    assert len(RutubeProvider().search(TRACK)) == 5


@pytest.mark.parametrize("status, error", [
    (400, ProviderResponseError),
    (403, ProviderResponseError),
    (429, ProviderRateLimitError),
    (500, ProviderUnavailableError),
    (502, ProviderUnavailableError),
    (503, ProviderUnavailableError),
    (504, ProviderUnavailableError),
])
def test_http_errors(monkeypatch, status, error):
    """Обработка HTTP-ошибок."""
    mock_response(monkeypatch, status=status)

    with pytest.raises(error):
        RutubeProvider().search(TRACK)


@pytest.mark.parametrize("error", [
    requests.Timeout,
    requests.ConnectionError,
])
def test_network_errors(monkeypatch, error):
    """Обработка сетевых ошибок."""
    monkeypatch.setattr(GET_PATH, Mock(side_effect=error))

    with pytest.raises(ProviderUnavailableError):
        RutubeProvider().search(TRACK)


def test_invalid_response(monkeypatch):
    """Некорректная структура ответа."""
    mock_response(monkeypatch, data={"unexpected": []})

    with pytest.raises(ProviderResponseError):
        RutubeProvider().search(TRACK)


def test_invalid_video_id(monkeypatch):
    """Некорректный ID не используется для создания URL."""
    mock_response(monkeypatch, data={
        "results": [make_video(id="invalid-id")]
    })

    with pytest.raises(ProviderResponseError):
        RutubeProvider().search(TRACK)


def test_invalid_json(monkeypatch):
    """Обработка невалидного JSON."""
    response = Mock(status_code=200)
    response.json.side_effect = ValueError()
    monkeypatch.setattr(GET_PATH, Mock(return_value=response))

    with pytest.raises(ProviderResponseError):
        RutubeProvider().search(TRACK)