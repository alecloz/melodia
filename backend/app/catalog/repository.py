import sqlite3

from contextlib import closing
from datetime import date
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
    provider: Literal["bandcamp", "rutube", "youtube"]
    embed_url: HttpUrl
    source_url: HttpUrl
    verification: PlaybackVerification = "source_found"
    checked_on: date | None = None
    checked_region: NonEmptyString | None = None

    @model_validator(mode="after")
    def validate_provider(self):
        expected = {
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

    evidence_ids: list[NonEmptyString] = Field(
        min_length=1
    )
    approved_playback: list[ApprovedPlayback] | None = None
    provenance: RecordingProvenance | None = None

    @model_validator(mode="after")
    def validate_provenance(self):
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
                CREATE TABLE IF NOT EXISTS research_http_cache (
                    url TEXT PRIMARY KEY,
                    body TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_snapshots (
                    fingerprint TEXT PRIMARY KEY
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

    def find_recordings(
        self,
        request: EraRequest,
    ) -> list[CatalogRecording]:

        with closing(self._connect()) as conn:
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
        return sorted(recordings, key=lambda item: (not item.approved_playback, item.approved_playback is not None))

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
