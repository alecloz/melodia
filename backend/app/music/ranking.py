import re
import unicodedata

from backend.app.music.models import Track, PlaybackSource


UNWANTED_MARKERS = (
    "cover",
    "karaoke",
    "reaction",
    "remix",
    "tutorial",
    "instrumental",
    "sped up",
    "slowed",
    "nightcore",
    "tribute",
    "backing track",
    "originally performed by",
    "made famous by",
    "made popular by",
    "кавер",
    "караоке",
    "реакция",
    "ремикс",
    "урок",
    "разбор",
    "инструментал",
)

LIVE_MARKERS = (
    "live",
    "concert",
    "arena",
    "арена",
    "концерт",
    "концертная",
    "концертный",
)

REMASTER_MARKERS = (
    "remaster",
    "remastered",
    "ремастер",
    "ремастеринг",
)


def normalize(value: str) -> str:
    """Нормализует текст для сравнения."""
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"\w+", value))


def contains_phrase(text: str, phrase: str) -> bool:
    """Проверяет наличие целой фразы."""
    phrase = normalize(phrase)
    return bool(phrase) and f" {phrase} " in f" {text} "


def version_text(track: Track, source: PlaybackSource) -> str:
    """Извлекает признаки версии без имени артиста и песни."""
    version = f" {normalize(source.title)} "

    for value in (track.artist, track.title):
        phrase = normalize(value)

        if phrase:
            version = version.replace(f" {phrase} ", " ", 1)

    return normalize(version)


def is_unwanted_version(
    track: Track,
    source: PlaybackSource,
) -> bool:
    """Определяет запрещённые версии композиции."""
    version = version_text(track, source)

    return any(
        contains_phrase(version, marker)
        for marker in UNWANTED_MARKERS
    )


def is_live_version(
    track: Track,
    source: PlaybackSource,
) -> bool:
    """Определяет концертную версию."""
    version = version_text(track, source)

    return any(
        contains_phrase(version, marker)
        for marker in LIVE_MARKERS
    )


def matches_recording(
    track: Track,
    artist: str,
    title: str,
) -> bool:
    """Проверяет исполнителя, название и допустимые версии."""
    if normalize(artist) != normalize(track.artist):
        return False

    expected = normalize(track.title)
    actual = normalize(title)

    if not expected:
        return False

    if actual == expected:
        return True

    if actual.startswith(expected + " "):
        suffix = actual[len(expected):].strip()
    elif actual.endswith(" " + expected):
        suffix = actual[:-len(expected)].strip()
    else:
        return False

    if any(
        contains_phrase(suffix, marker)
        for marker in UNWANTED_MARKERS
    ):
        return False

    if any(
        contains_phrase(suffix, marker)
        for marker in LIVE_MARKERS
    ):
        return True

    return bool(re.fullmatch(
        r"(?:\d{4} )?"
        r"(?:remaster(?:ed)?|ремастер|ремастеринг)"
        r"(?: (?:\d{4}|version|версия))*",
        suffix,
    ))


def score_source(
    track: Track,
    source: PlaybackSource,
) -> int:
    """Рассчитывает релевантность музыкальной записи."""
    title = normalize(source.title)

    score = 40 * (
        contains_phrase(title, track.artist)
        + contains_phrase(title, track.title)
    )

    if score < 80:
        return score

    if any(contains_phrase(title, phrase) for phrase in (
        "official video",
        "official music video",
        "официальный клип",
    )):
        score += 20
    elif contains_phrase(title, "official audio"):
        score += 15

    if is_unwanted_version(track, source):
        score -= 60

    if (
        track.duration_seconds is not None
        and source.duration_seconds is not None
        and not is_live_version(track, source)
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
    """Студийные записи имеют приоритет над концертными."""
    eligible = [
        source for source in sources
        if not is_unwanted_version(track, source)
    ]

    return sorted(
        eligible,
        key=lambda source: (
            is_live_version(track, source),
            -score_source(track, source),
        ),
    )
