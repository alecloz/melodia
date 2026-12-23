from dataclasses import dataclass
from enum import StrEnum


class Provider(StrEnum):
    """Поддерживаемые источники музыкальных данных."""

    MUSICBRAINZ = "musicbrainz"
    YANDEX = "yandex"
    ZVUK = "zvuk"
    LOCAL = "local"
    YOUTUBE = "youtube"
    RUTUBE = "rutube"
    VK = "vk"
    BANDCAMP = "bandcamp"


@dataclass(frozen=True)
class Track:
    """Музыкальная композиция и её метаданные."""

    title: str
    artist: str
    release_year: int | None = None
    duration_seconds: int | None = None
    musicbrainz_id: str | None = None


@dataclass(frozen=True)
class PlaybackSource:
    """Источник воспроизведения композиции."""

    provider: Provider
    external_id: str
    title: str
    embed_url: str
    source_url: str
    duration_seconds: int | None = None
    thumbnail_url: str | None = None
