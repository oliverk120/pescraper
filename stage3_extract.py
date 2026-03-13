"""Stage 3: LLM-based extraction of structured PE firm data using OpenAI."""

import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from openai import OpenAI, RateLimitError, APITimeoutError, APIError
from tqdm import tqdm

from config import (
    OPENAI_API_KEY,
    LLM_MODEL_EXTRACT,
    LLM_MAX_RETRIES,
    LLM_RETRY_BASE_DELAY,
    LLM_MAX_INPUT_CHARS_EXTRACT,
)

# ── OpenAI Client ─────────────────────────────────────────────────────────────

def get_client() -> OpenAI:
    if not OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY not set. Add it to .env file.")
    return OpenAI(api_key=OPENAI_API_KEY)


def call_llm(client: OpenAI, system_prompt: str, user_prompt: str,
             model: str = None) -> dict:
    """
    Call OpenAI with retries. Returns dict with response text and token usage.
    """
    model = model or LLM_MODEL_EXTRACT
    last_error = None

    for attempt in range(LLM_MAX_RETRIES):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=4096,
                response_format={"type": "json_object"},
            )

            return {
                "text": resp.choices[0].message.content,
                "input_tokens": resp.usage.prompt_tokens,
                "output_tokens": resp.usage.completion_tokens,
                "model": model,
            }

        except (RateLimitError, APITimeoutError) as e:
            last_error = e
            delay = LLM_RETRY_BASE_DELAY * (2 ** attempt)
            time.sleep(delay)
        except APIError as e:
            last_error = e
            if e.status_code and e.status_code >= 500:
                delay = LLM_RETRY_BASE_DELAY * (2 ** attempt)
                time.sleep(delay)
            else:
                raise

    raise last_error


def parse_json_response(text: str) -> dict:
    """Parse JSON from LLM response, handling common issues."""
    if not text:
        return {}
    # Strip markdown fences
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.split("\n")
        lines = [l for l in lines if not l.strip().startswith("```")]
        cleaned = "\n".join(lines)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Try to find first { ... } block
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(cleaned[start:end + 1])
            except json.JSONDecodeError:
                pass
    return {}


# ── Token cost tracking ───────────────────────────────────────────────────────

# GPT-4o-mini pricing (per million tokens)
PRICING = {
    "gpt-4o-mini": {"input": 0.15 / 1_000_000, "output": 0.60 / 1_000_000},
    "gpt-4o": {"input": 2.50 / 1_000_000, "output": 10.00 / 1_000_000},
}


def compute_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = PRICING.get(model, PRICING["gpt-4o-mini"])
    return input_tokens * rates["input"] + output_tokens * rates["output"]


