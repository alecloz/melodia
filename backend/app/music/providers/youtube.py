import os
import re
from html import unescape

import requests
from dotenv import load_dotenv

from backend.app.music.models import (
    Track,
    PlaybackSource,
    Provider,
)
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.ranking import contains_phrase, normalize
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

    def search(self, track: Track, *, region: str | None = None, limit: int = 5) -> list[PlaybackSource]:
        """Поиск кандидатов для воспроизведения."""

        params = {
            "part": "snippet",
            "q": f"{track.artist} {track.title}",
            "type": "video",
            "videoEmbeddable": "true",
            "videoSyndicated": "true",
            "maxResults": limit,
        }
        if region:
            params["regionCode"] = region

        items = self._items(self.BASE_URL, params)
        try:
            return [
                self._parse_source(item, track)
                for item in items
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", item["id"]["videoId"])
                and item["snippet"].get("liveBroadcastContent") not in {"live", "upcoming"}
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError("Invalid YouTube response") from None

    def embeddable_ids(self, sources: list[PlaybackSource], region: str | None) -> set[str]:
        if not sources:
            return set()
        items = self._items("https://www.googleapis.com/youtube/v3/videos", {
            "part": "status,contentDetails", "id": ",".join(source.external_id for source in sources),
        })
        accepted = set()
        for item in items:
            status = item.get("status", {})
            if status.get("embeddable") is not True or status.get("privacyStatus") == "private":
                continue
            restriction = item.get("contentDetails", {}).get("regionRestriction", {})
            allowed = restriction.get("allowed")
            if allowed == [] or (region and (region in restriction.get("blocked", ()) or
                                            (allowed is not None and region not in allowed))):
                continue
            accepted.add(item["id"])
        return accepted

    def _items(self, url, params):
        try:
            response = requests.get(
                url,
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
            items = response.json()["items"]
            if not isinstance(items, list):
                raise ValueError
            return items
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid YouTube response"
            ) from None

    @staticmethod
    def _parse_source(item: dict, track: Track) -> PlaybackSource:
        """Преобразует ответ YouTube в PlaybackSource."""

        video_id = item["id"]["videoId"]
        snippet = item["snippet"]
        title = unescape(snippet["title"])
        channel = normalize(snippet.get("channelTitle", "")).removesuffix(" topic")
        if channel == normalize(track.artist) and not contains_phrase(normalize(title), track.artist):
            title = f"{track.artist} — {title}"

        return PlaybackSource(
            provider=Provider.YOUTUBE,
            external_id=video_id,
            title=title,
            embed_url=f"https://www.youtube.com/embed/{video_id}",
            source_url=f"https://www.youtube.com/watch?v={video_id}",
            thumbnail_url=(
                snippet.get("thumbnails", {})
                .get("high", {})
                .get("url")
            ),
        )
