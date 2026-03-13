"""Configuration constants for the PE website scraper."""

import os
from pathlib import Path

from dotenv import load_dotenv

# Load .env file
load_dotenv(Path(__file__).parent / ".env")

# Base paths
PROJECT_DIR = Path(__file__).parent.resolve()
DATA_DIR = PROJECT_DIR / "data"
OUTPUT_DIR = PROJECT_DIR / "output"

# Input files
INPUT_CSV_FULL = PROJECT_DIR / "Financial Investor Websites.csv"
INPUT_CSV_TEST = PROJECT_DIR / "Financial Investor Websites - TEST.csv"

# Database
DB_PATH = DATA_DIR / "pe_scrape.db"

# Crawling
CRAWL_CONCURRENCY = 20
CRAWL_PER_DOMAIN_DELAY = 2.0  # seconds between requests to same domain
CRAWL_TIMEOUT_CONNECT = 15
CRAWL_TIMEOUT_TOTAL = 30
CRAWL_MAX_REDIRECTS = 5
CRAWL_MAX_PAGES_PER_FIRM = 25
USER_AGENT = "PEResearchBot/1.0 (academic research)"

# Common PE website paths to probe
COMMON_PATHS = [
    "/",
    "/about", "/about-us", "/overview", "/who-we-are",
    "/investment-criteria", "/criteria", "/investment-strategy",
    "/strategy", "/approach", "/focus", "/what-we-do",
    "/portfolio", "/investments", "/portfolio-companies",
    "/current-portfolio", "/prior-portfolio", "/realized-investments",
    "/companies", "/our-companies",
    "/team", "/leadership", "/people", "/professionals",
    "/sectors", "/industries",
]

# Keywords for filtering discovered links
LINK_KEYWORDS = [
    "invest", "criteria", "portfolio", "companies", "strategy",
    "approach", "focus", "sector", "industr", "about", "team",
    "leadership", "realized", "current", "prior", "overview",
    "what-we-do", "who-we-are", "our-firm", "our-approach",
]

# Page type classification keywords (URL-based heuristic)
PAGE_TYPE_PATTERNS = {
    "portfolio": ["portfolio", "companies", "investments", "our-companies",
                  "current-portfolio", "prior-portfolio", "realized"],
    "criteria": ["criteria", "investment-criteria", "investment-strategy",
                 "strategy", "approach", "focus", "what-we-do"],
    "about": ["about", "about-us", "overview", "who-we-are", "our-firm", "firm"],
    "team": ["team", "leadership", "people", "professionals"],
    "sectors": ["sector", "industr", "market"],
}

# Export
OUTPUT_FILENAME = "pe_scrape_results.xlsx"

# LLM — OpenAI
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
LLM_MODEL_CLASSIFY = "gpt-4o-mini"     # cheap, fast — page classification
LLM_MODEL_EXTRACT = "gpt-4o-mini"      # firm-level extraction
LLM_CONCURRENCY = 5                    # max concurrent API calls
LLM_MAX_RETRIES = 3
LLM_RETRY_BASE_DELAY = 2.0             # seconds, doubles each retry
LLM_MAX_INPUT_CHARS_CLASSIFY = 4000    # text truncation for classification
LLM_MAX_INPUT_CHARS_EXTRACT = 50000    # text for extraction (~12K tokens)
