import re

import requests

from backend.app.music.models import (
    Track,
    PlaybackSource,
    Provider,
)
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)


class RutubeProvider(PlaybackProvider):
    """Адаптер поиска музыкальных записей на RUTUBE."""

    BASE_URL = "https://rutube.ru/api/search/video/"

    provider = Provider.RUTUBE

    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout

    def search(self, track: Track) -> list[PlaybackSource]:
        """Поиск кандидатов для воспроизведения."""

        params = {
            "query": f"{track.artist} {track.title}",
            "format": "json",
        }

        try:
            response = requests.get(
                self.BASE_URL,
                params=params,
                headers={
                    "User-Agent": "Melodia/1.0",
                    "Accept": "application/json",
                },
                timeout=self.timeout,
            )
        except requests.RequestException:
            raise ProviderUnavailableError(
                "RUTUBE connection failed"
            ) from None

        if response.status_code == 429:
            raise ProviderRateLimitError(
                "RUTUBE rate limit exceeded"
            )

        if response.status_code >= 500:
            raise ProviderUnavailableError(
                f"RUTUBE HTTP {response.status_code}"
            )

        if response.status_code != 200:
            raise ProviderResponseError(
                f"RUTUBE HTTP {response.status_code}"
            )

        try:
            results = []

            for item in response.json()["results"]:
                # Исключаем недоступные и платные записи.
                if any(item.get(flag) for flag in (
                    "is_paid",
                    "is_deleted",
                    "is_hidden",
                    "is_locked",
                    "is_adult",
                )):
                    continue

                results.append(self._parse_source(item))

                if len(results) == 5:
                    break

            return results

        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid RUTUBE response"
            ) from None

    @staticmethod
    def _parse_source(item: dict) -> PlaybackSource:
        """Преобразует ответ RUTUBE в PlaybackSource."""

        video_id = item["id"]

        # Проверяем идентификатор перед формированием URL.
        if not re.fullmatch(r"[a-f0-9]{32}", video_id):
            raise ValueError("Invalid RUTUBE video ID")

        return PlaybackSource(
            provider=Provider.RUTUBE,
            external_id=video_id,
            title=item["title"],
            embed_url=f"https://rutube.ru/play/embed/{video_id}/",
            source_url=f"https://rutube.ru/video/{video_id}/",
            duration_seconds=item.get("duration"),
            thumbnail_url=item.get("thumbnail_url"),
        )