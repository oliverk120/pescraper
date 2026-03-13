"""HTTP crawling utilities: fetching, robots.txt, link extraction, page classification."""

import asyncio
import re
import time
import zlib
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser
from typing import List, Optional, Set

import aiohttp
from bs4 import BeautifulSoup

from config import (
    CRAWL_TIMEOUT_CONNECT,
    CRAWL_TIMEOUT_TOTAL,
    CRAWL_MAX_REDIRECTS,
    USER_AGENT,
    COMMON_PATHS,
    LINK_KEYWORDS,
    PAGE_TYPE_PATTERNS,
)


def compress_html(html: str) -> bytes:
    """Compress HTML for storage."""
    return zlib.compress(html.encode("utf-8", errors="replace"))


def decompress_html(data: bytes) -> str:
    """Decompress stored HTML."""
    return zlib.decompress(data).decode("utf-8", errors="replace")


def classify_page(url: str, text_content: str = "") -> str:
    """
    Classify a page type based on URL patterns and content keywords.
    Returns: portfolio, criteria, about, team, sectors, or other.
    """
    url_lower = url.lower()
    path = urlparse(url_lower).path

    # Check URL patterns
    for page_type, keywords in PAGE_TYPE_PATTERNS.items():
        for kw in keywords:
            if kw in path:
                return page_type

    # If URL didn't match, check content keywords
    if text_content:
        text_lower = text_content[:3000].lower()

        # Strong content signals
        portfolio_signals = ["portfolio company", "portfolio companies",
                           "our companies", "our investments", "current investments"]
        criteria_signals = ["investment criteria", "target companies",
                          "we invest in", "our focus", "investment strategy",
                          "deal size", "revenue range", "ebitda"]
        about_signals = ["founded in", "established in", "our firm",
                        "about us", "who we are"]

        for signal in portfolio_signals:
            if signal in text_lower:
                return "portfolio"
        for signal in criteria_signals:
            if signal in text_lower:
                return "criteria"
        for signal in about_signals:
            if signal in text_lower:
                return "about"

    # Homepage
    if path in ("/", "", "/index.html", "/index.php", "/home"):
        return "home"

    return "other"


def compute_relevance_score(page_type: str, text_content: str = "") -> float:
    """Compute a 0-1 relevance score for a page."""
    base_scores = {
        "criteria": 1.0,
        "portfolio": 0.9,
        "about": 0.7,
        "sectors": 0.7,
        "home": 0.6,
        "team": 0.4,
        "other": 0.2,
    }
    score = base_scores.get(page_type, 0.2)

    # Boost if content contains high-value PE keywords
    if text_content:
        text_lower = text_content[:5000].lower()
        boosters = ["ebitda", "enterprise value", "revenue range",
                    "check size", "equity check", "holding period",
                    "investment criteria", "target companies",
                    "portfolio company", "deal size"]
        for b in boosters:
            if b in text_lower:
                score = min(1.0, score + 0.1)

    return round(score, 2)


def extract_internal_links(html: str, base_url: str) -> Set[str]:
    """Extract internal links from HTML that match PE-relevant keywords."""
    links = set()

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return links

    base_parsed = urlparse(base_url)
    base_domain = base_parsed.netloc.lower()

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        # Resolve relative URLs
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)

        # Only internal links
        if parsed.netloc.lower() != base_domain:
            continue

        # Check if link text or URL path contains relevant keywords
        link_text = a_tag.get_text(strip=True).lower()
        path_lower = parsed.path.lower()

        is_relevant = False
        for kw in LINK_KEYWORDS:
            if kw in link_text or kw in path_lower:
                is_relevant = True
                break

        if is_relevant:
            # Normalize: strip fragment, keep path
            clean_url = parsed._replace(fragment="").geturl()
            links.add(clean_url)

    return links


def generate_probe_urls(base_url: str) -> List[str]:
    """Generate URLs to probe based on common PE website patterns."""
    urls = []
    for path in COMMON_PATHS:
        url = urljoin(base_url, path)
        urls.append(url)
    return urls


