"""Stage 1: Read CSV, normalize URLs, deduplicate, populate firms table."""

import sqlite3
from pathlib import Path
from typing import List, Tuple

from utils.url_utils import normalize_url


def read_csv_urls(csv_path: Path) -> List[str]:
    """Read one-URL-per-line CSV, return list of raw strings."""
    lines = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
    return lines


def run_stage1(conn: sqlite3.Connection, csv_path: Path) -> dict:
    """
    Normalize URLs from CSV and insert into firms table.

    Returns stats dict with counts.
    """
    raw_urls = read_csv_urls(csv_path)

    stats = {
        "total_lines": len(raw_urls),
        "invalid": 0,
        "valid": 0,
        "duplicates": 0,
        "inserted": 0,
    }

    # Track domains seen for deduplication
    domain_to_firm_id = {}

    cursor = conn.cursor()

    for raw in raw_urls:
        canonical, domain, hint_path = normalize_url(raw)

        if canonical is None:
            stats["invalid"] += 1
            # Still record the invalid entry
            try:
                cursor.execute(
                    """INSERT OR IGNORE INTO firms (raw_url, crawl_status)
                       VALUES (?, 'skipped')""",
                    (raw,),
                )
            except sqlite3.IntegrityError:
                pass
            continue

        stats["valid"] += 1

        # Check for domain duplicates
        is_dup = 0
        dup_of = None
        if domain in domain_to_firm_id:
            is_dup = 1
            dup_of = domain_to_firm_id[domain]
            stats["duplicates"] += 1

        try:
            cursor.execute(
                """INSERT OR IGNORE INTO firms
                   (raw_url, canonical_url, domain, crawl_status, is_duplicate, duplicate_of, hint_path)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    raw,
                    canonical,
                    domain,
                    "duplicate" if is_dup else "pending",
                    is_dup,
                    dup_of,
                    hint_path,
                ),
            )
            if cursor.rowcount > 0:
                stats["inserted"] += 1
                firm_id = cursor.lastrowid
                if domain not in domain_to_firm_id:
                    domain_to_firm_id[domain] = firm_id
        except sqlite3.IntegrityError:
            pass  # Already exists from a previous run

    conn.commit()

    return stats
