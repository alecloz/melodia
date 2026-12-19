from abc import ABC, abstractmethod

from backend.app.music.models import Track, PlaybackSource, Provider


class MetadataProvider(ABC):
    """Базовый интерфейс поиска музыкальных метаданных."""

    @abstractmethod
    def search(self, title: str, artist: str) -> list[Track]:
        """Найти композиции по названию и исполнителю."""
        raise NotImplementedError


class PlaybackProvider(ABC):
    """Базовый интерфейс поиска источников воспроизведения."""

    provider: Provider | None = None

    @abstractmethod
    def search(self, track: Track) -> list[PlaybackSource]:
        """Найти доступные кандидаты для воспроизведения."""
        raise NotImplementedError