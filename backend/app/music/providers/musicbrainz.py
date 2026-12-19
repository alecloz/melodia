import requests

from backend.app.music.models import Track
from backend.app.music.providers.base import MetadataProvider
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderResponseError,
)


class MusicBrainzProvider(MetadataProvider):
    """Адаптер поиска музыкальных метаданных."""

    BASE_URL = "https://musicbrainz.org/ws/2/recording"

    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout
        self.headers = {
            "User-Agent": (
                "Melodia/0.1 "
                "(https://github.com/alecloz/melodia)"
            )
        }

    def search(self, title: str, artist: str) -> list[Track]:
        """Поиск композиции по названию и исполнителю."""

        # Экранируем специальные символы поискового запроса.
        title = title.replace("\\", "\\\\").replace('"', '\\"')
        artist = artist.replace("\\", "\\\\").replace('"', '\\"')

        params = {
            "query": f'recording:"{title}" AND artist:"{artist}"',
            "fmt": "json",
            "limit": 5,
        }

        try:
            response = requests.get(
                self.BASE_URL,
                params=params,
                headers=self.headers,
                timeout=self.timeout,
            )
        except requests.RequestException:
            raise ProviderUnavailableError(
                "MusicBrainz connection failed"
            ) from None

        # Преобразуем HTTP-ошибки в собственные исключения.
        if response.status_code == 429:
            raise ProviderRateLimitError(
                "MusicBrainz rate limit exceeded"
            )

        if response.status_code >= 500:
            raise ProviderUnavailableError(
                f"MusicBrainz HTTP {response.status_code}"
            )

        if response.status_code != 200:
            raise ProviderResponseError(
                f"MusicBrainz HTTP {response.status_code}"
            )

        try:
            data = response.json()
            return [
                self._parse_track(item)
                for item in data["recordings"]
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid MusicBrainz response"
            ) from None

    @staticmethod
    def _parse_track(item: dict) -> Track:
        """Преобразует ответ API в единую модель Track."""

        artist = "".join(
            credit["name"] + credit.get("joinphrase", "")
            for credit in item["artist-credit"]
        )

        date = item.get("first-release-date")
        duration = item.get("length")

        return Track(
            title=item["title"],
            artist=artist,
            release_year=int(date[:4]) if date else None,
            duration_seconds=(
                duration // 1000 if duration is not None else None
            ),
            musicbrainz_id=item["id"],
        )