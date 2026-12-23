"""Discover editorial sources and export playback coverage without counting metadata as playback."""

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re
import subprocess
import time

from backend.app.catalog.curation import HELD, seed_builtin
from backend.app.catalog.editorial import seed_editorial
from backend.app.catalog.repository import ApprovedPlayback, CatalogRepository
from backend.app.music.exceptions import MusicProviderError
from backend.app.music.models import Track, Provider
from backend.app.music.factory import is_provider_enabled
from backend.app.music.providers.bandcamp import BandcampProvider
from backend.app.music.providers.rutube import RutubeProvider
from backend.app.music.providers.youtube import YouTubeProvider
from backend.app.music.service import MusicService


def editorial_eras(repository):
    return [era for era in repository.list_recorded_eras() if 1980 <= era.year <= 2020]


def priority(row):
    return (row["era_verified"], row["position"], row["year"] % 10, row["year"], row["country"])


def discover(repository, rows, budgets, region, paused):
    providers = {"bandcamp": BandcampProvider, "rutube": RutubeProvider, "youtube": YouTubeProvider}
    checks = Counter()
    for name in providers:
        if not is_provider_enabled(Provider(name)):
            continue
        if not budgets[name] or name in paused:
            continue
        try:
            provider = providers[name]()
        except MusicProviderError as exc:
            paused[name] = str(exc)
            continue
        provider_region = region if name == "youtube" else None
        for row in sorted(rows, key=priority):
            if not budgets[name]:
                break
            if row["playback"] == "verified" or any(check["provider"] == name for check in row["searches"]):
                continue
            track = Track(artist=row["artist"], title=row["title"])
            budgets[name] -= 1
            stage = "search"
            try:
                hits = MusicService._select_sources(
                    track, provider.search(track, region=provider_region, limit=10)
                    if name == "youtube" else provider.search(track),
                )
                stage = "videos.list" if name == "youtube" else "search"
                allowed = provider.embeddable_ids(hits, provider_region) if name == "youtube" else set()
            except MusicProviderError as exc:
                paused[name] = f"{stage}: {exc}"
                break
            sources = [
                ApprovedPlayback(provider=name, embed_url=hit.embed_url, source_url=hit.source_url,
                                 verification="embed_confirmed" if hit.external_id in allowed else "source_found",
                                 checked_on=date.today(),
                                 checked_region=provider_region or "provider metadata, viewer region unreported")
                for hit in hits if name != "youtube" or hit.external_id in allowed
            ]
            diagnostic = None if sources else (
                "provider_embed_or_region_restriction" if hits else "no_relevant_candidate"
            )
            repository.save_provider_search(row["recording_id"], name, provider_region or "", sources, diagnostic)
            checks[name] += 1
            if name != "bandcamp":
                time.sleep(0.25)
    return checks


def matrix(repository):
    rows = []
    summary = {}
    observations = repository.playback_observations()
    searches = repository.playback_searches()
    searched = {}
    for (recording, provider, region), (checked, diagnostic) in searches.items():
        searched.setdefault(recording, []).append(dict(provider=provider, region=region or None,
                                                       checked_on=checked, diagnostic=diagnostic))
    for era in editorial_eras(repository):
        counts = summary.setdefault(era.country_key, {"totals": Counter(), "decades": {}, "eras": Counter()})
        verified = 0
        decade = counts["decades"].setdefault(era.year // 10 * 10, Counter())
        start = len(rows)
        for position, item in enumerate(repository.find_recordings(era), 1):
            sources = item.approved_playback or []
            provider_checks = searched.get(item.recording_id, [])
            browser = [{**result, "environment": environment, "checked_on": checked.isoformat()}
                       for (recording, _, environment), (checked, result) in observations.items()
                       if item.recording_id == recording]
            successes = {result["embed_url"] for result in browser if result["status"] == "verified"}
            failures = {result["embed_url"] for result in browser if result["status"] == "failed"} - successes
            embedded = sum(source.verification != "source_found" and str(source.embed_url) not in failures
                           for source in sources)
            played = any(source.verification == "playback_verified" for source in sources)
            failed = bool(sources) and all(str(source.embed_url) in failures for source in sources) and not played
            verified += played
            for counter in (counts["totals"], decade):
                counter.update({"positions": 1, "sources": len(sources), "embeddable": embedded,
                                "verified": played, "failed": failed, "unverified": not (played or failed)})
            rows.append(dict(country=era.country_key, year=era.year, recording_id=item.recording_id,
                             position=position, searches=provider_checks,
                             artist=item.artist, title=item.title, sources=[s.model_dump(mode="json") for s in sources],
                             embeddable=embedded, playback="verified" if played else "failed" if failed else "unverified",
                             browser=browser, diagnostic=next((check["diagnostic"] for check in provider_checks
                                                              if check["provider"] == "youtube"), None),
                             alternative=len(sources) > 1))
        counts["eras"][verified] += 1
        for row in rows[start:]:
            row["era_verified"] = verified
    processed = {row["recording_id"] for row in rows if any(
        check["provider"] in {"youtube", "rutube"} for check in row["searches"])}
    return {"summary": summary, "online_search": {"processed": len(processed), "remaining": len(rows) - len(processed),
            "without_sources": sum(not row["sources"] for row in rows)}, "positions": rows}


def write_report(path, report):
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)


