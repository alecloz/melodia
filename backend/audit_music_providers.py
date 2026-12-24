import argparse
import csv
import json
import sqlite3
import time

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from backend.app.music.models import Track
from backend.app.music.service import MusicService
from backend.app.music.providers.zvuk import ZvukProvider
from backend.app.music.providers.yandex import YandexProvider
from backend.app.music.exceptions import (
    ProviderRateLimitError,
    ProviderConfigurationError,
)

DATABASE = Path("data/catalog.db")
REPORT = Path("reports/music_provider_audit.json")
CSV_REPORT = Path("reports/music_provider_audit.csv")
MISSING_REPORT = Path("reports/music_provider_missing.csv")

PROVIDERS = {
    "zvuk": ZvukProvider,
    "yandex": YandexProvider,
}


def load_tracks():
    rows = []

    with closing(sqlite3.connect(
        DATABASE.resolve().as_uri() + "?mode=ro",
        uri=True,
    )) as db:
        db.row_factory = sqlite3.Row

        records = db.execute("""
            SELECT s.country_key, s.year, s.position,
                   s.recording_id, s.artist, s.title,
                   r.payload
            FROM editorial_selection s
            JOIN recordings r USING (recording_id)
            WHERE s.year BETWEEN 1980 AND 2020
              AND s.country_key IN ('RU', 'US', 'ENGLAND')
            ORDER BY s.country_key, s.year, s.position
        """).fetchall()

        for item in records:
            payload = json.loads(item["payload"])

            release_year = payload.get("first_release_year")

            if release_year is None and not payload.get("popularity_year"):
                release_year = payload.get("release_year")

            rows.append({
                "country": item["country_key"],
                "year": item["year"],
                "position": item["position"],
                "recording_id": item["recording_id"],
                "artist": item["artist"],
                "title": item["title"],
                "release_year": release_year,
            })

    return rows


def identity(row):
    return tuple(row[key] for key in (
        "country", "year", "recording_id",
        "artist", "title", "release_year",
    ))


def classify(row):
    z = row.get("zvuk", {}).get("status", "PENDING")
    y = row.get("yandex", {}).get("status", "PENDING")

    if "ERROR" in (z, y):
        return "ERROR"

    if "PENDING" in (z, y):
        return "PENDING"

    if z == y == "FOUND":
        return "BOTH"

    if z == "FOUND":
        return "ZVUK_ONLY"

    if y == "FOUND":
        return "YANDEX_ONLY"

    return "NEITHER_FOUND"


def save_reports(rows):
    REPORT.parent.mkdir(parents=True, exist_ok=True)

    for row in rows:
        row["category"] = classify(row)

    summary = dict(Counter(row["category"] for row in rows))

    temporary = REPORT.with_suffix(".tmp")

    temporary.write_text(
        json.dumps({
            "period": "1980-2020",
            "total": len(rows),
            "summary": summary,
            "tracks": rows,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    temporary.replace(REPORT)

    fields = [
        "country", "year", "position",
        "recording_id", "artist", "title",
        "zvuk", "zvuk_url", "zvuk_error",
        "yandex", "yandex_url", "yandex_error",
        "category",
    ]

    for path, missing_only in (
        (CSV_REPORT, False),
        (MISSING_REPORT, True),
    ):
        with path.open(
            "w", encoding="utf-8-sig", newline=""
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=fields,
                delimiter=";",
            )

            writer.writeheader()

            for row in rows:
                if missing_only and row["category"] != "NEITHER_FOUND":
                    continue

                result = {
                    key: row.get(key, "")
                    for key in fields
                }

                for name in PROVIDERS:
                    check = row.get(name, {})

                    result[name] = check.get("status", "PENDING")
                    result[name + "_url"] = check.get("url", "")
                    result[name + "_error"] = check.get("error", "")

                writer.writerow(result)

    return summary


def check_provider(provider, track):
    hits = MusicService._select_sources(
        track,
        provider.search(track),
    )

    if not hits and isinstance(provider, YandexProvider):
        time.sleep(1)

        hits = MusicService._select_sources(
            track,
            provider.search_alternatives(track),
        )

    result = {
        "status": "FOUND" if hits else "NOT_FOUND",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "candidates": len(hits),
    }

    if hits:
        result.update({
            "url": hits[0].source_url,
            "embed_url": hits[0].embed_url,
            "matched_title": hits[0].title,
            "external_id": hits[0].external_id,
        })

    return result


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--limit", type=int)
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()

    rows = load_tracks()

    coverage = Counter(
        (row["country"], row["year"])
        for row in rows
    )

    gaps = [
        (country, year, coverage[(country, year)])
        for country in ("RU", "US", "ENGLAND")
        for year in range(1980, 2021)
        if coverage[(country, year)] != 3
    ]

    print("Period: 1980-2020")
    print(f"Tracks: {len(rows)}")
    print(f"Expected tracks: 369")
    print(f"Required provider checks: {len(rows) * 2}")

    for country in ("RU", "US", "ENGLAND"):
        count = sum(
            row["country"] == country for row in rows
        )
        print(f"{country}: {count}/123")

    if gaps:
        print("CATALOG COVERAGE ERRORS:")

        for country, year, count in gaps:
            print(f"{country} {year}: {count}/3")

        raise SystemExit(1)

    if args.dry_run:
        print("DRY RUN OK - no API requests")
        return

    if REPORT.exists() and not args.fresh:
        previous = json.loads(
            REPORT.read_text(encoding="utf-8")
        )

        saved = {
            identity(row): row
            for row in previous["tracks"]
        }

        for row in rows:
            old = saved.get(identity(row), {})

            for name in PROVIDERS:
                if name in old:
                    row[name] = old[name]

    target = rows[:args.limit] if args.limit else rows

    save_reports(rows)

    try:
        for name, provider_class in PROVIDERS.items():
            provider = provider_class(timeout=10)
            consecutive_errors = 0

            for index, row in enumerate(target, 1):
                if row.get(name, {}).get("status") in (
                    "FOUND", "NOT_FOUND"
                ):
                    continue

                track = Track(
                    artist=row["artist"],
                    title=row["title"],
                    release_year=row["release_year"],
                )

                pause = False

                try:
                    row[name] = check_provider(provider, track)
                    consecutive_errors = 0

                except Exception as error:
                    consecutive_errors += 1

                    row[name] = {
                        "status": "ERROR",
                        "error": type(error).__name__,
                        "checked_at": datetime.now(
                            timezone.utc
                        ).isoformat(),
                    }

                    pause = (
                        isinstance(error, (
                            ProviderRateLimitError,
                            ProviderConfigurationError,
                        ))
                        or consecutive_errors >= 3
                    )

                print(
                    f"[{name.upper()} {index}/{len(target)}] "
                    f"{row['country']} {row['year']} | "
                    f"{track.artist} - {track.title} | "
                    f"{row[name]['status']}",
                    flush=True,
                )

                save_reports(rows)

                if pause:
                    print(f"{name}: provider paused")
                    break

                time.sleep(max(args.delay, 1.0))

    finally:
        print("\nSUMMARY:")
        print(json.dumps(save_reports(rows), indent=2))

        print(f"\nFull report: {REPORT}")
        print(f"CSV report: {CSV_REPORT}")
        print(f"Missing tracks: {MISSING_REPORT}")


if __name__ == "__main__":
    main()