def log_cost(conn: sqlite3.Connection, firm_id: int, stage: str,
             model: str, input_tokens: int, output_tokens: int, cost: float):
    conn.execute(
        "INSERT INTO cost_log (firm_id, stage, model, input_tokens, output_tokens, cost_usd, timestamp) VALUES (?,?,?,?,?,?,?)",
        (firm_id, stage, model, input_tokens, output_tokens, cost,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


# ── Extraction Prompts ────────────────────────────────────────────────────────

SYSTEM_PROMPT_EXTRACT = """You are a research analyst extracting structured data from private equity firm websites.

RULES:
- Only extract information that is EXPLICITLY stated on the pages.
- NEVER infer, guess, or fabricate information.
- If a field is not found, set its value to null.
- For each field with a value, provide the source_url where you found it and a short supporting_quote (exact text from the page, max 150 chars).
- Confidence: "high" if explicitly stated, "medium" if clearly implied by context, "low" if ambiguous.

Return valid JSON only."""

USER_PROMPT_EXTRACT = """Below are pages from {firm_name}'s website. Extract the firm's investment profile.

{pages_text}

---

Return this exact JSON structure:
{{
  "firm_name": "official firm name or null",
  "fields": {{
    "firm_type": {{"value": "e.g. private equity, growth equity, venture capital, mezzanine, credit, or null", "source_url": "url or null", "supporting_quote": "exact text or null", "confidence": "high/medium/low"}},
    "target_industries": {{"value": "semicolon-separated list or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "geographic_focus": {{"value": "regions or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "deal_types": {{"value": "e.g. buyout; recapitalization; growth or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "control_vs_minority": {{"value": "control / minority / both / null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "target_company_characteristics": {{"value": "description or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "revenue_range": {{"value": "e.g. $10M-$200M or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "ebitda_range": {{"value": "e.g. $3M-$25M or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "ev_range": {{"value": "enterprise value range or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "check_size_range": {{"value": "equity check size or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "holding_period": {{"value": "e.g. 3-7 years or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}},
    "investment_criteria_notes": {{"value": "any other stated criteria or null", "source_url": "...", "supporting_quote": "...", "confidence": "..."}}
  }}
}}"""

SYSTEM_PROMPT_PORTFOLIO = """You are extracting portfolio company names from a private equity firm's website.

RULES:
- Only include companies EXPLICITLY listed as portfolio companies / investments.
- Do NOT include team members, advisors, partners, or service providers.
- For status: only mark as "current" or "realized" if the page EXPLICITLY labels them so. Otherwise use "unknown".
- Deduplicate by company name.

Return valid JSON only."""

USER_PROMPT_PORTFOLIO = """Extract portfolio companies from these pages of {firm_name}'s website.

{pages_text}

---

Return this exact JSON:
{{
  "companies": [
    {{
      "company_name": "name",
      "description": "brief description from the site or null",
      "status": "current / realized / unknown",
      "source_url": "page URL where found"
    }}
  ]
}}

If no portfolio companies are found, return {{"companies": []}}."""


# ── Main Extraction Logic ─────────────────────────────────────────────────────

def get_extractable_firms(conn: sqlite3.Connection, max_firms: int = 0) -> List[dict]:
    """Get firms that have been crawled but not yet extracted."""
    query = """
        SELECT f.firm_id, f.firm_name, f.canonical_url
        FROM firms f
        WHERE f.crawl_status = 'crawled'
          AND f.is_duplicate = 0
          AND f.firm_id NOT IN (
              SELECT firm_id FROM extractions WHERE extraction_type = 'profile' AND status = 'completed'
          )
    """
    if max_firms > 0:
        query += f" LIMIT {max_firms}"
    return [dict(r) for r in conn.execute(query).fetchall()]


def get_relevant_pages(conn: sqlite3.Connection, firm_id: int) -> List[dict]:
    """Get the most relevant pages for a firm, sorted by relevance."""
    rows = conn.execute("""
        SELECT url, page_title, page_type, relevance_score, text_content
        FROM pages
        WHERE firm_id = ? AND http_status = 200 AND text_content IS NOT NULL
          AND LENGTH(text_content) > 50
        ORDER BY relevance_score DESC
    """, (firm_id,)).fetchall()
    return [dict(r) for r in rows]


def build_pages_text(pages: List[dict], max_chars: int = None) -> str:
    """Concatenate page texts for LLM input."""
    max_chars = max_chars or LLM_MAX_INPUT_CHARS_EXTRACT
    parts = []
    total_chars = 0

    for p in pages:
        text = p["text_content"] or ""
        if not text.strip():
            continue

        header = f"\n[PAGE: {p['url']}]\n[Type: {p['page_type']}, Title: {p['page_title'] or 'N/A'}]\n"
        available = max_chars - total_chars - len(header) - 100
        if available <= 0:
            break

        truncated = text[:available]
        block = header + truncated
        parts.append(block)
        total_chars += len(block)

    return "\n---\n".join(parts)


def save_extraction(conn: sqlite3.Connection, firm_id: int, ext_type: str,
                    raw_response: str, parsed: dict, model: str,
                    input_tokens: int, output_tokens: int, cost: float):
    """Save extraction result to database."""
    conn.execute(
        """INSERT OR REPLACE INTO extractions
           (firm_id, extraction_type, raw_response, parsed_json, model_used,
            input_tokens, output_tokens, cost_usd, extracted_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed')""",
        (firm_id, ext_type, raw_response, json.dumps(parsed), model,
         input_tokens, output_tokens, cost,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def save_firm_profile(conn: sqlite3.Connection, firm_id: int, parsed: dict):
    """Save extracted profile fields to firm_profiles table."""
    fields = parsed.get("fields", {})

    def val(field_name):
        f = fields.get(field_name, {})
        return f.get("value") if isinstance(f, dict) else None

    # Compute confidence
    confidence_map = {"high": 1.0, "medium": 0.6, "low": 0.3}
    scores = []
    for f in fields.values():
        if isinstance(f, dict) and f.get("value"):
            c = f.get("confidence", "low")
            scores.append(confidence_map.get(c, 0.3))
    avg_conf = round(sum(scores) / len(scores), 2) if scores else 0.0

    # Update firm name if we got a better one
    extracted_name = parsed.get("firm_name")
    if extracted_name:
        conn.execute("UPDATE firms SET firm_name = ? WHERE firm_id = ?",
                     (extracted_name, firm_id))

    conn.execute(
        """INSERT OR REPLACE INTO firm_profiles
           (firm_id, firm_type, target_industries, geographic_focus, deal_types,
            control_vs_minority, target_company_characteristics, revenue_range,
            ebitda_range, ev_range, check_size_range, holding_period,
            investment_criteria_notes, overall_confidence, extracted_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (firm_id, val("firm_type"), val("target_industries"),
         val("geographic_focus"), val("deal_types"),
         val("control_vs_minority"), val("target_company_characteristics"),
         val("revenue_range"), val("ebitda_range"), val("ev_range"),
         val("check_size_range"), val("holding_period"),
         val("investment_criteria_notes"), avg_conf,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def save_evidence(conn: sqlite3.Connection, firm_id: int, parsed: dict):
    """Save evidence rows for each extracted field."""
    fields = parsed.get("fields", {})
    for field_name, field_data in fields.items():
        if not isinstance(field_data, dict):
            continue
        value = field_data.get("value")
        if value is None:
            continue
        conn.execute(
            """INSERT INTO evidence (firm_id, field_name, extracted_value,
               source_url, supporting_quote, confidence)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (firm_id, field_name, value,
             field_data.get("source_url"),
             field_data.get("supporting_quote"),
             field_data.get("confidence", "low")),
        )
    conn.commit()


def save_portfolio(conn: sqlite3.Connection, firm_id: int, parsed: dict):
    """Save portfolio companies."""
    companies = parsed.get("companies", [])

    has_portfolio = len(companies) > 0

    # Update portfolio_status in firm_profiles
    status = "found" if has_portfolio else "not_found"
    conn.execute(
        "UPDATE firm_profiles SET portfolio_status = ? WHERE firm_id = ?",
        (status, firm_id),
    )

    for co in companies:
        if not isinstance(co, dict) or not co.get("company_name"):
            continue
        try:
            conn.execute(
                """INSERT OR IGNORE INTO portfolio_companies
                   (firm_id, company_name, description, status, source_url)
                   VALUES (?, ?, ?, ?, ?)""",
                (firm_id, co["company_name"].strip(),
                 co.get("description"),
                 co.get("status", "unknown"),
                 co.get("source_url")),
            )
        except sqlite3.IntegrityError:
            pass

    conn.commit()


def extract_one_firm(client: OpenAI, conn: sqlite3.Connection,
                     firm: dict) -> dict:
    """Run full extraction for a single firm. Returns stats dict."""
    firm_id = firm["firm_id"]
    firm_name = firm["firm_name"] or firm["canonical_url"]
    stats = {"profile": False, "portfolio": False, "cost": 0.0, "error": None}

    pages = get_relevant_pages(conn, firm_id)
    if not pages:
        stats["error"] = "No relevant pages"
        return stats

    pages_text = build_pages_text(pages)
    if len(pages_text.strip()) < 100:
        stats["error"] = "Insufficient page content"
        return stats

    total_cost = 0.0

    # ── Pass 1: Investment Profile ──
    try:
        user_msg = USER_PROMPT_EXTRACT.format(
            firm_name=firm_name,
            pages_text=pages_text,
        )
        result = call_llm(client, SYSTEM_PROMPT_EXTRACT, user_msg)
        parsed = parse_json_response(result["text"])

        cost = compute_cost(result["model"], result["input_tokens"], result["output_tokens"])
        total_cost += cost

        save_extraction(conn, firm_id, "profile", result["text"], parsed,
                       result["model"], result["input_tokens"],
                       result["output_tokens"], cost)
        save_firm_profile(conn, firm_id, parsed)
        save_evidence(conn, firm_id, parsed)
        log_cost(conn, firm_id, "extract_profile", result["model"],
                result["input_tokens"], result["output_tokens"], cost)

        stats["profile"] = True

    except Exception as e:
        stats["error"] = f"Profile extraction failed: {str(e)[:200]}"
        conn.execute(
            "INSERT OR REPLACE INTO extractions (firm_id, extraction_type, status, raw_response) VALUES (?, 'profile', 'failed', ?)",
            (firm_id, str(e)[:500]),
        )
        conn.commit()

    # ── Pass 2: Portfolio Companies ──
    # Focus on portfolio-type pages
    portfolio_pages = [p for p in pages if p["page_type"] in ("portfolio", "home")]
    if not portfolio_pages:
        portfolio_pages = pages[:3]  # fallback to top pages

    portfolio_text = build_pages_text(portfolio_pages, max_chars=30000)

    try:
        user_msg = USER_PROMPT_PORTFOLIO.format(
            firm_name=firm_name,
            pages_text=portfolio_text,
        )
        result = call_llm(client, SYSTEM_PROMPT_PORTFOLIO, user_msg)
        parsed = parse_json_response(result["text"])

        cost = compute_cost(result["model"], result["input_tokens"], result["output_tokens"])
        total_cost += cost

        save_extraction(conn, firm_id, "portfolio", result["text"], parsed,
                       result["model"], result["input_tokens"],
                       result["output_tokens"], cost)
        save_portfolio(conn, firm_id, parsed)
        log_cost(conn, firm_id, "extract_portfolio", result["model"],
                result["input_tokens"], result["output_tokens"], cost)

        stats["portfolio"] = True

    except Exception as e:
        if not stats["error"]:
            stats["error"] = f"Portfolio extraction failed: {str(e)[:200]}"
        conn.execute(
            "INSERT OR REPLACE INTO extractions (firm_id, extraction_type, status, raw_response) VALUES (?, 'portfolio', 'failed', ?)",
            (firm_id, str(e)[:500]),
        )
        conn.commit()

    stats["cost"] = total_cost
    return stats


# ── Main entry point ──────────────────────────────────────────────────────────

def run_stage3(conn: sqlite3.Connection, max_firms: int = 0) -> dict:
    """Run LLM extraction for all unprocessed crawled firms."""
    firms = get_extractable_firms(conn, max_firms)

    if not firms:
        return {"total": 0, "message": "No firms to extract (all done or none crawled)"}

    client = get_client()

    stats = {
        "total": len(firms),
        "extracted": 0,
        "failed": 0,
        "total_cost": 0.0,
    }

    progress = tqdm(firms, desc="Extracting firms", unit="firm")

    for firm in progress:
        name = firm["firm_name"] or firm["canonical_url"]
        progress.set_postfix_str(f"{name[:30]}...")

        result = extract_one_firm(client, conn, firm)

        if result["profile"]:
            stats["extracted"] += 1
        else:
            stats["failed"] += 1
        stats["total_cost"] += result["cost"]

        # Small delay between firms to be polite to the API
        time.sleep(0.5)

    progress.close()

    stats["total_cost"] = round(stats["total_cost"], 4)
    return stats
