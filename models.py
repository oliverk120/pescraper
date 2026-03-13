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

CREATE TABLE IF NOT EXISTS extractions (
    extraction_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id         INTEGER NOT NULL REFERENCES firms(firm_id),
    extraction_type TEXT NOT NULL,
    raw_response    TEXT,
    parsed_json     TEXT,
    model_used      TEXT,
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    cost_usd        REAL,
    extracted_at    TEXT,
    status          TEXT DEFAULT 'pending',
    UNIQUE(firm_id, extraction_type)
);

CREATE TABLE IF NOT EXISTS firm_profiles (
    firm_id                       INTEGER PRIMARY KEY REFERENCES firms(firm_id),
    firm_type                     TEXT,
    target_industries             TEXT,
    geographic_focus              TEXT,
    deal_types                    TEXT,
    control_vs_minority           TEXT,
    target_company_characteristics TEXT,
    revenue_range                 TEXT,
    ebitda_range                  TEXT,
    ev_range                      TEXT,
    check_size_range              TEXT,
    holding_period                TEXT,
    investment_criteria_notes     TEXT,
    portfolio_status              TEXT DEFAULT 'unknown',
    overall_confidence            REAL DEFAULT 0.0,
    extracted_at                  TEXT
);

CREATE TABLE IF NOT EXISTS portfolio_companies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id     INTEGER NOT NULL REFERENCES firms(firm_id),
    company_name TEXT NOT NULL,
    description TEXT,
    status      TEXT DEFAULT 'unknown',
    source_url  TEXT,
    UNIQUE(firm_id, company_name)
);

CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id     INTEGER NOT NULL REFERENCES firms(firm_id),
    field_name  TEXT NOT NULL,
    extracted_value TEXT,
    source_url  TEXT,
    supporting_quote TEXT,
    confidence  TEXT DEFAULT 'low'
);

CREATE TABLE IF NOT EXISTS cost_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id       INTEGER,
    stage         TEXT,
    model         TEXT,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    cost_usd      REAL,
    timestamp     TEXT
);

CREATE INDEX IF NOT EXISTS idx_firms_status ON firms(crawl_status);
CREATE INDEX IF NOT EXISTS idx_firms_domain ON firms(domain);
CREATE INDEX IF NOT EXISTS idx_pages_firm ON pages(firm_id);
CREATE INDEX IF NOT EXISTS idx_extractions_firm ON extractions(firm_id);
CREATE INDEX IF NOT EXISTS idx_evidence_firm ON evidence(firm_id);
CREATE INDEX IF NOT EXISTS idx_portfolio_firm ON portfolio_companies(firm_id);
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
