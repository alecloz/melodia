import sqlite3

from contextlib import closing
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


class ApprovedPlayback(AgentContract):
    provider: Literal["bandcamp", "rutube", "youtube"]
    embed_url: HttpUrl
    source_url: HttpUrl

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
        return self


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


class CatalogRepository:
    """SQLite-хранилище музыкального каталога."""

    def __init__(self, db_path: str = "data/catalog.db"):
        self.db_path = db_path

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
            """)

    def _connect(self):
        conn = sqlite3.connect(
            self.db_path,
            timeout=5,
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

    def find_recordings(
        self,
        request: EraRequest,
    ) -> list[CatalogRecording]:

        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT payload
                FROM recordings
                WHERE country_key = ?
                  AND release_year = ?
                ORDER BY recording_id
                """,
                (request.country_key, request.year),
            ).fetchall()

        return [
            CatalogRecording.model_validate_json(row[0])
            for row in rows
        ]

    def list_recorded_eras(self) -> list[EraRequest]:
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                """
                SELECT DISTINCT country_key, release_year
                FROM recordings
                ORDER BY country_key, release_year
                """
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