def verify(repository, report, path, limit, environment):
    if not all(
        is_provider_enabled(provider)
        for provider in (Provider.BANDCAMP, Provider.RUTUBE, Provider.YOUTUBE)
    ):
        return 0, "legacy_browser_audit_disabled"

    write_report(path, report)
    checks = 0
    with subprocess.Popen(
        ["node", "frontend/scripts/verify-playback.mjs", str(path), str(limit), environment],
        stdout=subprocess.PIPE, encoding="utf-8",
    ) as process:
        for line in process.stdout:
            result = json.loads(line)
            repository.save_playback_observations([result], environment)
            checks += 1
        if process.wait():
            return checks, "browser_process_failed"
    return checks, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/catalog.db")
    parser.add_argument("--discover", type=int, default=0, choices=range(101), metavar="0..100")
    parser.add_argument("--rutube", type=int, default=0, choices=range(370), metavar="0..369")
    parser.add_argument("--region", help="Optional two-letter YouTube viewing region")
    parser.add_argument("--verify", type=int, default=0, choices=range(370), metavar="0..369")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--browser-results", type=Path)
    parser.add_argument("--environment", help="Browser test network and region, if known")
    args = parser.parse_args()
    if args.region and not re.fullmatch(r"[A-Z]{2}", args.region):
        parser.error("--region requires a two-letter ISO country code")
    if args.verify and not args.report:
        parser.error("--verify requires --report")
    repository = CatalogRepository(args.db, held_ids=tuple(HELD))
    last_discovery = None
    if args.report and args.report.exists():
        previous = json.loads(args.report.read_text(encoding="utf-8-sig"))
        last_discovery = previous.get("last_discovery")
    existing = matrix(repository)
    if len(existing["positions"]) != 369 or not all(row["position"] <= 3 for row in existing["positions"]):
        seed_builtin(repository)
        seed_editorial(repository)
    if args.browser_results:
        if not args.environment:
            parser.error("--browser-results requires --environment")
        known = {(row["recording_id"], source["embed_url"]) for row in matrix(repository)["positions"]
                 for source in row["sources"]}
        rows = json.loads(args.browser_results.read_text(encoding="utf-8-sig"))
        if any((row["recording_id"], row["embed_url"]) not in known or
               row["status"] not in {"verified", "failed", "unverified"} for row in rows):
            parser.error("Browser results include an unknown source or status")
        repository.save_playback_observations(rows, args.environment)
    paused = {}
    budgets = {"youtube": args.discover, "rutube": args.rutube, "bandcamp": 369 if args.discover or args.rutube else 0}
    completed = discover(repository, matrix(repository)["positions"], budgets, args.region, paused)
    if args.discover or args.rutube:
        last_discovery = {"completed": dict(completed), "paused": dict(paused)}
    checked = 0
    if args.verify:
        checked, error = verify(repository, matrix(repository), args.report, args.verify,
                                args.environment or "Chrome headless, test network, region unreported")
        if error:
            paused["browser"] = error
    result = dict(completed=dict(completed), browser_attempts=checked, paused=paused, last_discovery=last_discovery,
                  **matrix(repository))
    write_report(args.report, result)
    if not args.report:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({key: value for key, value in result.items() if key != "positions"}, ensure_ascii=False))
    if paused:
        raise SystemExit(75)


if __name__ == "__main__":
    main()
