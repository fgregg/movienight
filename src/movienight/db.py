import json
import sqlite3
from pathlib import Path

from platformdirs import user_data_dir

DB_PATH = Path(user_data_dir("movienight")) / "movienight.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS films (
    tmdb_id      INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    year         TEXT,
    overview     TEXT,
    runtime      INTEGER,
    keywords     TEXT  -- JSON list
);

CREATE TABLE IF NOT EXISTS ratings (
    tmdb_id      INTEGER PRIMARY KEY REFERENCES films(tmdb_id),
    stars        INTEGER NOT NULL CHECK (stars BETWEEN 0 AND 5),
    watched_with TEXT,
    notes        TEXT,
    rated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS csm (
    tmdb_id      INTEGER PRIMARY KEY REFERENCES films(tmdb_id),
    age          TEXT,
    overall      INTEGER,
    scores       TEXT,  -- JSON
    summary      TEXT,
    url          TEXT,
    fetched_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS providers (
    tmdb_id      INTEGER PRIMARY KEY REFERENCES films(tmdb_id),
    flatrate     TEXT,  -- JSON list
    rent         TEXT,  -- JSON list
    fetched_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS corpus (
    tmdb_id      INTEGER PRIMARY KEY REFERENCES films(tmdb_id),
    source       TEXT NOT NULL,
    added_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS recommendations (
    session_id   TEXT NOT NULL,
    tmdb_id      INTEGER NOT NULL REFERENCES films(tmdb_id),
    surfaced_at  TEXT NOT NULL DEFAULT (datetime('now')),
    accepted     INTEGER  -- nullable bool
);

CREATE TABLE IF NOT EXISTS kv (
    key          TEXT PRIMARY KEY,
    value        TEXT
);

CREATE TABLE IF NOT EXISTS snoozes (
    tmdb_id            INTEGER PRIMARY KEY REFERENCES films(tmdb_id),
    sessions_remaining INTEGER NOT NULL,
    snoozed_at         TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

SNOOZE_DURATION = 3  # number of recommend sessions to skip a snoozed film


def decay_snoozes(conn):
    """Decrement all snoozes by 1, drop those that reach 0. Call at the start
    of each recommend session."""
    conn.execute("UPDATE snoozes SET sessions_remaining = sessions_remaining - 1")
    conn.execute("DELETE FROM snoozes WHERE sessions_remaining <= 0")


def add_snoozes(conn, tmdb_ids, duration=SNOOZE_DURATION):
    for tid in tmdb_ids:
        conn.execute(
            """INSERT INTO snoozes (tmdb_id, sessions_remaining) VALUES (?, ?)
               ON CONFLICT(tmdb_id) DO UPDATE SET
                   sessions_remaining = excluded.sessions_remaining,
                   snoozed_at = datetime('now')""",
            (tid, duration),
        )


def snoozed_ids(conn):
    return {
        r[0] for r in conn.execute("SELECT tmdb_id FROM snoozes").fetchall()
    }


def snoozed_with_titles(conn):
    return [
        dict(r)
        for r in conn.execute(
            "SELECT f.title, f.year, s.sessions_remaining "
            "FROM snoozes s JOIN films f USING(tmdb_id) "
            "ORDER BY s.snoozed_at DESC"
        ).fetchall()
    ]


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert_film(conn, tmdb_id, title, year, overview=None, runtime=None, keywords=None):
    conn.execute(
        """
        INSERT INTO films (tmdb_id, title, year, overview, runtime, keywords)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(tmdb_id) DO UPDATE SET
            title=excluded.title, year=excluded.year, overview=excluded.overview,
            runtime=excluded.runtime, keywords=excluded.keywords
        """,
        (tmdb_id, title, year, overview, runtime, json.dumps(keywords or [])),
    )


def upsert_rating(conn, tmdb_id, stars, watched_with=None, notes=None):
    conn.execute(
        """
        INSERT INTO ratings (tmdb_id, stars, watched_with, notes)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(tmdb_id) DO UPDATE SET
            stars=excluded.stars, watched_with=excluded.watched_with,
            notes=excluded.notes, rated_at=datetime('now')
        """,
        (tmdb_id, stars, watched_with, notes),
    )


def get_kv(conn, key):
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_kv(conn, key, value):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
