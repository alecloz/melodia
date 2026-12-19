import re
import unicodedata

from backend.app.music.models import Track, PlaybackSource


UNWANTED_MARKERS = (
    "cover",
    "karaoke",
    "reaction",
    "remix",
    "live",
    "concert",
    "tutorial",
    "instrumental",
    "arena",
    "кавер",
    "караоке",
    "реакция",
    "ремикс",
    "концерт",
    "арена",
    "урок",
    "разбор",
    "инструментал",
)


def normalize(value: str) -> str:
    """Нормализует текст для сравнения."""
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"\w+", value))


def contains_phrase(text: str, phrase: str) -> bool:
    """Проверяет наличие целой фразы."""
    phrase = normalize(phrase)

    return bool(phrase) and f" {phrase} " in f" {text} "


def is_unwanted_version(
    track: Track,
    source: PlaybackSource,
) -> bool:
    """Определяет нежелательные версии композиции."""

    version = f" {normalize(source.title)} "

    # Не считаем слова из названия песни или
    # имени исполнителя признаками нежелательной версии.
    for value in (track.title, track.artist):
        phrase = normalize(value)

        if phrase:
            version = version.replace(f" {phrase} ", " ")

    version = normalize(version)

    return any(
        contains_phrase(version, marker)
        for marker in UNWANTED_MARKERS
    )


def score_source(
    track: Track,
    source: PlaybackSource,
) -> int:
    """Рассчитывает релевантность музыкальной записи."""

    title = normalize(source.title)
    score = 0

    if contains_phrase(title, track.artist):
        score += 40

    if contains_phrase(title, track.title):
        score += 40

    if any(contains_phrase(title, phrase) for phrase in (
        "official video",
        "official music video",
        "official audio",
    )):
        score += 20

    if contains_phrase(title, "remastered"):
        score += 10

    if is_unwanted_version(track, source):
        score -= 60

    if (
        track.duration_seconds is not None
        and source.duration_seconds is not None
    ):
        difference = abs(
            track.duration_seconds - source.duration_seconds
        )

        if difference <= 15:
            score += 20
        elif difference > 60:
            score -= 40

    return score


def rank_sources(
    track: Track,
    sources: list[PlaybackSource],
) -> list[PlaybackSource]:
    """Исключает нежелательные версии и сортирует записи."""

    eligible = [
        source for source in sources
        if not is_unwanted_version(track, source)
    ]

    return sorted(
        eligible,
        key=lambda source: score_source(track, source),
        reverse=True,
    )