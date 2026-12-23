import json
import logging
import re
from pathlib import Path

from backend.app.music.models import Provider, Track, PlaybackSource
from backend.app.music.providers.base import PlaybackProvider
from backend.app.music.ranking import normalize


logger = logging.getLogger(__name__)

MUSIC_ROOT = Path(__file__).resolve().parents[4] / "data" / "music"

FILENAME_PATTERN = re.compile(r"[a-z0-9-]+[.]mp3")


def load_library() -> dict[tuple[str, str], str]:
    """Загружает актуальный реестр локальных записей."""

    try:
        records = json.loads(
            (MUSIC_ROOT / "library.json").read_text(
                encoding="utf-8-sig"
            )
        )
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("Local music registry is unreadable")
        return {}

    if not isinstance(records, list):
        return {}

    result = {}

    for record in records:
        if not isinstance(record, dict):
            continue

        artist = record.get("artist")
        title = record.get("title")
        filename = record.get("filename")

        if not all(
            isinstance(value, str) and value.strip()
            for value in (artist, title, filename)
        ):
            continue

        if not FILENAME_PATTERN.fullmatch(filename):
            continue

        key = (normalize(artist), normalize(title))

        if not all(key):
            continue

        result.setdefault(key, filename)

    return result


def resolve_local_file(filename: str) -> Path | None:
    """Возвращает только разрешённый локальный MP3."""

    if not FILENAME_PATTERN.fullmatch(filename):
        return None

    if filename not in load_library().values():
        return None

    try:
        root = MUSIC_ROOT.resolve()
        path = (root / filename).resolve()

        if path.parent != root:
            return None

        if path.suffix.lower() != ".mp3":
            return None

        if not path.is_file():
            return None

        return path

    except (OSError, RuntimeError):
        return None


class LocalProvider(PlaybackProvider):
    """Поиск записей в локальной музыкальной библиотеке."""

    provider = Provider.LOCAL

    def search(self, track: Track) -> list[PlaybackSource]:
        key = (
            normalize(track.artist),
            normalize(track.title),
        )

        filename = load_library().get(key)

        if filename is None:
            return []

        if resolve_local_file(filename) is None:
            return []

        url = f"/api/music/local/{filename}"

        return [
            PlaybackSource(
                provider=self.provider,
                external_id=filename,
                title=f"{track.artist} - {track.title}",
                embed_url=url,
                source_url=url,
            )
        ]
