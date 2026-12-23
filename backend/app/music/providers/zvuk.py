import requests
from zvuk_music import Client

from backend.app.music.models import Track, PlaybackSource, Provider
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.ranking import (
    matches_recording,
    is_live_version,
    rank_sources,
)
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderRateLimitError,
    ProviderConfigurationError,
    ProviderResponseError,
)


class ZvukProvider(PlaybackProvider):
    """Поиск кандидатов для встраиваемого плеера Звука."""

    provider = Provider.ZVUK

    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout
        self._client = None

    def _get_client(self):
        if self._client is None:
            self._client = Client(
                token=Client.get_anonymous_token(),
                timeout=self.timeout,
            )

        return self._client

    def search(self, track: Track) -> list[PlaybackSource]:
        """Быстрый поиск с полнотекстовым fallback."""

        query = f"{track.artist} {track.title}"

        try:
            client = self._get_client()

            quick = client.quick_search(query, limit=20)

            sources = self._parse(
                getattr(quick, "tracks", None) or [],
                track,
            )

            if any(not is_live_version(track, source) for source in sources):
                return rank_sources(track, sources)

            full = client.search(
                query,
                limit=20,
                tracks=True,
                artists=False,
                releases=False,
                playlists=False,
                podcasts=False,
                episodes=False,
                profiles=False,
                books=False,
            )

            results = getattr(full, "tracks", None)
            items = getattr(results, "items", None) or []

            sources.extend(self._parse(items, track))

            unique = list({
                source.external_id: source
                for source in sources
            }.values())

            return rank_sources(track, unique)

        except requests.HTTPError as error:
            status = (
                error.response.status_code
                if error.response is not None
                else None
            )

            if status == 429:
                raise ProviderRateLimitError(
                    "Zvuk rate limit exceeded"
                ) from None

            if status in (401, 403):
                self._client = None
                raise ProviderConfigurationError(
                    "Zvuk access denied"
                ) from None

            if status is not None and status >= 500:
                raise ProviderUnavailableError(
                    f"Zvuk HTTP {status}"
                ) from None

            raise ProviderResponseError(
                f"Zvuk HTTP {status}"
            ) from None

        except requests.RequestException:
            raise ProviderUnavailableError(
                "Zvuk connection failed"
            ) from None

        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderResponseError(
                "Invalid Zvuk response"
            ) from None

    @classmethod
    def _parse(cls, items, track: Track):
        sources = []

        for item in items:
            artist = item.get_artists_str()

            if not matches_recording(track, artist, item.title):
                continue

            external_id = str(item.id)

            if not external_id.isascii() or not external_id.isdigit():
                continue

            duration = getattr(item, "duration", None)

            sources.append(
                PlaybackSource(
                    provider=Provider.ZVUK,
                    external_id=external_id,
                    title=f"{artist} - {item.title}",
                    embed_url=(
                        f"https://zvuk.com/embed/track?id={external_id}"
                    ),
                    source_url=(
                        f"https://zvuk.com/track/{external_id}"
                    ),
                    duration_seconds=(
                        duration
                        if isinstance(duration, int) and duration > 0
                        else None
                    ),
                )
            )

        return sources
