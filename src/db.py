import sqlite3
from contextlib import contextmanager
from pathlib import Path

# Fixed location, whatever directory the script is started from.
DB_PATH = Path(__file__).resolve().parent.parent / "youtube.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    channel_id   TEXT PRIMARY KEY,
    name         TEXT,
    url          TEXT,
    followers    INTEGER,
    verified     INTEGER,
    last_checked TEXT
);
CREATE TABLE IF NOT EXISTS videos (
    video_id     TEXT PRIMARY KEY,
    channel_id   TEXT REFERENCES channels(channel_id),
    title        TEXT,
    url          TEXT,
    upload_date  TEXT,
    duration     INTEGER,
    status       TEXT DEFAULT 'pending',
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transcripts (
    video_id     TEXT PRIMARY KEY REFERENCES videos(video_id),
    language     TEXT,
    text         TEXT,
    model        TEXT,
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

@contextmanager
def get_conn():
    """Commit when the block succeeds, roll back when it fails, always close."""
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        with conn:
            yield conn
    finally:
        conn.close()

def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)