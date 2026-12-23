import logging
import os
import sqlite3

from backend.app.music.cache import MusicCache
from backend.app.music.models import Provider
from backend.app.music.service import MusicService
from backend.app.music.providers.musicbrainz import MusicBrainzProvider
from backend.app.music.providers.yandex import YandexProvider
from backend.app.music.providers.zvuk import ZvukProvider
from backend.app.music.providers.local import LocalProvider
from backend.app.music.providers.bandcamp import BandcampProvider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.exceptions import ProviderConfigurationError


logger = logging.getLogger(__name__)


def is_provider_enabled(provider: Provider) -> bool:
    """Проверяет флаг доступности провайдера."""

    default = (
        "true"
        if provider in (Provider.YANDEX, Provider.ZVUK, Provider.LOCAL)
        else "false"
    )

    value = os.getenv(
        f"PLAYBACK_{provider.value.upper()}_ENABLED",
        default,
    )

    return value.strip().lower() in ("true", "1", "yes", "on")


def filter_recording_playback(recording):
    sources = recording.approved_playback

    if sources is None:
        return recording

    return recording.model_copy(update={
        "approved_playback": [
            source for source in sources
            if is_provider_enabled(Provider(source.provider))
        ]
    })


def create_music_service(
    db_path: str = "data/music_cache.db",
) -> MusicService:
    """Создаёт музыкальный сервис с активными провайдерами."""

    metadata_provider = MusicBrainzProvider()

    provider_classes = (
        (Provider.YANDEX, YandexProvider),
        (Provider.ZVUK, ZvukProvider),
        (Provider.LOCAL, LocalProvider),
        (Provider.BANDCAMP, BandcampProvider),
        (Provider.RUTUBE, RutubeProvider),
        (Provider.YOUTUBE, YouTubeProvider),
    )

    playback_providers = []

    for provider, provider_class in provider_classes:
        if not is_provider_enabled(provider):
            continue

        try:
            playback_providers.append(provider_class())
        except ProviderConfigurationError:
            logger.warning(
                "%s provider is not configured",
                provider.value,
            )

    try:
        cache = MusicCache(db_path)
    except (sqlite3.Error, OSError):
        logger.warning("Music cache is unavailable")
        cache = None

    return MusicService(
        metadata_provider=metadata_provider,
        playback_providers=playback_providers,
        cache=cache,
    )
