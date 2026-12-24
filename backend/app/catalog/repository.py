import json
import sqlite3

from contextlib import closing
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, field_validator, model_validator

from backend.app.agents.contracts import (
    AgentContract,
    Country,
    EraRequest,
    Evidence,
    NonEmptyString,
    Role,
    Year,
)


class CatalogSource(AgentContract):
    """Источник информации."""

    source_id: NonEmptyString
    title: NonEmptyString
    url: HttpUrl

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value.scheme != "https":
            raise ValueError("HTTPS is required")

        if value.username or value.password:
            raise ValueError("Credentials in URL are forbidden")

        return value


PlaybackVerification = Literal["source_found", "embed_confirmed", "playback_verified"]


class ApprovedPlayback(AgentContract):
    provider: Literal["yandex", "zvuk", "bandcamp", "rutube", "youtube"]
    embed_url: HttpUrl
    source_url: HttpUrl
    verification: PlaybackVerification = "source_found"
    checked_on: date | None = None
    checked_region: NonEmptyString | None = None

    @model_validator(mode="after")
    def validate_provider(self):
        expected = {
            "yandex": ("music.yandex.ru", "/iframe/track/"),
            "zvuk": ("zvuk.com", "/embed/track"),
            "bandcamp": ("bandcamp.com", "/EmbeddedPlayer/"),
            "rutube": ("rutube.ru", "/play/embed/"),
            "youtube": ("www.youtube.com", "/embed/"),
        }
        host, path = expected[self.provider]
        url = self.embed_url
        if (url.scheme != "https" or url.host != host or url.port != 443 or url.username or url.password
                or not (url.path or "").startswith(path)):
            raise ValueError("Expected an official provider embed URL")
        CatalogSource.validate_url(self.source_url)
        if self.verification != "source_found" and (not self.checked_on or not self.checked_region):
            raise ValueError("An embed or playback check needs a date and region")
        return self


class RecordingProvenance(AgentContract):
    first_release: NonEmptyString
    origin_region: Literal["US", "GB-ENG", "SU", "RU"]
    first_performance: NonEmptyString | None = None
    external_ids: dict[str, NonEmptyString] = Field(default_factory=dict)

    @field_validator("first_release", "first_performance")
    @classmethod
    def valid_release_date(cls, value):
        if value is None:
            return None
        if len(value) not in (4, 7, 10):
            raise ValueError("First release must be YYYY, YYYY-MM or YYYY-MM-DD")
        padded = value + {4: "-01-01", 7: "-01", 10: ""}[len(value)]
        if date.fromisoformat(padded).isoformat() != padded:
            raise ValueError("Invalid first release")
        return value


class CatalogRecording(AgentContract):
    """Музыкальная запись с подтверждающими материалами."""

    recording_id: NonEmptyString
    title: NonEmptyString
    artist: NonEmptyString
    country_key: Country
    release_year: Year
    popularity_year: Year | None = None
    first_release_year: Year | None = None

    evidence_ids: list[NonEmptyString]
    approved_playback: list[ApprovedPlayback] | None = None
    provenance: RecordingProvenance | None = None

    @model_validator(mode="after")
    def validate_provenance(self):
        if self.popularity_year is None and not self.evidence_ids:
            raise ValueError("A legacy recording needs evidence")
        if self.provenance is None:
            return self
        if int(self.provenance.first_release[:4]) != self.release_year:
            raise ValueError("First public release must match the catalog year")
        regions = {"US": {"US"}, "ENGLAND": {"GB-ENG"}, "RU": {"RU", "SU"}}
        allowed = {"RU"} if self.country_key == "RU" and self.release_year > 1991 else regions[self.country_key]
        if self.provenance.origin_region not in allowed:
            raise ValueError("Artist origin is outside the country scope")
        performance = self.provenance.first_performance
        if performance:
            release = self.provenance.first_release
            precision = min(len(performance), len(release))
            if performance[:precision] > release[:precision]:
                raise ValueError("First performance must precede or coincide with first release")
        return self


