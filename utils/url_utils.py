"""URL normalization and validation utilities."""

import re
from urllib.parse import urlparse, urlunparse
from typing import Optional, Tuple

import tldextract


# Patterns that indicate an invalid entry
INVALID_PATTERNS = {"-", "n/a", "n/d", "na", "none", "null", ""}


def normalize_url(raw: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Normalize a raw URL string from the CSV.

    Returns:
        (canonical_url, domain, hint_path) or (None, None, None) if invalid.
        - canonical_url: cleaned https URL for the site root
        - domain: registered domain for deduplication
        - hint_path: any subpath from the original URL to add to crawl list
    """
    if not raw:
        return None, None, None

    # Strip whitespace, BOM, and surrounding quotes
    cleaned = raw.strip().strip("﻿").strip('"').strip("'").strip()

    # Reject empty after stripping
    if not cleaned or cleaned.lower() in INVALID_PATTERNS:
        return None, None, None

    # Reject email addresses
    if "@" in cleaned and "/" not in cleaned:
        return None, None, None

    # Handle multi-URL lines: take the first URL
    # Split on whitespace, " / ", or comma
    parts = re.split(r'\s+/\s+|\s+', cleaned)
    cleaned = parts[0].strip().strip('"').strip("'")

    if not cleaned or cleaned.lower() in INVALID_PATTERNS:
        return None, None, None

    # Add scheme if missing
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned

    # Parse the URL
    try:
        parsed = urlparse(cleaned)
    except Exception:
        return None, None, None

    if not parsed.netloc:
        return None, None, None

    # Extract registered domain
    ext = tldextract.extract(cleaned)
    if not ext.domain or not ext.suffix:
        return None, None, None

    domain = f"{ext.domain}.{ext.suffix}"

    # Build canonical URL (https, root path)
    canonical = urlunparse(("https", parsed.netloc, "/", "", "", ""))
    # Remove trailing slash inconsistency -- keep it as https://host/
    canonical = canonical.rstrip("/") + "/"

    # Preserve hint path if original URL had a meaningful subpath
    hint_path = None
    if parsed.path and parsed.path not in ("/", ""):
        path = parsed.path.rstrip("/")
        if path:
            hint_path = path

    return canonical, domain, hint_path