async def fetch_robots_txt(session: aiohttp.ClientSession, base_url: str) -> Optional[RobotFileParser]:
    """Fetch and parse robots.txt for a site."""
    robots_url = urljoin(base_url, "/robots.txt")
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with session.get(robots_url, timeout=timeout,
                              allow_redirects=True,
                              max_redirects=3) as resp:
            if resp.status == 200:
                text = await resp.text(errors="replace")
                rp = RobotFileParser()
                rp.parse(text.splitlines())
                return rp
    except Exception:
        pass
    return None


def is_allowed_by_robots(rp: Optional[RobotFileParser], url: str) -> bool:
    """Check if a URL is allowed by robots.txt."""
    if rp is None:
        return True  # No robots.txt = everything allowed
    try:
        return rp.can_fetch(USER_AGENT, url)
    except Exception:
        return True


async def parse_sitemap(session: aiohttp.ClientSession, base_url: str) -> Set[str]:
    """Fetch and parse sitemap.xml, returning relevant URLs."""
    urls = set()
    sitemap_url = urljoin(base_url, "/sitemap.xml")

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with session.get(sitemap_url, timeout=timeout,
                              allow_redirects=True,
                              max_redirects=3) as resp:
            if resp.status != 200:
                return urls
            text = await resp.text(errors="replace")
    except Exception:
        return urls

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return urls

    # Handle namespace
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    for loc in root.findall(".//sm:loc", ns):
        if loc.text:
            url = loc.text.strip()
            path_lower = url.lower()
            for kw in LINK_KEYWORDS:
                if kw in path_lower:
                    urls.add(url)
                    break

    # Also try without namespace (some sitemaps don't use it)
    if not urls:
        for loc in root.iter():
            if loc.tag.endswith("loc") and loc.text:
                url = loc.text.strip()
                path_lower = url.lower()
                for kw in LINK_KEYWORDS:
                    if kw in path_lower:
                        urls.add(url)
                        break

    return urls


async def fetch_page(
    session: aiohttp.ClientSession,
    url: str,
    semaphore: asyncio.Semaphore,
    domain_last_request: dict,
    domain_locks: dict,
    domain: str,
    per_domain_delay: float = 2.0,
) -> dict:
    """
    Fetch a single page with rate limiting and error handling.

    Returns dict with keys: url, http_status, html, content_type, error
    """
    result = {
        "url": url,
        "http_status": None,
        "html": None,
        "content_type": None,
        "error": None,
    }

    async with semaphore:
        # Per-domain rate limiting
        if domain not in domain_locks:
            domain_locks[domain] = asyncio.Lock()

        async with domain_locks[domain]:
            last = domain_last_request.get(domain, 0)
            elapsed = time.time() - last
            if elapsed < per_domain_delay:
                await asyncio.sleep(per_domain_delay - elapsed)
            domain_last_request[domain] = time.time()

        try:
            timeout = aiohttp.ClientTimeout(
                connect=CRAWL_TIMEOUT_CONNECT,
                total=CRAWL_TIMEOUT_TOTAL,
            )
            async with session.get(
                url,
                timeout=timeout,
                allow_redirects=True,
                max_redirects=CRAWL_MAX_REDIRECTS,
                headers={"User-Agent": USER_AGENT},
                ssl=False,  # Accept invalid certs for scraping
            ) as resp:
                result["http_status"] = resp.status
                result["content_type"] = resp.headers.get("Content-Type", "")

                if resp.status != 200:
                    result["error"] = f"HTTP {resp.status}"
                    return result

                # Only process HTML pages
                ct = result["content_type"].lower()
                if "text/html" not in ct and "application/xhtml" not in ct:
                    result["error"] = f"Not HTML: {ct}"
                    return result

                html = await resp.text(errors="replace")
                result["html"] = html
                # Update URL to final (after redirects)
                result["url"] = str(resp.url)

        except asyncio.TimeoutError:
            result["error"] = "timeout"
        except aiohttp.ClientConnectorError as e:
            result["error"] = f"connection_error: {str(e)[:200]}"
        except aiohttp.ClientError as e:
            result["error"] = f"client_error: {str(e)[:200]}"
        except Exception as e:
            result["error"] = f"unknown_error: {str(e)[:200]}"

    return result
