from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from services.models import Track

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    artists TEXT NOT NULL,
    album TEXT DEFAULT '',
    cover_url TEXT DEFAULT '',
    duration_ms INTEGER DEFAULT 0,
    url TEXT DEFAULT '',
    explicit INTEGER DEFAULT 0,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL,
    track_id TEXT NOT NULL,
    added_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, track_id)
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    query TEXT NOT NULL,
    searched_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id, searched_at DESC);
CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id, added_at DESC);
"""

_TRACK_COLS = "id, title, artists, album, cover_url, duration_ms, url, explicit"


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- tracks ----------
    def upsert_track(self, track: Track) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tracks (id, title, artists, album, cover_url, duration_ms, url, explicit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, artists=excluded.artists, album=excluded.album,
                    cover_url=excluded.cover_url, duration_ms=excluded.duration_ms,
                    url=excluded.url, explicit=excluded.explicit, updated_at=excluded.updated_at
                """,
                (*track.to_row(), now),
            )
            self._conn.commit()

    def upsert_tracks(self, tracks: list[Track]) -> None:
        if not tracks:
            return
        now = int(time.time())
        rows = [(*t.to_row(), now) for t in tracks]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO tracks (id, title, artists, album, cover_url, duration_ms, url, explicit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, artists=excluded.artists, album=excluded.album,
                    cover_url=excluded.cover_url, duration_ms=excluded.duration_ms,
                    url=excluded.url, explicit=excluded.explicit, updated_at=excluded.updated_at
                """,
                rows,
            )
            self._conn.commit()

    def get_track(self, track_id: str) -> Track | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_TRACK_COLS} FROM tracks WHERE id = ?", (track_id,)
            ).fetchone()
        return Track.from_row(row) if row else None

    # ---------- favorites ----------
    def toggle_favorite(self, user_id: int, track_id: str) -> bool:
        """Return True if the track is now a favorite, False if removed."""
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM favorites WHERE user_id = ? AND track_id = ?",
                (user_id, track_id),
            ).fetchone()
            if exists:
                self._conn.execute(
                    "DELETE FROM favorites WHERE user_id = ? AND track_id = ?",
                    (user_id, track_id),
                )
                self._conn.commit()
                return False
            self._conn.execute(
                "INSERT INTO favorites (user_id, track_id, added_at) VALUES (?, ?, ?)",
                (user_id, track_id, int(time.time())),
            )
            self._conn.commit()
            return True

    def is_favorite(self, user_id: int, track_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM favorites WHERE user_id = ? AND track_id = ?",
                (user_id, track_id),
            ).fetchone()
        return row is not None

    def count_favorites(self, user_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM favorites WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def list_favorites(self, user_id: int, limit: int = 8, offset: int = 0) -> list[Track]:
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT t.{_TRACK_COLS.replace(', ', ', t.')}
                FROM favorites f JOIN tracks t ON t.id = f.track_id
                WHERE f.user_id = ?
                ORDER BY f.added_at DESC
                LIMIT ? OFFSET ?
                """,
                (user_id, limit, offset),
            ).fetchall()
        return [Track.from_row(r) for r in rows]

    # ---------- history ----------
    def add_history(self, user_id: int, query: str) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                "INSERT INTO history (user_id, query, searched_at) VALUES (?, ?, ?)",
                (user_id, query, now),
            )
            # Simpan maksimal 100 entri per pengguna.
            self._conn.execute(
                """
                DELETE FROM history WHERE user_id = ? AND id NOT IN (
                    SELECT id FROM history WHERE user_id = ? ORDER BY id DESC LIMIT 100
                )
                """,
                (user_id, user_id),
            )
            self._conn.commit()

    def list_history(self, user_id: int, limit: int = 10) -> list[tuple[str, int]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT query, MAX(searched_at) AS ts
                FROM history WHERE user_id = ?
                GROUP BY query
                ORDER BY ts DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [(r["query"], int(r["ts"])) for r in rows]

    def clear_history(self, user_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
            self._conn.commit()
