import requests

from backend.app.music.models import Track, PlaybackSource, Provider
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.ranking import matches_recording, rank_sources
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderConfigurationError,
    ProviderResponseError,
)


class YandexProvider(PlaybackProvider):
    """Поиск кандидатов для встраиваемого плеера Яндекс Музыки."""

    BASE_URL = "https://api.music.yandex.net/search"
    provider = Provider.YANDEX

    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout

    def search(self, track: Track) -> list[PlaybackSource]:
        """Возвращает кандидатов, не гарантируя воспроизведение."""
        return self._search_query(
            track, f"{track.artist} {track.title}"
        )

    def search_alternatives(self, track: Track) -> list[PlaybackSource]:
        """Уточняет поиск по подтвержденному году релиза."""
        if track.release_year is None:
            return []

        return self._search_query(
            track,
            f"{track.artist} {track.title} {track.release_year}",
        )

    def _search_query(
        self, track: Track, query: str
    ) -> list[PlaybackSource]:

        try:
            response = requests.get(
                self.BASE_URL,
                params={
                    "text": query,
                    "type": "track",
                    "page": 0,
                    "nocorrect": "true",
                },
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise ProviderUnavailableError(
                "Yandex connection failed"
            ) from None

        if response.status_code == 429:
            raise ProviderRateLimitError("Yandex rate limit exceeded")

        if response.status_code >= 500:
            raise ProviderUnavailableError(
                f"Yandex HTTP {response.status_code}"
            )

        if response.status_code in (401, 403):
            raise ProviderConfigurationError("Yandex access denied")

        if response.status_code != 200:
            raise ProviderResponseError(
                f"Yandex HTTP {response.status_code}"
            )

        try:
            items = response.json()["result"].get("tracks", {}).get(
                "results", []
            )

            if not isinstance(items, list):
                raise ValueError

            sources = []
            seen = set()

            for item in items:
                if item.get("available") is not True:
                    continue

                artists = [
                    artist["name"]
                    for artist in item.get("artists", [])
                ]

                title = item["title"]
                version = item.get("version") or ""

                candidate_title = (
                    f"{title} ({version})" if version else title
                )

                if not matches_recording(
                    track, ", ".join(artists), candidate_title
                ):
                    continue

                track_id = str(item["id"])

                if not track_id.isascii() or not track_id.isdigit():
                    continue

                duration_ms = item.get("durationMs")
                duration = (
                    duration_ms // 1000
                    if isinstance(duration_ms, int) and duration_ms > 0
                    else None
                )

                version = item.get("version") or ""
                display_title = f"{', '.join(artists)} - {title}"

                if version:
                    display_title += f" ({version})"

                for album in item.get("albums", []):
                    album_id = str(album["id"])

                    if not album_id.isascii() or not album_id.isdigit():
                        continue

                    external_id = f"{track_id}:{album_id}"

                    if external_id in seen:
                        continue

                    source = PlaybackSource(
                        provider=Provider.YANDEX,
                        external_id=external_id,
                        title=display_title,
                        embed_url=(
                            "https://music.yandex.ru/iframe/track/"
                            f"{track_id}/{album_id}"
                        ),
                        source_url=(
                            "https://music.yandex.ru/album/"
                            f"{album_id}/track/{track_id}"
                        ),
                        duration_seconds=duration,
                    )

                    seen.add(external_id)
                    sources.append(source)

            return rank_sources(track, sources)

        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid Yandex response"
            ) from None
