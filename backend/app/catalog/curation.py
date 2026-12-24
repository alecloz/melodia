"""Discover candidates and load the independently sourced catalog snapshot."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError

from backend.app.agents.contracts import EraRequest, NonEmptyString
from backend.app.catalog.discovery import DiscoveryPaused, MusicBrainzDiscovery, normalized
from backend.app.catalog.repository import ApprovedPlayback, CatalogRecording, CatalogRepository, CatalogSource, RecordingProvenance
from backend.app.catalog.seed import APPROVED_PLAYBACK, SEED_DATA, seed_catalog


SNAPSHOT = Path(__file__).with_name("reviewed_recordings.json")
CHECKPOINT = Path("data/.cache/catalog-progress.json")
CACHE = Path("data/.cache/catalog-discovery.db")
COUNTRIES = ("RU", "ENGLAND", "US")
HELD = {"kino-1988": "conflicting_first_release_years_1987_1988"}
LocalId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]


class ReviewedRecording(EraRequest):
    recording_id: LocalId
    title: NonEmptyString
    artist: NonEmptyString
    version: Literal["original"]
    provenance: RecordingProvenance
    release: CatalogSource
    release_note: NonEmptyString
    origin: CatalogSource
    origin_note: NonEmptyString
    popularity: CatalogSource | None = None
    playback: list[ApprovedPlayback] = Field(default_factory=list)
    conflicting_sources: list[CatalogSource] = Field(default_factory=list)

    def recording(self):
        return CatalogRecording(
            recording_id=self.recording_id, title=self.title, artist=self.artist,
            country_key=self.country_key, release_year=self.year, evidence_ids=[self.release.source_id],
            provenance=self.provenance, approved_playback=self.playback,
        )


class CandidateQuery(EraRequest):
    title: NonEmptyString
    artist: NonEmptyString


def all_eras():
    return [EraRequest(country_key=country, year=year) for country in COUNTRIES for year in range(1980, 2021)]


def identity(artist, title):
    return normalized(artist), normalized(title)


def recording_keys(provenance):
    return {(namespace, key) for namespace, key in provenance.external_ids.items()
            if namespace in {"musicbrainz_recording", "wikidata", "isrc"}}


def review_rows(rows, repository):
    accepted = []
    rejected = []
    needs_review = []
    known = {}
    for recording_id, _, _, artist, title, _ in SEED_DATA:
        known[identity(artist, title)] = recording_id
    external = {}
    if repository is not None:
        for era in repository.list_recorded_eras():
            for record in repository.find_recordings(era):
                known[identity(record.artist, record.title)] = record.recording_id
                if record.provenance:
                    external.update({key: record.recording_id for key in recording_keys(record.provenance)})
    ids = {row[0] for row in SEED_DATA}
    for index, row in enumerate(rows, start=1):
        try:
            item = ReviewedRecording.model_validate(row)
            item.recording()
        except ValidationError as error:
            rejected.append({"row": index, "reason": "invalid_recording", "errors": [
                {"field": ".".join(map(str, problem["loc"])), "message": problem["msg"]}
                for problem in error.errors(include_input=False)
            ]})
            continue
        if item.conflicting_sources:
            needs_review.append({
                "recording_id": item.recording_id, "reason": "conflicting_release_or_origin",
                "sources": [str(source.url) for source in item.conflicting_sources],
            })
            continue
        name = identity(item.artist, item.title)
        keys = recording_keys(item.provenance)
        if (item.recording_id in ids or known.get(name, item.recording_id) != item.recording_id
                or any(external.get(key, item.recording_id) != item.recording_id for key in keys)):
            rejected.append({"row": index, "reason": "duplicate", "recording_id": item.recording_id})
            continue
        ids.add(item.recording_id)
        known[name] = item.recording_id
        external.update({key: item.recording_id for key in keys})
        accepted.append(item)
    return accepted, rejected, needs_review


def reviewed_data(path):
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("Expected a JSON array")
    return rows


def load_reviewed(items, repository, *, refresh_playback=False):
    entries = []
    for item in items:
        entries.append((
            item.recording_id, item.country_key, item.year, item.artist, item.title,
            [
                ("musicologist", item.release.title, str(item.release.url), item.release_note, "recording"),
                ("musicologist", item.origin.title, str(item.origin.url), item.origin_note, "artist"),
            ],
        ))
    seed_catalog(repository, entries, {item.recording_id: item.playback for item in items},
                 {item.recording_id: item.provenance for item in items}, refresh_playback=refresh_playback)


def seed_builtin(repository):
    snapshot = SNAPSHOT.read_bytes()
    legacy = json.dumps([SEED_DATA, APPROVED_PLAYBACK, HELD], sort_keys=True).encode()
    fingerprint = sha256(legacy + snapshot).hexdigest()
    if repository.has_snapshot(fingerprint):
        return
    accepted, rejected, needs_review = review_rows(json.loads(snapshot), None)

    existing = {}
    for era in repository.list_recorded_eras():
        for record in repository.find_recordings(era):
            existing[record.recording_id] = record

    for item in accepted:
        record = existing.get(item.recording_id)
        if record is not None and (
            identity(record.artist, record.title)
            != identity(item.artist, item.title)
            or record.country_key != item.country_key
        ):
            raise ValueError(
                f"Packaged recording identity conflict: {item.recording_id}"
            )
    if rejected or needs_review:
        raise ValueError("The packaged catalog contains invalid, duplicate or unreviewed entries")
    seed_catalog(repository, [entry for entry in SEED_DATA if entry[0] not in HELD], refresh_playback=True)
    load_reviewed(accepted, repository, refresh_playback=True)
    repository.mark_snapshot(fingerprint)


def import_reviewed(path, repository, *, dry_run=False, refresh_playback=False):
    accepted, rejected, needs_review = review_rows(reviewed_data(path), repository)
    if not dry_run:
        load_reviewed(accepted, repository, refresh_playback=refresh_playback)
    return {
        "accepted": len(accepted),
        "duplicates": sum(row["reason"] == "duplicate" for row in rejected),
        "rejected": rejected, "needs_review": needs_review, "dry_run": dry_run,
    }


def catalog_stats(repository):
    by_era = {}
    playback_status = Counter()
    playback_sources = Counter()
    verified_by_decade = {country: Counter() for country in COUNTRIES}
    for era in repository.list_recorded_eras():
        records = repository.find_recordings(era)
        by_era[(era.country_key, era.year)] = len(records)
        for record in records:
            sources = record.approved_playback or []
            checks = {source.verification for source in sources}
            playback_status["source_found"] += bool(checks)
            playback_status["embed_confirmed"] += bool(checks & {"embed_confirmed", "playback_verified"})
            playback_status["playback_verified"] += "playback_verified" in checks
            for source in sources:
                playback_sources["source_found"] += 1
                playback_sources["embed_confirmed"] += source.verification != "source_found"
                playback_sources["playback_verified"] += source.verification == "playback_verified"
            if "playback_verified" in checks:
                verified_by_decade[era.country_key][era.year // 10 * 10] += 1
    coverage = Counter(min(count, 5) for count in by_era.values())
    return {
        "validated": sum(by_era.values()), "held": HELD, "playback": dict(playback_status),
        "playback_sources": dict(playback_sources),
        "verified_playback_by_decade": {
            country: {decade: counts[decade] for decade in range(1980, 2021, 10)}
            for country, counts in verified_by_decade.items()
        },
        "filled_eras": len(by_era), "total_eras": 123,
        "by_count": {str(count): coverage[count] for count in range(1, 6)},
        "by_country": {
            country: {
                "filled": sum(key == country for key, _ in by_era),
                "recordings": sum(count for (key, _), count in by_era.items() if key == country),
                "missing": [year for year in range(1980, 2021) if (country, year) not in by_era],
            } for country in COUNTRIES
        },
    }


def write_checkpoint(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        json.dump(state, output, ensure_ascii=False, indent=2)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def discover_batch(client, jobs, checkpoint, *, limit, dry_run=False):
    state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {}
    completed = 0
    failure = None
    for job in jobs:
        if completed >= limit:
            break
        key = job.model_dump_json()
        if key in state:
            continue
        try:
            candidates = client.discover(job, **job.model_dump(include={"title", "artist"}))
        except DiscoveryPaused as error:
            failure = str(error)
            break
        state[key] = candidates
        completed += 1
        if not dry_run:
            write_checkpoint(checkpoint, state)
    totals = Counter(item["status"] for candidates in state.values() for item in candidates)
    return {"completed_this_run": completed, "checkpoints": len(state), "candidates": dict(totals), "paused": failure}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("discover")
    search.add_argument("country", choices=COUNTRIES)
    search.add_argument("year", type=int)
    batch = commands.add_parser("discover-batch")
    batch.add_argument("--country", choices=COUNTRIES)
    batch.add_argument("--candidates", type=Path, help="JSON array with country_key, year, title and artist")
    batch.add_argument("--checkpoint", type=Path, default=CHECKPOINT)
    batch.add_argument("--limit", type=int, default=12)
    batch.add_argument("--dry-run", action="store_true")
    load = commands.add_parser("import-reviewed")
    load.add_argument("path", type=Path, nargs="?", default=SNAPSHOT)
    load.add_argument("--db", default="data/catalog.db")
    load.add_argument("--dry-run", action="store_true")
    load.add_argument("--refresh-playback", action="store_true", help="Update playback for unchanged recordings")
    report = commands.add_parser("stats")
    report.add_argument("--db", default="data/catalog.db")
    args = parser.parse_args()
    if args.command == "discover":
        client = MusicBrainzDiscovery(CatalogRepository(str(CACHE)))
        try:
            result = client.discover(EraRequest(country_key=args.country, year=args.year))
        except DiscoveryPaused as error:
            result = {"paused": str(error)}
    elif args.command == "discover-batch":
        if not 1 <= args.limit <= 123:
            parser.error("--limit must be in 1..123")
        jobs = ([CandidateQuery.model_validate(row) for row in reviewed_data(args.candidates)]
                if args.candidates else all_eras())
        jobs = [job for job in jobs if args.country is None or job.country_key == args.country]
        if args.dry_run:
            with tempfile.TemporaryDirectory() as temporary:
                client = MusicBrainzDiscovery(CatalogRepository(str(Path(temporary) / "cache.db")))
                result = discover_batch(client, jobs, args.checkpoint, limit=args.limit, dry_run=True)
        else:
            client = MusicBrainzDiscovery(CatalogRepository(str(CACHE)))
            result = discover_batch(client, jobs, args.checkpoint, limit=args.limit)
    elif args.command == "import-reviewed":
        repository = (CatalogRepository(args.db, held_ids=tuple(HELD), readonly=args.dry_run)
                      if Path(args.db).exists() or not args.dry_run else None)
        result = import_reviewed(args.path, repository, dry_run=args.dry_run, refresh_playback=args.refresh_playback)
    else:
        repository = CatalogRepository(args.db, held_ids=tuple(HELD))
        seed_builtin(repository)
        result = catalog_stats(repository)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("paused"):
        raise SystemExit(75)


if __name__ == "__main__":
    main()
