import pytest

from backend.app.music.models import Track, Provider
from backend.app.music.providers.bandcamp import BandcampProvider


@pytest.fixture
def provider():
    return BandcampProvider()


def test_find_known_track(provider):
    sources = provider.search(
        Track(title="Группа крови", artist="Кино")
    )

    assert len(sources) == 1
    assert sources[0].provider == Provider.BANDCAMP
    assert sources[0].duration_seconds == 288
    assert sources[0].embed_url.startswith(
        "https://bandcamp.com/EmbeddedPlayer/"
    )


def test_case_insensitive_search(provider):
    sources = provider.search(
        Track(title="ГРУППА КРОВИ", artist="КИНО")
    )

    assert len(sources) == 1


def test_normalize_whitespace(provider):
    sources = provider.search(
        Track(title=" Группа   крови ", artist=" Кино ")
    )

    assert len(sources) == 1


@pytest.mark.parametrize(
    "artist,title",
    [
        ("Queen", "Bohemian Rhapsody"),
        ("Unknown", "Группа крови"),
        ("Кино", "Группа крови Cover"),
        ("Кино", "Unknown"),
    ],
)
def test_unknown_track(provider, artist, title):
    assert provider.search(
        Track(title=title, artist=artist)
    ) == []