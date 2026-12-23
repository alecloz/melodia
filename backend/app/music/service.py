import json
import logging
import sqlite3

from dataclasses import asdict

from backend.app.music.cache import MusicCache
from backend.app.music.models import (
    Track,
    PlaybackSource,
    Provider,
)
from backend.app.music.providers.base import (
    MetadataProvider,
    PlaybackProvider,
)
from backend.app.music.exceptions import MusicProviderError
from backend.app.music.resilience import CircuitBreaker, retry
from backend.app.music.ranking import (
    rank_sources,
    score_source,
    is_live_version,
)


logger = logging.getLogger(__name__)

MIN_RELEVANCE_SCORE = 80


class MusicService:
    """Единая точка доступа к музыкальным провайдерам."""

    def __init__(
        self,
        metadata_provider: MetadataProvider,
        playback_providers: list[PlaybackProvider],
        cache: MusicCache | None = None,
    ):
        self.metadata_provider = metadata_provider
        self.playback_providers = list(playback_providers)
        self.cache = cache

        self.metadata_breaker = CircuitBreaker()
        self.playback_breakers = [
            CircuitBreaker()
            for _ in self.playback_providers
        ]

    @staticmethod
    def _cache_key(*parts: str) -> str:
        """Формирует однозначный ключ кэша."""
        return json.dumps(
            ["v1", *parts],
            ensure_ascii=False,
        )

    def _cache_get(self, key: str):
        """Ошибка кэша не блокирует поиск."""
        if self.cache is None:
            return None

        try:
            return self.cache.get(key)
        except (sqlite3.Error, ValueError):
            logger.warning("Cache read failed")
            return None

    def _cache_set(self, key: str, items: list) -> None:
        """Сохраняет успешные непустые результаты."""
        if self.cache is None or not items:
            return

        try:
            self.cache.set(
                key,
                [asdict(item) for item in items],
            )
        except (sqlite3.Error, ValueError, TypeError):
            logger.warning("Cache write failed")

    @staticmethod
    def _select_sources(
        track: Track,
        sources: list[PlaybackSource],
        excluded_providers: set[Provider] | None = None,
    ) -> list[PlaybackSource]:
        """Фильтрует и ранжирует музыкальные записи."""

        excluded = excluded_providers or set()

        relevant = [
            source for source in sources
            if source.provider not in excluded
            and score_source(track, source)
            >= MIN_RELEVANCE_SCORE
        ]

        return rank_sources(track, relevant)

    def search_tracks(
        self,
        title: str,
        artist: str,
    ) -> list[Track]:
        """Поиск метаданных с кэшированием."""

        title = title.strip()
        artist = artist.strip()

        if not title or not artist:
            raise ValueError("Title and artist are required")

        key = self._cache_key(
            "metadata",
            type(self.metadata_provider).__name__,
            title.casefold(),
            artist.casefold(),
        )

        cached = self._cache_get(key)

        if cached:
            try:
                return [Track(**item) for item in cached]
            except (TypeError, ValueError):
                logger.warning("Invalid cached metadata")

        try:
            tracks = self.metadata_breaker.execute(
                lambda: retry(
                    lambda: self.metadata_provider.search(
                        title, artist
                    ),
                    max_attempts=2,
                )
            )

            if tracks:
                self._cache_set(key, tracks)
                return tracks

        except MusicProviderError as error:
            logger.warning(
                "Metadata provider failed: %s",
                type(error).__name__,
            )

        return [Track(title=title, artist=artist)]

    def _search_alternatives(
        self, provider, breaker, track, excluded, failed
    ) -> list[PlaybackSource]:
        if getattr(provider, "provider", None) != Provider.YANDEX:
            return []

        search = getattr(provider, "search_alternatives", None)

        if search is None or track.release_year is None:
            return []

        key = self._cache_key(
            "playback-alternatives-v1",
            type(provider).__name__,
            track.title.strip().casefold(),
            track.artist.strip().casefold(),
            str(track.release_year),
        )

        cached = self._cache_get(key)
        sources = None

        if cached is not None:
            try:
                sources = [
                    PlaybackSource(**{
                        **item,
                        "provider": Provider(item["provider"]),
                    })
                    for item in cached
                ]
            except (TypeError, ValueError, KeyError):
                logger.warning("Invalid cached alternatives")

        if sources is None:
            try:
                sources = breaker.execute(
                    lambda: search(track)
                )
                if self.cache is not None:
                    try:
                        self.cache.set(
                            key, [asdict(item) for item in sources]
                        )
                    except (sqlite3.Error, ValueError, TypeError):
                        logger.warning("Alternative cache write failed")
            except MusicProviderError as error:
                logger.warning(
                    "Alternative search failed: %s",
                    type(error).__name__,
                )
                return []

        return [
            source for source in self._select_sources(
                track, sources, excluded
            )
            if source.embed_url not in failed
        ]

    def search_playback(
        self,
        track: Track,
        excluded_providers: set[Provider] | None = None,
        *,
        failed_embeds: set[str] | None = None,
    ) -> list[PlaybackSource]:
        """Поиск с кэшем, ранжированием и fallback."""

        excluded = excluded_providers or set()
        failed = failed_embeds or set()
        live_fallback = []

        for provider, breaker in zip(
            self.playback_providers,
            self.playback_breakers,
            strict=True,
        ):
            if getattr(provider, "provider", None) in excluded:
                continue

            key = self._cache_key(
                "playback-v2",
                type(provider).__name__,
                track.title.strip().casefold(),
                track.artist.strip().casefold(),
                str(track.release_year),
            )

            is_local = getattr(provider, 'provider', None) == Provider.LOCAL
            cached = None if is_local else self._cache_get(key)

            if cached:
                try:
                    sources = [
                        PlaybackSource(
                            **{
                                **item,
                                "provider": Provider(
                                    item["provider"]
                                ),
                            }
                        )
                        for item in cached
                    ]

                    selected = self._select_sources(
                        track, sources, excluded
                    )

                    if selected:
                        remaining = [source for source in selected if source.embed_url not in failed]
                        if remaining:
                            studio = [
                                source for source in remaining
                                if not is_live_version(track, source)
                            ]

                            if studio:
                                return rank_sources(
                                    track, studio
                                )

                            live_fallback.extend(remaining)

                        alternatives = self._search_alternatives(
                            provider, breaker, track, excluded, failed
                        )

                        studio = [
                            source for source in alternatives
                            if not is_live_version(track, source)
                        ]

                        if studio:
                            return rank_sources(track, studio)

                        live_fallback.extend(alternatives)
                        continue

                    # Не повторяем поиск, если все
                    # закэшированные источники исключены.
                    if sources and all(
                        source.provider in excluded
                        for source in sources
                    ):
                        continue

                except (TypeError, ValueError, KeyError):
                    logger.warning("Invalid cached playback")

            try:
                sources = breaker.execute(
                    lambda: retry(
                        lambda: provider.search(track),
                        max_attempts=2,
                    )
                )

                # Кэшируем релевантные результаты независимо
                # от исключений конкретного пользователя.
                relevant = self._select_sources(
                    track, sources
                )

                if relevant and not is_local:
                    self._cache_set(key, sources)

                selected = [source for source in self._select_sources(track, sources, excluded)
                            if source.embed_url not in failed]

                if selected:
                    studio = [
                        source for source in selected
                        if not is_live_version(track, source)
                    ]

                    if studio:
                        return rank_sources(
                            track, studio
                        )

                    live_fallback.extend(selected)

                alternatives = self._search_alternatives(
                    provider, breaker, track, excluded, failed
                )

                studio = [
                    source for source in alternatives
                    if not is_live_version(track, source)
                ]

                if studio:
                    return rank_sources(track, studio)

                live_fallback.extend(alternatives)

            except MusicProviderError as error:
                logger.warning(
                    "Playback provider %s failed: %s",
                    type(provider).__name__,
                    type(error).__name__,
                )

        unique_live = {
            source.embed_url: source
            for source in live_fallback
        }

        return rank_sources(track, list(unique_live.values()))
