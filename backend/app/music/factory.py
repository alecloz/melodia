import logging
import sqlite3

from backend.app.music.cache import MusicCache
from backend.app.music.service import MusicService
from backend.app.music.providers.musicbrainz import MusicBrainzProvider
from backend.app.music.providers.bandcamp import BandcampProvider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.exceptions import ProviderConfigurationError


logger = logging.getLogger(__name__)


def create_music_service(
    db_path: str = "data/music_cache.db",
) -> MusicService:
    """Создаёт настроенный музыкальный сервис."""

    metadata_provider = MusicBrainzProvider()

    # Приоритет: Bandcamp → RUTUBE → YouTube.
    playback_providers = [
        BandcampProvider(),
        RutubeProvider(),
    ]

    try:
        playback_providers.append(YouTubeProvider())
    except ProviderConfigurationError:
        logger.warning("YouTube provider is not configured")

    # Недоступность SQLite не блокирует работу сервиса.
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