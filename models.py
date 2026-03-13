"""SQLite database schema and initialization."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS firms (
    firm_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_url       TEXT NOT NULL,
    canonical_url TEXT,
    domain        TEXT,
    firm_name     TEXT,
    crawl_status  TEXT DEFAULT 'pending',
    crawl_error   TEXT,
    last_crawled  TEXT,
    is_duplicate  INTEGER DEFAULT 0,
    duplicate_of  INTEGER,
    hint_path     TEXT,
    UNIQUE(raw_url)
);

CREATE TABLE IF NOT EXISTS pages (
    page_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id          INTEGER NOT NULL REFERENCES firms(firm_id),
    url              TEXT NOT NULL,
    http_status      INTEGER,
    content_type     TEXT,
    html_content     BLOB,
    text_content     TEXT,
    page_title       TEXT,
    page_type        TEXT,
    relevance_score  REAL DEFAULT 0.0,
    discovery_method TEXT,
    fetch_timestamp  TEXT,
    error            TEXT,
    UNIQUE(firm_id, url)
);

CREATE INDEX IF NOT EXISTS idx_firms_status ON firms(crawl_status);
CREATE INDEX IF NOT EXISTS idx_firms_domain ON firms(domain);
CREATE INDEX IF NOT EXISTS idx_pages_firm ON pages(firm_id);
"""


def init_db(db_path: Path) -> sqlite3.Connection:
    """Initialize the database and return a connection."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
