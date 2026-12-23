from unittest.mock import Mock

import pytest
import requests

from backend.app.music.models import Track, Provider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.exceptions import (
    ProviderConfigurationError,
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)

GET_PATH = "backend.app.music.providers.youtube.requests.get"
TRACK = Track(title="Bohemian Rhapsody", artist="Queen")


@pytest.fixture
def provider():
    """Провайдер с фиктивным API-ключом."""
    return YouTubeProvider(api_key="fake-test-key")


def mock_response(monkeypatch, status=200, data=None):
    """Подменяет HTTP-запрос."""
    response = Mock(status_code=status)
    response.json.return_value = data
    get = Mock(return_value=response)
    monkeypatch.setattr(GET_PATH, get)
    return get


def test_successful_search(monkeypatch, provider):
    """Проверяем преобразование ответа в PlaybackSource."""
    get = mock_response(monkeypatch, data={
        "items": [{
            "id": {"videoId": "fJ9rUzIMcZQ"},
            "snippet": {
                "title": "Bohemian Rhapsody",
                "channelTitle": "Queen - Topic",
                "thumbnails": {
                    "high": {"url": "https://example.com/image.jpg"}
                },
            },
        }]
    })

    result = provider.search(TRACK)

    assert len(result) == 1
    assert result[0].provider == Provider.YOUTUBE
    assert result[0].external_id == "fJ9rUzIMcZQ"
    assert result[0].title == "Queen — Bohemian Rhapsody"
    assert result[0].embed_url == (
        "https://www.youtube.com/embed/fJ9rUzIMcZQ"
    )

    params = get.call_args.kwargs["params"]
    assert params["videoEmbeddable"] == "true"
    assert params["q"] == "Queen Bohemian Rhapsody"


def test_api_key_security(monkeypatch, provider):
    """Ключ передаётся в заголовке, а не в URL."""
    get = mock_response(monkeypatch, data={"items": []})

    provider.search(TRACK)

    kwargs = get.call_args.kwargs

    assert kwargs["headers"]["x-goog-api-key"] == "fake-test-key"
    assert "fake-test-key" not in str(kwargs["params"])
    assert "fake-test-key" not in get.call_args.args[0]
    assert kwargs["allow_redirects"] is False


def test_missing_api_key(monkeypatch):
    """Отсутствие ключа вызывает ошибку конфигурации."""
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.setattr(
        "backend.app.music.providers.youtube.load_dotenv",
        Mock(),
    )

    with pytest.raises(ProviderConfigurationError):
        YouTubeProvider()


def test_empty_search(monkeypatch, provider):
    """Поиск без результатов."""
    mock_response(monkeypatch, data={"items": []})

    assert provider.search(TRACK) == []


@pytest.mark.parametrize("status, error", [
    (400, ProviderResponseError),
    (403, ProviderConfigurationError),
    (429, ProviderRateLimitError),
    (500, ProviderUnavailableError),
    (502, ProviderUnavailableError),
    (503, ProviderUnavailableError),
    (504, ProviderUnavailableError),
])
def test_http_errors(monkeypatch, provider, status, error):
    """Проверяем обработку HTTP-ошибок."""
    mock_response(monkeypatch, status=status)

    with pytest.raises(error):
        provider.search(TRACK)


def test_quota_exceeded(monkeypatch, provider):
    """Исчерпание квоты не считается временной ошибкой."""
    mock_response(monkeypatch, status=403, data={
        "error": {
            "errors": [{"reason": "quotaExceeded"}]
        }
    })

    with pytest.raises(
        ProviderConfigurationError,
        match="quota exhausted",
    ):
        provider.search(TRACK)


@pytest.mark.parametrize("error", [
    requests.Timeout,
    requests.ConnectionError,
])
def test_network_errors(monkeypatch, provider, error):
    """Обработка сетевых ошибок."""
    monkeypatch.setattr(GET_PATH, Mock(side_effect=error))

    with pytest.raises(ProviderUnavailableError):
        provider.search(TRACK)


def test_invalid_response(monkeypatch, provider):
    """Некорректная структура ответа."""
    mock_response(monkeypatch, data={"unexpected": []})

    with pytest.raises(ProviderResponseError):
        provider.search(TRACK)


def test_invalid_json(monkeypatch, provider):
    """Некорректный JSON."""
    response = Mock(status_code=200)
    response.json.side_effect = ValueError()
    monkeypatch.setattr(GET_PATH, Mock(return_value=response))

    with pytest.raises(ProviderResponseError):
        provider.search(TRACK)
