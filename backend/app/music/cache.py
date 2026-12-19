import json
import sqlite3
import time

from contextlib import closing
from pathlib import Path
from typing import Any


class MusicCache:
    """SQLite-кэш музыкальных данных с поддержкой TTL."""

    def __init__(
        self,
        db_path: str = "data/music_cache.db",
        ttl: int = 86400,
    ):
        if ttl <= 0:
            raise ValueError("TTL must be positive")

        self.db_path = db_path
        self.ttl = ttl

        Path(db_path).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with closing(self._connect()) as conn, conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS music_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        """Создаёт подключение к базе данных."""
        return sqlite3.connect(
            self.db_path,
            timeout=5,
        )

    def get(self, key: str) -> Any | None:
        """Возвращает данные, если срок хранения не истёк."""

        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                """
                SELECT payload
                FROM music_cache
                WHERE cache_key = ?
                  AND expires_at > ?
                """,
                (key, time.time()),
            ).fetchone()

        if row is None:
            return None

        return json.loads(row[0])

    def set(self, key: str, value: Any) -> None:
        """Сохраняет или обновляет данные."""

        payload = json.dumps(
            value,
            ensure_ascii=False,
        )

        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO music_cache
                    (cache_key, payload, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    expires_at = excluded.expires_at
                """,
                (
                    key,
                    payload,
                    time.time() + self.ttl,
                ),
            )

    def cleanup(self) -> int:
        """Удаляет записи с истёкшим сроком хранения."""

        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                """
                DELETE FROM music_cache
                WHERE expires_at <= ?
                """,
                (time.time(),),
            )

            return cursor.rowcount