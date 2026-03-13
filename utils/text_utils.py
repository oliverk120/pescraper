"""HTML to text conversion and text cleaning utilities."""

import re
from typing import Optional

from bs4 import BeautifulSoup


# Tags to remove entirely (content not useful)
REMOVE_TAGS = {"script", "style", "noscript", "svg", "iframe", "canvas"}

# Tags whose text indicates navigation/boilerplate (remove if short)
NAV_TAGS = {"nav", "footer", "header"}


def html_to_text(html: str, max_chars: int = 50000) -> str:
    """
    Convert HTML to clean text suitable for analysis.

    Removes scripts, styles, navigation. Preserves headings and paragraphs.
    """
    if not html:
        return ""

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return ""

    # Remove unwanted tags entirely
    for tag_name in REMOVE_TAGS:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    # Remove nav/footer/header if they're short (likely navigation)
    for tag_name in NAV_TAGS:
        for tag in soup.find_all(tag_name):
            text = tag.get_text(strip=True)
            if len(text) < 500:
                tag.decompose()

    # Extract text with paragraph separation
    lines = []
    for element in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6",
                                   "p", "li", "td", "th", "div", "span",
                                   "blockquote", "article", "section"]):
        text = element.get_text(separator=" ", strip=True)
        if not text:
            continue

        # Add heading markers
        tag_name = element.name
        if tag_name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag_name[1])
            text = "#" * level + " " + text

        lines.append(text)

    result = "\n\n".join(lines)

    # Collapse excessive whitespace
    result = re.sub(r'\n{3,}', '\n\n', result)
    result = re.sub(r'[ \t]+', ' ', result)

    # Truncate
    if len(result) > max_chars:
        result = result[:max_chars] + "\n\n[TRUNCATED]"

    return result.strip()


def extract_title(html: str) -> Optional[str]:
    """Extract the page title from HTML."""
    if not html:
        return None

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return None

    # Try <title> tag first
    title_tag = soup.find("title")
    if title_tag and title_tag.string:
        title = title_tag.string.strip()
        if title:
            return title

    # Try og:title meta
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return og["content"].strip()

    # Try first h1
    h1 = soup.find("h1")
    if h1:
        text = h1.get_text(strip=True)
        if text:
            return text

    return None


def extract_firm_name(html: str) -> Optional[str]:
    """Try to extract the firm name from HTML meta tags or title."""
    if not html:
        return None

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return None

    # Reject generic names
    generic_names = {"home", "homepage", "welcome", "index", "untitled", "website"}

    # Try og:site_name (usually the firm name)
    og = soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        name = og["content"].strip()
        if name and name.lower() not in generic_names:
            return name

    # Try title — often "Firm Name | Page Title" or "Firm Name - Page Title"
    title_tag = soup.find("title")
    if title_tag and title_tag.string:
        title = title_tag.string.strip()
        # Split on common delimiters and take the first or shortest part
        for sep in [" | ", " - ", " – ", " — ", " :: "]:
            if sep in title:
                parts = title.split(sep)
                # The firm name is usually the shorter part
                parts.sort(key=len)
                candidate = parts[0].strip()
                if 2 < len(candidate) < 80 and candidate.lower() not in generic_names:
                    return candidate

        # If no delimiter, use the whole title if it's short enough
        if len(title) < 60 and title.lower() not in generic_names:
            return title

    return None


def clean_firm_name(name: str) -> str:
    """Clean up extracted firm name by removing common prefixes/suffixes."""
    if not name:
        return name
    # Remove "Home - ", "Home | " etc prefixes
    name = re.sub(r'^(?:Home|Welcome|Homepage)\s*[-|:]\s*', '', name, flags=re.IGNORECASE)
    # Remove " - Home", " | Home" etc suffixes
    name = re.sub(r'\s*[-|:]\s*(?:Home|Welcome|Homepage)$', '', name, flags=re.IGNORECASE)
    return name.strip()


def is_parked_domain(html: str, text_content: str) -> bool:
    """Detect if a page is a parked/for-sale domain."""
    if not text_content:
        return True  # empty page = likely parked

    lower = text_content.lower()
    parked_signals = [
        "domain is for sale",
        "this domain",
        "buy this domain",
        "domain parking",
        "parked free",
        "godaddy",
        "namecheap",
        "this website is for sale",
        "domain may be for sale",
        "hugedomains",
        "dan.com",
        "sedo.com",
        "afternic",
    ]

    matches = sum(1 for signal in parked_signals if signal in lower)
    if matches >= 2:
        return True

    # Very short content is likely parked
    if len(text_content.strip()) < 100:
        return True

    return False