class CatalogRepository:
    """SQLite-хранилище музыкального каталога."""

    def __init__(
        self, db_path: str = "data/catalog.db", *, held_ids: tuple[str, ...] = (), readonly: bool = False,
    ):
        self.db_path = db_path
        self.held_ids = held_ids
        self.readonly = readonly
        if readonly:
            return

        Path(db_path).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with closing(self._connect()) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    source_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS evidence (
                    evidence_id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    country_key TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    FOREIGN KEY(source_id)
                        REFERENCES sources(source_id)
                );

                CREATE TABLE IF NOT EXISTS recordings (
                    recording_id TEXT PRIMARY KEY,
                    country_key TEXT NOT NULL,
                    release_year INTEGER NOT NULL,
                    payload TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_evidence_era
                ON evidence(country_key, year, role);

                CREATE INDEX IF NOT EXISTS idx_recordings_era
                ON recordings(country_key, release_year);
                CREATE TABLE IF NOT EXISTS editorial_selection (
                    country_key TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    recording_id TEXT NOT NULL REFERENCES recordings(recording_id),
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL,
                    PRIMARY KEY (country_key, year, position)
                );
                CREATE TABLE IF NOT EXISTS editorial_playback (
                    recording_id TEXT PRIMARY KEY REFERENCES recordings(recording_id),
                    checked_on TEXT NOT NULL,
                    sources TEXT NOT NULL,
                    diagnostic TEXT
                );
                CREATE TABLE IF NOT EXISTS playback_observations (
                    recording_id TEXT NOT NULL REFERENCES recordings(recording_id),
                    embed_url TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    checked_on TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (recording_id, embed_url, environment)
                );
                CREATE TABLE IF NOT EXISTS playback_provider_search (
                    recording_id TEXT NOT NULL REFERENCES recordings(recording_id),
                    provider TEXT NOT NULL,
                    region TEXT NOT NULL,
                    checked_on TEXT NOT NULL,
                    sources TEXT NOT NULL,
                    diagnostic TEXT,
                    PRIMARY KEY (recording_id, provider, region)
                );
                CREATE TABLE IF NOT EXISTS research_http_cache (
                    url TEXT PRIMARY KEY,
                    body TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_snapshots (
                    fingerprint TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS verified_research (
                    owner TEXT NOT NULL,
                    country_key TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    recording_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    context_version TEXT NOT NULL,
                    verification_version TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    stored_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (owner, country_key, year, recording_id, role, context_version, verification_version)
                );
                CREATE INDEX IF NOT EXISTS idx_verified_research_expiration ON verified_research(expires_at);
                CREATE TABLE IF NOT EXISTS research_documents (
                    scope TEXT, provider TEXT, query TEXT, version TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(scope, provider, query, version)
                );
                CREATE TABLE IF NOT EXISTS research_evidence (
                    scope TEXT, version TEXT, payload TEXT NOT NULL, PRIMARY KEY(scope, version)
                );
                CREATE TABLE IF NOT EXISTS research_runs (
                    owner TEXT, run_id TEXT, started_at INTEGER, version TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(owner, run_id)
                );
            """)

    def _connect(self):
        conn = sqlite3.connect(
            Path(self.db_path).absolute().as_uri() + "?mode=ro" if self.readonly else self.db_path,
            timeout=5,
            uri=self.readonly,
        )

        conn.execute("PRAGMA foreign_keys = ON")

        return conn

    def cached_document(self, url: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT body FROM research_http_cache WHERE url = ? AND expires_at > unixepoch()", (url,),
            ).fetchone()
        return row[0] if row else None

    def cache_document(self, url: str, body: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM research_http_cache WHERE expires_at <= unixepoch()")
            conn.execute(
                "INSERT OR REPLACE INTO research_http_cache VALUES (?, ?, unixepoch() + 86400)", (url, body),
            )

    def verified_research(self, owner, era, recording_id, context_version, verification_version, *, music_version=None):
        with closing(self._connect()) as conn:
            return conn.execute(
                """SELECT role, payload FROM verified_research
                   WHERE owner = ? AND country_key = ? AND year = ?
                     AND verification_version = ? AND expires_at <> 0
                     AND ((role = 'musicologist' AND recording_id = ? AND recording_id <> '' AND context_version = ?)
                          OR (role <> 'musicologist' AND recording_id = '' AND context_version = ?))""",
                (owner, era.country_key or era.work_id, era.year, verification_version, recording_id,
                 music_version or context_version, context_version),
            ).fetchall()

    def clear_verified_research(
        self,
        owner: str,
        country_key: str | None = None,
        year: int | None = None,
    ) -> int:
        """Delete cached research belonging to one owner."""
        if not owner:
            raise ValueError("Owner is required")

        if (country_key is None) != (year is None):
            raise ValueError("Country and year must be provided together")

        if country_key is not None:
            if country_key not in {"RU", "US", "ENGLAND"}:
                raise ValueError("Unsupported country")
            if type(year) is not int or not 1980 <= year <= 2020:
                raise ValueError("Unsupported year")

        with closing(self._connect()) as conn, conn:
            if country_key is None:
                cursor = conn.execute(
                    "DELETE FROM verified_research WHERE owner = ?",
                    (owner,),
                )
            else:
                cursor = conn.execute(
                    """DELETE FROM verified_research
                       WHERE owner = ? AND country_key = ? AND year = ?""",
                    (owner, country_key, year),
                )
            return cursor.rowcount

    def store_verified_research(self, owner, era, context_version, verification_version, entries, started_at, *, music_version=None):
        if not entries:
            return
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                """INSERT INTO verified_research VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, -1)
                   ON CONFLICT DO UPDATE SET payload = excluded.payload, stored_at = excluded.stored_at,
                   expires_at = -1 WHERE excluded.stored_at >= verified_research.stored_at
                   AND (verified_research.expires_at = 0 OR json_extract(excluded.payload, '$.complete')
                        >= json_extract(verified_research.payload, '$.complete'))""",
                ((owner, era.country_key or era.work_id, era.year, recording_id, role,
                  (music_version or context_version) if role == "musicologist" else context_version, verification_version,
                  payload, started_at) for recording_id, role, payload in entries),
            )

    def invalidate_verified_role(self, owner, era, role, recording_id=None):
        """Mark just one owner's category stale, preserving its history and public documents."""
        key = (recording_id or getattr(era, "work_id", None)) if role == "musicologist" else ""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """UPDATE verified_research SET expires_at = 0
                   WHERE owner=? AND country_key=? AND year=? AND recording_id=? AND role=?""",
                (owner, era.country_key or era.work_id, era.year, key, role),
            )

    def has_snapshot(self, fingerprint: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT 1 FROM catalog_snapshots WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return row is not None

    def mark_snapshot(self, fingerprint: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO catalog_snapshots VALUES (?)", (fingerprint,))

    def add_source(self, source: CatalogSource):
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO sources VALUES (?, ?)",
                (
                    source.source_id,
                    source.model_dump_json(),
                ),
            )

    def get_source(
        self,
        source_id: str,
    ) -> CatalogSource | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT payload FROM sources WHERE source_id = ?",
                (source_id,),
            ).fetchone()

        if row is None:
            return None

        return CatalogSource.model_validate_json(row[0])

    def add_evidence(self, evidence: Evidence):
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO evidence
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.evidence_id,
                    evidence.source_id,
                    evidence.country_key,
                    evidence.year,
                    evidence.role,
                    evidence.model_dump_json(),
                ),
            )

    def add_recording(self, recording: CatalogRecording):
        with closing(self._connect()) as conn, conn:

            for evidence_id in recording.evidence_ids:
                row = conn.execute(
                    """
                    SELECT country_key, year, role
                    FROM evidence
                    WHERE evidence_id = ?
                    """,
                    (evidence_id,),
                ).fetchone()

                expected = (
                    recording.country_key,
                    recording.release_year,
                    "musicologist",
                )

                if row != expected:
                    raise ValueError(
                        "Missing or incompatible evidence"
                    )

            conn.execute(
                """
                INSERT INTO recordings
                VALUES (?, ?, ?, ?)
                """,
                (
                    recording.recording_id,
                    recording.country_key,
                    recording.release_year,
                    recording.model_dump_json(),
                ),
            )

    def seed_recordings(self, bundle, *, refresh_playback=False):
        """Insert a validated seed atomically, accepting identical rows from older databases."""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            for recording, materials in bundle:
                for source, evidence in materials:
                    self._seed_row(conn, "sources", source.source_id, source, (source.source_id,))
                    self._seed_row(conn, "evidence", evidence.evidence_id, evidence, (
                        evidence.evidence_id, evidence.source_id, evidence.country_key, evidence.year, evidence.role,
                    ))
                row = conn.execute("SELECT payload FROM recordings WHERE recording_id = ?",
                                   (recording.recording_id,)).fetchone()
                if row and refresh_playback:
                    current = CatalogRecording.model_validate_json(row[0])
                    if current.model_copy(update={"approved_playback": recording.approved_playback}) != recording:
                        raise ValueError(f"recordings conflict for {recording.recording_id}")
                    if current.approved_playback != recording.approved_playback:
                        conn.execute("UPDATE recordings SET payload = ? WHERE recording_id = ?",
                                     (recording.model_dump_json(), recording.recording_id))
                else:
                    self._seed_row(conn, "recordings", recording.recording_id, recording, (
                        recording.recording_id, recording.country_key, recording.release_year,
                    ))

    @staticmethod
    def _seed_row(conn, table, row_id, model, columns):
        # Table and column names are supplied only by seed_recordings.
        key = {"sources": "source_id", "evidence": "evidence_id", "recordings": "recording_id"}[table]
        existing = conn.execute(f"SELECT payload FROM {table} WHERE {key} = ?", (row_id,)).fetchone()
        if existing:
            if type(model).model_validate_json(existing[0]) != model:
                raise ValueError(f"{table} conflict for {row_id}")
            return
        placeholders = ", ".join("?" for _ in range(len(columns) + 1))
        conn.execute(f"INSERT INTO {table} VALUES ({placeholders})", (*columns, model.model_dump_json()))

    def set_editorial_selection(self, markets, identity):
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            scoped = {}
            playback = {}
            release_years = {}
            music_evidence = {}
            for (payload,) in conn.execute("SELECT payload FROM recordings ORDER BY recording_id"):
                item = CatalogRecording.model_validate_json(payload)
                if item.popularity_year is not None or item.recording_id in self.held_ids:
                    continue
                key = identity(item.artist, item.title)
                scoped.setdefault((item.country_key, item.release_year, key), item)
                if item.provenance:
                    release_years.setdefault(key, set()).add(int(item.provenance.first_release[:4]))
                for source in item.approved_playback or ():
                    playback.setdefault(key, {}).setdefault(str(source.embed_url), source)
                music_evidence.setdefault(key, {}).update({evidence_id: None for evidence_id in item.evidence_ids})
            for (country, year, artist, title, payload) in conn.execute(
                """SELECT s.country_key, s.year, s.artist, s.title, r.payload
                   FROM editorial_selection s JOIN recordings r USING (recording_id)"""
            ):
                scoped.setdefault((country, year, identity(artist, title)), CatalogRecording.model_validate_json(payload))
            conn.execute("DELETE FROM editorial_selection")
            for country, eras in markets.items():
                for year_text, tracks in eras.items():
                    year = int(year_text)
                    for position, (artist, title) in enumerate(tracks, 1):
                        key = identity(artist, title)
                        item = scoped.get((country, year, key))
                        if item is None or item.popularity_year is not None:
                            suffix = sha256(repr(key).encode()).hexdigest()[:20]
                            recording_id = item.recording_id if item else f"editorial-{country.lower()}-{year}-{suffix}"
                            evidence_ids = list(item.evidence_ids) if item else []
                            for evidence_id in music_evidence.get(key, {}):
                                existing = conn.execute("SELECT payload FROM evidence WHERE evidence_id = ?",
                                                        (evidence_id,)).fetchone()
                                if not existing:
                                    continue
                                evidence = Evidence.model_validate_json(existing[0])
                                evidence_suffix = sha256(evidence_id.encode()).hexdigest()[:16]
                                scoped_id = f"{recording_id}-e-{evidence_suffix}"
                                if scoped_id in evidence_ids:
                                    continue
                                evidence = evidence.model_copy(update={"evidence_id": scoped_id, "country_key": country,
                                    "year": year, "music_recording_id": recording_id if evidence.music_entity else None})
                                self._seed_row(conn, "evidence", scoped_id, evidence, (
                                    scoped_id, evidence.source_id, country, year, evidence.role,
                                ))
                                evidence_ids.append(scoped_id)
                            if item is None:
                                item = CatalogRecording(
                                    recording_id=recording_id,
                                    artist=artist, title=title, country_key=country, release_year=year,
                                    popularity_year=year, evidence_ids=evidence_ids,
                                    first_release_year=(next(iter(release_years[key]))
                                                        if len(release_years.get(key, ())) == 1 else None),
                                    approved_playback=list(playback.get(key, {}).values()) or None,
                                )
                                conn.execute("INSERT OR IGNORE INTO recordings VALUES (?, ?, ?, ?)",
                                             (item.recording_id, country, year, item.model_dump_json()))
                            elif evidence_ids != item.evidence_ids:
                                item = item.model_copy(update={"evidence_ids": evidence_ids})
                                conn.execute("UPDATE recordings SET payload = ? WHERE recording_id = ?",
                                             (item.model_dump_json(), item.recording_id))
                        conn.execute("INSERT INTO editorial_selection VALUES (?, ?, ?, ?, ?, ?)",
                                     (country, year, position, item.recording_id, artist, title))

    def playback_check(self, recording_id):
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT checked_on, sources, diagnostic FROM editorial_playback WHERE recording_id = ?",
                               (recording_id,)).fetchone()
        if row:
            return date.fromisoformat(row[0]), [
                ApprovedPlayback.model_validate(item) for item in json.loads(row[1])
            ], row[2]
        return None

    def save_playback_check(self, recording_id, sources, diagnostic=None):
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO editorial_playback VALUES (?, ?, ?, ?)", (
                recording_id, date.today().isoformat(),
                json.dumps([source.model_dump(mode="json") for source in sources]), diagnostic,
            ))

    def save_provider_search(self, recording_id, provider, region, sources, diagnostic=None):
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO playback_provider_search VALUES (?, ?, ?, ?, ?, ?)", (
                recording_id, provider, region, date.today().isoformat(),
                json.dumps([source.model_dump(mode="json") for source in sources]), diagnostic,
            ))

    def playback_searches(self):
        with closing(self._connect()) as conn:
            legacy = {(recording, "youtube", "US"): (checked, diagnostic)
                      for recording, checked, diagnostic in conn.execute(
                          "SELECT recording_id, checked_on, diagnostic FROM editorial_playback")}
            legacy.update({(recording, provider, region): (checked, diagnostic)
                           for recording, provider, region, checked, diagnostic in conn.execute(
                               """SELECT recording_id, provider, region, checked_on, diagnostic
                                  FROM playback_provider_search""")})
            return legacy

    def save_playback_observations(self, rows, environment):
        with closing(self._connect()) as conn, conn:
            conn.executemany("INSERT OR REPLACE INTO playback_observations VALUES (?, ?, ?, ?, ?)", [
                (row["recording_id"], row["embed_url"], environment, date.today().isoformat(), json.dumps(row))
                for row in rows
            ])

    def playback_observations(self):
        with closing(self._connect()) as conn:
            return {(recording, url, environment): (date.fromisoformat(checked), json.loads(payload))
                    for recording, url, environment, checked, payload
                    in conn.execute("SELECT * FROM playback_observations")}

    def find_recordings(
        self,
        request: EraRequest,
    ) -> list[CatalogRecording]:

        with closing(self._connect()) as conn:
            if not self.readonly:
                editorial = conn.execute(
                    """SELECT r.payload, s.artist, s.title, p.sources
                       FROM editorial_selection s JOIN recordings r USING (recording_id)
                       LEFT JOIN editorial_playback p USING (recording_id)
                       WHERE s.country_key = ? AND s.year = ? ORDER BY s.position""",
                    (request.country_key, request.year),
                ).fetchall()
                if editorial:
                    provider_sources = {}
                    for recording_id, payload in conn.execute(
                        """SELECT p.recording_id, p.sources FROM playback_provider_search p
                           JOIN editorial_selection s USING (recording_id)
                           WHERE s.country_key = ? AND s.year = ? ORDER BY p.checked_on DESC""",
                        (request.country_key, request.year),
                    ):
                        provider_sources.setdefault(recording_id, []).extend(json.loads(payload))
                    observations = {}
                    for recording_id, embed_url, environment, checked, payload in conn.execute(
                        """SELECT o.* FROM playback_observations o JOIN editorial_selection s USING (recording_id)
                           WHERE s.country_key = ? AND s.year = ? ORDER BY o.checked_on DESC""",
                        (request.country_key, request.year),
                    ):
                        if json.loads(payload)["status"] == "verified":
                            observations.setdefault((recording_id, embed_url), (checked, environment))
                    result = []
                    for payload, artist, title, extra in editorial:
                        item = CatalogRecording.model_validate_json(payload)
                        sources = {str(source.embed_url): source for source in item.approved_playback or ()}
                        for row in [*provider_sources.get(item.recording_id, ()), *json.loads(extra or "[]")]:
                            source = ApprovedPlayback.model_validate(row)
                            sources.setdefault(str(source.embed_url), source)
                        for url, source in sources.items():
                            if check := observations.get((item.recording_id, url)):
                                sources[url] = source.model_copy(update={"verification": "playback_verified",
                                    "checked_on": date.fromisoformat(check[0]), "checked_region": check[1]})
                        result.append(item.model_copy(update={"artist": artist, "title": title,
                            "popularity_year": request.year,
                            "first_release_year": int(item.provenance.first_release[:4])
                            if item.provenance else item.first_release_year,
                            "approved_playback": list(sources.values()) or None}))
                    return result
            rows = conn.execute(
                """
                SELECT recording_id, payload
                FROM recordings
                WHERE country_key = ?
                  AND release_year = ?
                ORDER BY recording_id
                """,
                (request.country_key, request.year),
            ).fetchall()

        recordings = [
            CatalogRecording.model_validate_json(payload)
            for recording_id, payload in rows if recording_id not in self.held_ids
        ]
        return sorted(recordings, key=lambda item: (
            not any(source.verification == "playback_verified" for source in item.approved_playback or []),
            not item.approved_playback, item.approved_playback is not None,
        ))

    def get_favorite_recording(self, recording_id: str) -> dict | None:
        if recording_id in self.held_ids:
            return None

        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT payload FROM recordings WHERE recording_id = ?",
                (recording_id,),
            ).fetchone()

            if row is None:
                return None

            item = CatalogRecording.model_validate_json(row[0])

            result = {
                "recording_id": item.recording_id,
                "title": item.title,
                "artist": item.artist,
                "country_key": item.country_key,
                "year": item.popularity_year or item.release_year,
            }

            if not self.readonly:
                editorial = conn.execute("""
                    SELECT artist, title, country_key, year
                    FROM editorial_selection
                    WHERE recording_id = ?
                    ORDER BY year
                    LIMIT 1
                """, (recording_id,)).fetchone()

                if editorial:
                    result.update(
                        artist=editorial[0],
                        title=editorial[1],
                        country_key=editorial[2],
                        year=editorial[3],
                    )

            return result

    def list_recorded_eras(self) -> list[EraRequest]:
        with closing(self._connect()) as conn, conn:
            hidden = ", ".join("?" for _ in self.held_ids)
            where = f"WHERE recording_id NOT IN ({hidden})" if hidden else ""
            rows = conn.execute(
                f"""
                SELECT DISTINCT country_key, release_year
                FROM recordings
                {where}
                ORDER BY country_key, release_year
                """, self.held_ids,
            ).fetchall()
        return [EraRequest(country_key=country, year=year) for country, year in rows]

    def find_evidence(
        self,
        request: EraRequest,
        role: Role,
    ) -> list[Evidence]:

        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT payload
                FROM evidence
                WHERE country_key = ?
                  AND year = ?
                  AND role = ?
                ORDER BY evidence_id
                """,
                (
                    request.country_key,
                    request.year,
                    role,
                ),
            ).fetchall()

        return [
            Evidence.model_validate_json(row[0])
            for row in rows
        ]
