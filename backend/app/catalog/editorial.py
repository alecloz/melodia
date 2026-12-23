"""Import the owner-approved popularity catalog without changing legacy rows."""

import json
import re
from pathlib import Path
from unicodedata import normalize

from backend.app.catalog.repository import CatalogRepository

SNAPSHOT = Path(__file__).with_name("editorial_1980_2020.json")
MARKETS = {"СССР и Россия": "RU", "США": "US", "Великобритания": "ENGLAND"}


def identity(artist, title):
    return tuple(re.sub(r"[\W_]+", "", normalize("NFKC", value).casefold().replace("ё", "е"))
                 for value in (artist, title))


def parse_markdown(path):
    markets = {}
    market = None
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("## "):
            market = MARKETS.get(line[3:].strip())
            if market:
                if market in markets:
                    raise ValueError(f"Duplicate market: {market}")
                markets[market] = {}
        if market and (match := re.fullmatch(r"- \*\*(\d{4})\*\* · (.+)", line.strip())):
            year, entries = match.groups()
            if year in markets[market]:
                raise ValueError(f"Duplicate year: {market} {year}")
            tracks = [entry.split(" — ", 1) for entry in entries.split(" · ")]
            markets[market][year] = tracks
    validate(markets)
    return markets


def validate(markets):
    years = {str(year) for year in range(1980, 2021)}
    if set(markets) != set(MARKETS.values()):
        raise ValueError("Unexpected editorial market coverage")
    for market, eras in markets.items():
        if set(eras) != years:
            raise ValueError(f"Unexpected editorial year coverage: {market}")
        for year, tracks in eras.items():
            if len(tracks) != 3 or any(len(track) != 2 or not all(track) for track in tracks):
                raise ValueError(f"Invalid track list: {market} {year}")
            if len({identity(*track) for track in tracks}) != 3:
                raise ValueError(f"Duplicate track: {market} {year}")


def seed_editorial(repository: CatalogRepository):
    markets = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    validate(markets)
    repository.set_editorial_selection(markets, identity)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/catalog.db")
    parser.add_argument("--markdown", type=Path, help="Regenerate the packaged snapshot from the owner file")
    args = parser.parse_args()
    if args.markdown:
        SNAPSHOT.write_text(json.dumps(parse_markdown(args.markdown), ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    from backend.app.catalog.curation import HELD, seed_builtin

    repository = CatalogRepository(args.db, held_ids=tuple(HELD))
    seed_builtin(repository)
    seed_editorial(repository)
