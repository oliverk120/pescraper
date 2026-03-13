"""Stage 2: Async crawling and page discovery for PE firm websites."""

import asyncio
import sqlite3
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set

import aiohttp
from tqdm import tqdm

from config import (
    CRAWL_CONCURRENCY,
    CRAWL_PER_DOMAIN_DELAY,
    CRAWL_TIMEOUT_TOTAL,
    CRAWL_MAX_PAGES_PER_FIRM,
    USER_AGENT,
)
from utils.crawl_utils import (
    compress_html,
    classify_page,
    compute_relevance_score,
    extract_internal_links,
    generate_probe_urls,
    fetch_page,
    fetch_robots_txt,
    is_allowed_by_robots,
    parse_sitemap,
)
from utils.text_utils import (
    html_to_text,
    extract_title,
    extract_firm_name,
    clean_firm_name,
    is_parked_domain,
)


def get_pending_firms(conn: sqlite3.Connection, max_firms: int = 0) -> List[dict]:
    """Get firms that still need crawling."""
    query = "SELECT * FROM firms WHERE crawl_status = 'pending'"
    if max_firms > 0:
        query += f" LIMIT {max_firms}"
    cursor = conn.execute(query)
    return [dict(row) for row in cursor.fetchall()]


def save_page(conn: sqlite3.Connection, firm_id: int, url: str,
              http_status: Optional[int], html: Optional[str],
              text_content: str, page_title: Optional[str],
              page_type: str, relevance_score: float,
              discovery_method: str, content_type: Optional[str],
              error: Optional[str]):
    """Save a crawled page to the database."""
    html_blob = compress_html(html) if html else None
    timestamp = datetime.now(timezone.utc).isoformat()

    try:
        conn.execute(
            """INSERT OR IGNORE INTO pages
               (firm_id, url, http_status, html_content, text_content,
                page_title, page_type, relevance_score, discovery_method,
                content_type, fetch_timestamp, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (firm_id, url, http_status, html_blob, text_content,
             page_title, page_type, relevance_score, discovery_method,
             content_type, timestamp, error),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        pass  # Already exists


def update_firm_status(conn: sqlite3.Connection, firm_id: int,
                       status: str, error: Optional[str] = None,
                       firm_name: Optional[str] = None):
    """Update firm crawl status."""
    timestamp = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """UPDATE firms
           SET crawl_status = ?, crawl_error = ?, last_crawled = ?,
               firm_name = COALESCE(?, firm_name)
           WHERE firm_id = ?""",
        (status, error, timestamp, firm_name, firm_id),
    )
    conn.commit()


async def crawl_one_firm(
    firm: dict,
    session: aiohttp.ClientSession,
    conn: sqlite3.Connection,
    semaphore: asyncio.Semaphore,
    domain_last_request: dict,
    domain_locks: dict,
    progress_bar: tqdm,
) -> None:
    """Crawl all relevant pages for a single firm."""
    firm_id = firm["firm_id"]
    base_url = firm["canonical_url"]
    domain = firm["domain"]
    hint_path = firm.get("hint_path")

    # Track pages saved for this firm
    pages_saved = 0
    urls_fetched: Set[str] = set()

    async def fetch_and_save(url: str, discovery_method: str) -> Optional[str]:
        """Fetch a URL and save it. Returns HTML if successful."""
        nonlocal pages_saved

        if pages_saved >= CRAWL_MAX_PAGES_PER_FIRM:
            return None
        if url in urls_fetched:
            return None
        urls_fetched.add(url)

        result = await fetch_page(
            session, url, semaphore, domain_last_request,
            domain_locks, domain, CRAWL_PER_DOMAIN_DELAY,
        )

        html = result["html"]
        text_content = ""
        page_title = None
        page_type = "other"
        relevance = 0.0

        if html:
            text_content = html_to_text(html)
            page_title = extract_title(html)
            page_type = classify_page(result["url"], text_content)
            relevance = compute_relevance_score(page_type, text_content)

        save_page(
            conn, firm_id, result["url"],
            result["http_status"], html, text_content,
            page_title, page_type, relevance,
            discovery_method, result["content_type"],
            result["error"],
        )
        pages_saved += 1

        return html

    try:
        # Check robots.txt
        rp = await fetch_robots_txt(session, base_url)

        # Phase 1: Fetch homepage
        if not is_allowed_by_robots(rp, base_url):
            update_firm_status(conn, firm_id, "robots_blocked",
                             "Homepage blocked by robots.txt")
            progress_bar.update(1)
            return

        homepage_html = await fetch_and_save(base_url, "homepage")

        if not homepage_html:
            update_firm_status(conn, firm_id, "failed", "Could not fetch homepage")
            progress_bar.update(1)
            return

        # Check for parked domain
        homepage_text = html_to_text(homepage_html)
        if is_parked_domain(homepage_html, homepage_text):
            update_firm_status(conn, firm_id, "parked", "Domain appears parked/for sale")
            progress_bar.update(1)
            return

        # Extract firm name from homepage
        firm_name = clean_firm_name(extract_firm_name(homepage_html))

        # Phase 2: Discover and fetch relevant pages
        urls_to_crawl: Set[str] = set()

        # 2a: Common path probing
        probe_urls = generate_probe_urls(base_url)
        urls_to_crawl.update(probe_urls)

        # 2b: Links from homepage
        homepage_links = extract_internal_links(homepage_html, base_url)
        urls_to_crawl.update(homepage_links)

        # 2c: Sitemap
        try:
            sitemap_urls = await parse_sitemap(session, base_url)
            urls_to_crawl.update(sitemap_urls)
        except Exception:
            pass

        # 2d: Add hint path if present
        if hint_path:
            from urllib.parse import urljoin
            hint_url = urljoin(base_url, hint_path)
            urls_to_crawl.add(hint_url)

        # Remove already-fetched URLs and base URL
        urls_to_crawl -= urls_fetched

        # Filter by robots.txt
        urls_to_crawl = {
            u for u in urls_to_crawl
            if is_allowed_by_robots(rp, u)
        }

        # Fetch discovered pages
        for url in urls_to_crawl:
            if pages_saved >= CRAWL_MAX_PAGES_PER_FIRM:
                break

            page_html = await fetch_and_save(url, "discovered")

            # If we found a page with links, follow relevant ones (depth 1)
            if page_html and pages_saved < CRAWL_MAX_PAGES_PER_FIRM:
                new_links = extract_internal_links(page_html, base_url)
                new_links -= urls_fetched
                for link in list(new_links)[:5]:  # Cap sub-links
                    if pages_saved >= CRAWL_MAX_PAGES_PER_FIRM:
                        break
                    if is_allowed_by_robots(rp, link):
                        await fetch_and_save(link, "sub_link")

        update_firm_status(conn, firm_id, "crawled", firm_name=firm_name)

    except Exception as e:
        update_firm_status(conn, firm_id, "failed", str(e)[:500])

    finally:
        progress_bar.update(1)


async def run_stage2_async(conn: sqlite3.Connection, max_firms: int = 0) -> dict:
    """Main async crawl loop."""
    firms = get_pending_firms(conn, max_firms)

    if not firms:
        return {"total": 0, "message": "No pending firms to crawl"}

    stats = {"total": len(firms), "crawled": 0, "failed": 0, "parked": 0}

    semaphore = asyncio.Semaphore(CRAWL_CONCURRENCY)
    domain_last_request: Dict[str, float] = {}
    domain_locks: Dict[str, asyncio.Lock] = {}

    connector = aiohttp.TCPConnector(
        limit=CRAWL_CONCURRENCY,
        limit_per_host=3,
        ttl_dns_cache=300,
        ssl=False,
    )

    timeout = aiohttp.ClientTimeout(total=CRAWL_TIMEOUT_TOTAL)

    async with aiohttp.ClientSession(
        connector=connector,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
    ) as session:
        progress = tqdm(total=len(firms), desc="Crawling firms", unit="firm")

        # Process firms in batches to avoid overwhelming the event loop
        batch_size = 50
        for i in range(0, len(firms), batch_size):
            batch = firms[i:i + batch_size]
            tasks = [
                crawl_one_firm(
                    firm, session, conn, semaphore,
                    domain_last_request, domain_locks, progress,
                )
                for firm in batch
            ]
            await asyncio.gather(*tasks, return_exceptions=True)

        progress.close()

    # Compute stats
    cursor = conn.execute(
        "SELECT crawl_status, COUNT(*) FROM firms GROUP BY crawl_status"
    )
    for row in cursor:
        status, count = row[0], row[1]
        if status in stats:
            stats[status] = count

    return stats


def run_stage2(conn: sqlite3.Connection, max_firms: int = 0) -> dict:
    """Sync wrapper for the async crawl stage."""
    # On Windows, use WindowsSelectorEventLoopPolicy for aiohttp compatibility
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    return asyncio.run(run_stage2_async(conn, max_firms))
