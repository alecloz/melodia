import pytest

from backend.app.music.models import (
    Track, PlaybackSource, Provider,
)
from backend.app.music.ranking import (
    normalize,
    score_source,
    rank_sources,
    is_unwanted_version,
    is_live_version,
)


TRACK = Track(
    title="Bohemian Rhapsody",
    artist="Queen",
    duration_seconds=355,
)


def make_source(title, duration=None):
    """Создаёт тестовый источник воспроизведения."""
    return PlaybackSource(
        provider=Provider.YOUTUBE,
        external_id="test",
        title=title,
        embed_url="https://www.youtube.com/embed/test",
        source_url="https://www.youtube.com/watch?v=test",
        duration_seconds=duration,
    )


def test_normalization():
    assert normalize("  QUEEN — Bohemian Rhapsody! ") == (
        "queen bohemian rhapsody"
    )


def test_exact_match():
    source = make_source("Queen - Bohemian Rhapsody")

    assert score_source(TRACK, source) == 80


def test_official_video():
    source = make_source(
        "Queen - Bohemian Rhapsody (Official Video)"
    )

    assert score_source(TRACK, source) == 100


def test_remastered():
    source = make_source(
        "Queen - Bohemian Rhapsody (Remastered)"
    )

    assert score_source(TRACK, source) == 80


@pytest.mark.parametrize("marker", [
    "Cover",
    "Karaoke",
    "Reaction",
    "Remix",
    "Кавер",
    "Piano Tutorial",
    "Instrumental",
    "Разбор",
])
def test_unwanted_versions(marker):
    source = make_source(
        f"Queen - Bohemian Rhapsody ({marker})"
    )

    assert score_source(TRACK, source) == 20
    assert is_unwanted_version(TRACK, source)
    assert rank_sources(TRACK, [source]) == []


@pytest.mark.parametrize("duration, expected", [
    (355, 100),
    (370, 100),
    (371, 80),
    (415, 80),
    (416, 40),
    (7200, 40),
    (None, 80),
])
def test_duration_boundaries(duration, expected):
    source = make_source(
        "Queen - Bohemian Rhapsody",
        duration,
    )

    assert score_source(TRACK, source) == expected


def test_unrelated_video():
    source = make_source("Random funny video")

    assert score_source(TRACK, source) == 0


def test_artist_partial_match():
    source = make_source("Queensland - Bohemian Rhapsody")

    assert score_source(TRACK, source) == 40


def test_marker_inside_track_title():
    track = Track(
        title="Live Forever",
        artist="Oasis",
    )

    source = make_source("Oasis - Live Forever")

    assert score_source(track, source) == 80
    assert not is_unwanted_version(track, source)


def test_ranking_order():
    cover = make_source(
        "Queen - Bohemian Rhapsody Cover", 355
    )
    original = make_source(
        "Queen - Bohemian Rhapsody Official Video", 355
    )
    unrelated = make_source("Random video")

    assert rank_sources(
        TRACK, [cover, unrelated, original]
    ) == [original, unrelated]


def test_empty_sources():
    assert rank_sources(TRACK, []) == []


def test_input_list_not_modified():
    sources = [
        make_source("Random video"),
        make_source("Queen - Bohemian Rhapsody"),
    ]

    original = sources.copy()

    rank_sources(TRACK, sources)

    assert sources == original


def test_regression_piano_tutorial():
    """Дефект, обнаруженный при Live Smoke Test."""
    source = make_source(
        "QUEEN - BOHEMIAN RHAPSODY - Piano Tutorial"
    )

    assert rank_sources(TRACK, [source]) == []


def test_regression_russian_concert():
    """Concert recordings are fallback sources."""
    track = Track(
        title="Группа крови",
        artist="Кино",
    )

    source = make_source(
        "Кино - Группа крови. (ЦСКА Арена 15.05.2021)"
    )

    assert is_live_version(track, source)
    assert rank_sources(track, [source]) == [source]

    studio = make_source(f"{track.artist} - {track.title}")
    assert rank_sources(track, [source, studio]) == [studio, source]


def test_russian_original():
    track = Track(
        title="Группа крови",
        artist="Кино",
    )

    source = make_source("КИНО || ГРУППА КРОВИ")

    assert score_source(track, source) == 80
    assert rank_sources(track, [source]) == [source]

@pytest.mark.parametrize("marker", [
    "Live", "\u041a\u043e\u043d\u0446\u0435\u0440\u0442",
    "Arena", "\u0410\u0440\u0435\u043d\u0430",
])
def test_concert_versions_are_fallback(marker):
    live = make_source(f"Queen - Bohemian Rhapsody ({marker})")
    studio = make_source("Queen - Bohemian Rhapsody")

    assert is_live_version(TRACK, live)
    assert not is_unwanted_version(TRACK, live)
    assert rank_sources(TRACK, [live]) == [live]
    assert rank_sources(TRACK, [live, studio]) == [studio, live]
