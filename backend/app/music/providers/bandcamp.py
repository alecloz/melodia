import unicodedata

from backend.app.music.models import (
    Track,
    PlaybackSource,
    Provider,
)
from backend.app.music.providers.base import PlaybackProvider


class BandcampProvider(PlaybackProvider):
    """Поиск записей в каталоге проверенных источников Bandcamp."""

    provider = Provider.BANDCAMP

    CATALOG = {
        ("кино", "группа крови"): PlaybackSource(
            provider=Provider.BANDCAMP,
            external_id="2311949786",
            title="Кино — Группа крови",
            embed_url=(
                "https://bandcamp.com/EmbeddedPlayer/"
                "album=263968925/size=large/bgcol=ffffff/"
                "linkcol=0687f5/tracklist=false/artwork=small/"
                "track=2311949786/transparent=true/"
            ),
            source_url="https://kinogroup.bandcamp.com/track/--140",
            duration_seconds=288,
        ),
    }

    @staticmethod
    def _normalize(value: str) -> str:
        """Нормализует текст для поиска."""

        value = unicodedata.normalize("NFKC", value)
        return " ".join(value.casefold().split())

    def search(self, track: Track) -> list[PlaybackSource]:
        """Возвращает найденную запись из локального каталога."""

        key = (
            self._normalize(track.artist),
            self._normalize(track.title),
        )

        source = self.CATALOG.get(key)

        return [source] if source else []