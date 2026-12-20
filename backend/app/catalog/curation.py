"""Find candidate releases and import reviewed original recordings."""
import argparse
import json
from pathlib import Path

import requests
from pydantic import Field

from backend.app.agents.contracts import AgentContract, EraRequest, NonEmptyString
from backend.app.catalog.repository import ApprovedPlayback, CatalogRepository, CatalogSource
from backend.app.catalog.research_sources import USER_AGENT
from backend.app.catalog.seed import seed_catalog


class ReviewedRecording(EraRequest):
    recording_id: NonEmptyString
    title: NonEmptyString
    artist: NonEmptyString
    review: NonEmptyString
    release: CatalogSource
    origin: CatalogSource
    playback: list[ApprovedPlayback] = Field(min_length=1)


def discover(era: EraRequest):
    territory = {"US": "US", "ENGLAND": "GB", "RU": "SU" if era.year < 1992 else "RU"}[era.country_key]
    query = f"country:{territory} AND firstreleasedate:[{era.year}-01-01 TO {era.year}-12-31]"
    response = requests.get(
        "https://musicbrainz.org/ws/2/recording",
        params={"query": query, "fmt": "json", "limit": 25},
        headers={"User-Agent": USER_AGENT}, timeout=(3, 10),
    )
    response.raise_for_status()
    return [{
        "title": item["title"],
        "artist_credit": [credit["name"] for credit in item.get("artist-credit", [])],
        "recording_first_release": item.get("first-release-date"),
        "recording": f"https://musicbrainz.org/recording/{item['id']}",
    } for item in response.json()["recordings"]]


def import_reviewed(path: Path, repository: CatalogRepository):
    rows = json.loads(path.read_text(encoding="utf-8"))
    reviewed = [ReviewedRecording.model_validate(row) for row in rows]
    if len({item.recording_id for item in reviewed}) != len(reviewed):
        raise ValueError("Duplicate recording ID")
    entries = []
    playback = {}
    for item in reviewed:
        entries.append((
            item.recording_id, item.country_key, item.year, item.artist, item.title,
            [("musicologist", source.title, str(source.url), item.review) for source in (item.release, item.origin)],
        ))
        playback[item.recording_id] = item.playback
    return seed_catalog(repository, entries, playback)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("discover")
    search.add_argument("country", choices=("RU", "ENGLAND", "US"))
    search.add_argument("year", type=int)
    load = commands.add_parser("import-reviewed")
    load.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "discover":
        print(json.dumps(discover(EraRequest(country_key=args.country, year=args.year)), ensure_ascii=False, indent=2))
    else:
        print(import_reviewed(args.path, CatalogRepository()))


if __name__ == "__main__":
    main()
