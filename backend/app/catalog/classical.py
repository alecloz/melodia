from dataclasses import dataclass


@dataclass(frozen=True)
class ClassicalWork:
    title: str
    composer: str
    country: str
    year: int
    start_year: int | None = None


HABSBURG = "Habsburg monarchy"
RUSSIA = "Russian Empire"
BEETHOVEN = "Ludwig van Beethoven"
MOZART = "Wolfgang Amadeus Mozart"
TCHAIKOVSKY = "Pyotr Ilyich Tchaikovsky"

WORKS = {
    "moonlight": ClassicalWork("Moonlight Sonata", BEETHOVEN, HABSBURG, 1801),
    "eroica": ClassicalWork("Eroica Symphony", BEETHOVEN, HABSBURG, 1804, 1803),
    "fifth": ClassicalWork("Symphony No. 5 (Beethoven)", BEETHOVEN, "Austrian Empire", 1808),
    "nachtmusik": ClassicalWork("Eine kleine Nachtmusik", MOZART, HABSBURG, 1787),
    "symphony40": ClassicalWork("Symphony No. 40 (Mozart)", MOZART, HABSBURG, 1788),
    "magic-flute": ClassicalWork("The Magic Flute", MOZART, HABSBURG, 1791),
    "swan-lake": ClassicalWork("Swan Lake", TCHAIKOVSKY, RUSSIA, 1876, 1875),
    "overture1812": ClassicalWork("1812 Overture", TCHAIKOVSKY, RUSSIA, 1880),
    "nutcracker": ClassicalWork("The Nutcracker", TCHAIKOVSKY, RUSSIA, 1892, 1891),
}
