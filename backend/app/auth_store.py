import sqlite3
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe


LOGIN_MAX_AGE = 600
SESSION_MAX_AGE = 86400


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Profile:
    name: str
    picture: str | None


class AuthStore:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    google_subject TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    picture TEXT
                );
                CREATE TABLE IF NOT EXISTS favorites (
                    google_subject TEXT NOT NULL
                        REFERENCES users(google_subject) ON DELETE CASCADE,
                    recording_id TEXT NOT NULL,
                    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
                    PRIMARY KEY (google_subject, recording_id)
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    session_digest TEXT PRIMARY KEY NOT NULL,
                    google_subject TEXT NOT NULL REFERENCES users(google_subject),
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE TABLE IF NOT EXISTS login_attempts (
                    browser_digest TEXT PRIMARY KEY NOT NULL,
                    state_digest TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    verifier TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_sessions (
                    browser_digest TEXT PRIMARY KEY NOT NULL,
                    session_digest TEXT NOT NULL REFERENCES sessions(session_digest) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS login_sessions_session ON login_sessions(session_digest);
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def begin_login(self, state: str, nonce: str, verifier: str) -> str:
        browser = token_urlsafe(32)
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM login_attempts WHERE expires_at <= unixepoch()")
            db.execute("INSERT INTO login_attempts VALUES (?, ?, ?, ?, unixepoch() + ?)",
                       (_digest(browser), _digest(state), nonce, verifier, LOGIN_MAX_AGE))
        return browser

    def claim_login(self, browser: str, state: str) -> tuple[str, str] | None:
        with closing(self._connect()) as db, db:
            # Keep the claimed row so logout can revoke it while Google's token request is in flight.
            return db.execute("""
                UPDATE login_attempts SET state_digest = ''
                WHERE browser_digest = ? AND state_digest = ? AND expires_at > unixepoch()
                RETURNING nonce, verifier
            """, (_digest(browser), _digest(state))).fetchone()

    def finish_login(self, browser: str, previous: str, subject: str, profile: Profile) -> str | None:
        session = token_urlsafe(32)
        with closing(self._connect()) as db, db:
            claimed = db.execute("""
                DELETE FROM login_attempts
                WHERE browser_digest = ? AND state_digest = '' AND expires_at > unixepoch()
                RETURNING 1
            """, (_digest(browser),)).fetchone()
            if claimed is None:
                return None
            db.execute("""
                INSERT INTO users VALUES (?, ?, ?)
                ON CONFLICT(google_subject) DO UPDATE SET name = excluded.name, picture = excluded.picture
            """, (subject, profile.name, profile.picture))
            db.execute("DELETE FROM sessions WHERE expires_at <= unixepoch() OR session_digest = ?",
                       (_digest(previous),))
            db.execute("INSERT INTO sessions VALUES (?, ?, unixepoch() + ?)",
                       (_digest(session), subject, SESSION_MAX_AGE))
            db.execute("INSERT INTO login_sessions VALUES (?, ?)", (_digest(browser), _digest(session)))
        return session

    def discard_login(self, browser: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM login_attempts WHERE browser_digest = ?", (_digest(browser),))

    def get_profile(self, session: str) -> Profile | None:
        if not session:
            return None
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT users.name, users.picture
                FROM sessions JOIN users USING (google_subject)
                WHERE session_digest = ? AND expires_at > unixepoch()
            """, (_digest(session),)).fetchone()
        return Profile(*row) if row else None

    def logout(self, session: str, attempts: list[str]) -> None:
        with closing(self._connect()) as db, db:
            browser_digests = [(_digest(browser),) for browser in attempts]
            db.executemany("DELETE FROM login_attempts WHERE browser_digest = ?", browser_digests)
            db.executemany("""
                DELETE FROM sessions WHERE session_digest = (
                    SELECT session_digest FROM login_sessions WHERE browser_digest = ?
                )
            """, browser_digests)
            db.execute("DELETE FROM sessions WHERE session_digest = ?", (_digest(session),))


    def get_favorites(self, session: str) -> list[str] | None:
        with closing(self._connect()) as db, db:
            subject = db.execute("""
                SELECT google_subject FROM sessions
                WHERE session_digest = ?
                    AND expires_at > unixepoch()
            """, (_digest(session),)).fetchone()

            if subject is None:
                return None

            rows = db.execute("""
                SELECT recording_id FROM favorites
                WHERE google_subject = ?
                ORDER BY created_at DESC, rowid DESC
            """, (subject[0],)).fetchall()

            return [row[0] for row in rows]

    def add_favorite(self, session: str, recording_id: str) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")

            subject = db.execute("""
                SELECT google_subject FROM sessions
                WHERE session_digest = ?
                    AND expires_at > unixepoch()
            """, (_digest(session),)).fetchone()

            if subject is None:
                return False

            db.execute("""
                INSERT INTO favorites (google_subject, recording_id)
                VALUES (?, ?)
                ON CONFLICT(google_subject, recording_id) DO NOTHING
            """, (subject[0], recording_id))

            return True

    def remove_favorite(self, session: str, recording_id: str) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")

            subject = db.execute("""
                SELECT google_subject FROM sessions
                WHERE session_digest = ?
                    AND expires_at > unixepoch()
            """, (_digest(session),)).fetchone()

            if subject is None:
                return False

            db.execute("""
                DELETE FROM favorites
                WHERE google_subject = ? AND recording_id = ?
            """, (subject[0], recording_id))

            return True
