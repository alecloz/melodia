import os

import requests
from dotenv import load_dotenv

from backend.app.music.models import (
    Track,
    PlaybackSource,
    Provider,
)
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.exceptions import (
    ProviderConfigurationError,
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)


class YouTubeProvider(PlaybackProvider):
    """Адаптер поиска музыкальных записей на YouTube."""

    BASE_URL = "https://www.googleapis.com/youtube/v3/search"

    provider = Provider.YOUTUBE

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 5.0,
    ):
        load_dotenv()

        self.api_key = api_key or os.getenv("YOUTUBE_API_KEY")
        self.timeout = timeout

        if not self.api_key:
            raise ProviderConfigurationError(
                "YouTube API key is missing"
            )

    def search(self, track: Track) -> list[PlaybackSource]:
        """Поиск кандидатов для воспроизведения."""

        params = {
            "part": "snippet",
            "q": f"{track.artist} {track.title} official",
            "type": "video",
            "videoEmbeddable": "true",
            "maxResults": 5,
        }

        try:
            response = requests.get(
                self.BASE_URL,
                params=params,
                headers={"x-goog-api-key": self.api_key},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise ProviderUnavailableError(
                "YouTube connection failed"
            ) from None

        if response.status_code == 429:
            raise ProviderRateLimitError(
                "YouTube rate limit exceeded"
            )

        if response.status_code >= 500:
            raise ProviderUnavailableError(
                f"YouTube HTTP {response.status_code}"
            )

        if response.status_code == 403:
            try:
                errors = response.json()["error"]["errors"]
                reasons = {item["reason"] for item in errors}
            except (ValueError, KeyError, TypeError):
                reasons = set()

            if reasons & {"quotaExceeded", "dailyLimitExceeded"}:
                raise ProviderConfigurationError(
                    "YouTube API quota exhausted"
                )

            raise ProviderConfigurationError(
                "YouTube API access denied"
            )

        if response.status_code != 200:
            raise ProviderResponseError(
                f"YouTube HTTP {response.status_code}"
            )

        try:
            return [
                self._parse_source(item)
                for item in response.json()["items"]
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid YouTube response"
            ) from None

    @staticmethod
    def _parse_source(item: dict) -> PlaybackSource:
        """Преобразует ответ YouTube в PlaybackSource."""

        video_id = item["id"]["videoId"]
        snippet = item["snippet"]

        return PlaybackSource(
            provider=Provider.YOUTUBE,
            external_id=video_id,
            title=snippet["title"],
            embed_url=f"https://www.youtube.com/embed/{video_id}",
            source_url=f"https://www.youtube.com/watch?v={video_id}",
            thumbnail_url=(
                snippet.get("thumbnails", {})
                .get("high", {})
                .get("url")
            ),
        )