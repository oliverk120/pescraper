"""Stage 3: Export crawl results to Excel workbook."""

import sqlite3
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter


# Styling
HEADER_FONT = Font(bold=True, size=11, color="FFFFFF")
HEADER_FILL = PatternFill(start_color="2F5496", end_color="2F5496", fill_type="solid")
HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
THIN_BORDER = Border(
    left=Side(style="thin"),
    right=Side(style="thin"),
    top=Side(style="thin"),
    bottom=Side(style="thin"),
)
WRAP_ALIGNMENT = Alignment(vertical="top", wrap_text=True)


def style_header_row(ws, num_cols: int):
    """Apply styling to the header row."""
    for col in range(1, num_cols + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = HEADER_ALIGNMENT
        cell.border = THIN_BORDER
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def auto_width(ws, max_width: int = 60, min_width: int = 10):
    """Auto-size columns based on content."""
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        max_len = 0
        for cell in col_cells[:50]:  # Sample first 50 rows
            if cell.value:
                max_len = max(max_len, len(str(cell.value)))
        adjusted = min(max(max_len + 2, min_width), max_width)
        ws.column_dimensions[col_letter].width = adjusted


def export_firms_sheet(wb: Workbook, conn: sqlite3.Connection):
    """Create the Firms summary sheet."""
    ws = wb.active
    ws.title = "Firms"

    headers = [
        "Firm Name", "Canonical URL", "Crawl Status", "Last Crawled",
        "Pages Found", "Relevant Pages", "Domain", "Raw URL", "Notes",
    ]
    ws.append(headers)

    cursor = conn.execute("""
        SELECT
            f.firm_id,
            f.firm_name,
            f.canonical_url,
            f.crawl_status,
            f.last_crawled,
            f.domain,
            f.raw_url,
            f.crawl_error,
            f.is_duplicate,
            (SELECT COUNT(*) FROM pages p WHERE p.firm_id = f.firm_id) as page_count,
            (SELECT COUNT(*) FROM pages p WHERE p.firm_id = f.firm_id
             AND p.page_type IN ('criteria', 'portfolio', 'about', 'sectors')
             AND p.http_status = 200) as relevant_count
        FROM firms f
        WHERE f.is_duplicate = 0
        ORDER BY f.crawl_status, f.firm_name
    """)

    for row in cursor:
        notes = ""
        if row["crawl_error"]:
            notes = row["crawl_error"]
        if row["is_duplicate"]:
            notes = "Duplicate domain"

        ws.append([
            row["firm_name"] or "(unknown)",
            row["canonical_url"],
            row["crawl_status"],
            row["last_crawled"],
            row["page_count"],
            row["relevant_count"],
            row["domain"],
            row["raw_url"],
            notes,
        ])

    style_header_row(ws, len(headers))
    auto_width(ws)


def export_pages_sheet(wb: Workbook, conn: sqlite3.Connection):
    """Create the Pages detail sheet."""
    ws = wb.create_sheet("Pages")

    headers = [
        "Firm Name", "Page URL", "Page Title", "Page Type",
        "Relevance Score", "Text Preview", "Full Text Length",
        "HTTP Status", "Discovery Method",
    ]
    ws.append(headers)

    cursor = conn.execute("""
        SELECT
            f.firm_name,
            p.url,
            p.page_title,
            p.page_type,
            p.relevance_score,
            p.text_content,
            p.http_status,
            p.discovery_method
        FROM pages p
        JOIN firms f ON f.firm_id = p.firm_id
        WHERE p.http_status = 200 AND p.text_content IS NOT NULL
          AND f.is_duplicate = 0
        ORDER BY f.firm_name, p.relevance_score DESC
    """)

    for row in cursor:
        text = row["text_content"] or ""
        preview = text[:500].replace("\n", " ").strip()
        if len(text) > 500:
            preview += "..."

        ws.append([
            row["firm_name"] or "(unknown)",
            row["url"],
            row["page_title"],
            row["page_type"],
            row["relevance_score"],
            preview,
            len(text),
            row["http_status"],
            row["discovery_method"],
        ])

    style_header_row(ws, len(headers))
    auto_width(ws)


def export_errors_sheet(wb: Workbook, conn: sqlite3.Connection):
    """Create the Crawl Errors sheet."""
    ws = wb.create_sheet("Crawl Errors")

    headers = [
        "Firm Name", "URL", "Status", "Error Type", "Error Detail",
    ]
    ws.append(headers)

    # Firm-level errors
    cursor = conn.execute("""
        SELECT firm_name, canonical_url, crawl_status, crawl_error
        FROM firms
        WHERE crawl_status IN ('failed', 'parked', 'robots_blocked', 'skipped')
          AND is_duplicate = 0
        ORDER BY crawl_status, firm_name
    """)

    for row in cursor:
        ws.append([
            row["firm_name"] or "(unknown)",
            row["canonical_url"] or row["firm_name"],
            row["crawl_status"],
            row["crawl_status"],
            row["crawl_error"],
        ])

    # Page-level errors (non-200 responses)
    cursor = conn.execute("""
        SELECT
            f.firm_name,
            p.url,
            p.http_status,
            p.error
        FROM pages p
        JOIN firms f ON f.firm_id = p.firm_id
        WHERE (p.http_status != 200 OR p.http_status IS NULL)
          AND p.error IS NOT NULL
          AND f.is_duplicate = 0
        ORDER BY f.firm_name
    """)

    for row in cursor:
        ws.append([
            row["firm_name"] or "(unknown)",
            row["url"],
            f"HTTP {row['http_status']}" if row["http_status"] else "N/A",
            "page_error",
            row["error"],
        ])

    style_header_row(ws, len(headers))
    auto_width(ws)


def export_stats_sheet(wb: Workbook, conn: sqlite3.Connection):
    """Create a summary statistics sheet."""
    ws = wb.create_sheet("Summary")

    # Firm status counts
    ws.append(["Crawl Summary"])
    ws["A1"].font = Font(bold=True, size=14)

    ws.append([])
    ws.append(["Status", "Count"])
    cursor = conn.execute(
        "SELECT crawl_status, COUNT(*) FROM firms WHERE is_duplicate = 0 GROUP BY crawl_status ORDER BY COUNT(*) DESC"
    )
    for row in cursor:
        ws.append([row[0], row[1]])

    ws.append([])
    ws.append(["Page Type Distribution"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=12)

    ws.append(["Page Type", "Count", "Avg Relevance Score"])
    cursor = conn.execute("""
        SELECT page_type, COUNT(*), ROUND(AVG(relevance_score), 2)
        FROM pages
        WHERE http_status = 200
        GROUP BY page_type
        ORDER BY COUNT(*) DESC
    """)
    for row in cursor:
        ws.append([row[0], row[1], row[2]])

    ws.append([])
    ws.append(["Total Pages Crawled"])
    cursor = conn.execute("SELECT COUNT(*) FROM pages")
    ws.append(["Total", cursor.fetchone()[0]])

    cursor = conn.execute("SELECT COUNT(*) FROM pages WHERE http_status = 200")
    ws.append(["Successful (HTTP 200)", cursor.fetchone()[0]])

    cursor = conn.execute("SELECT COUNT(DISTINCT firm_id) FROM pages WHERE http_status = 200")
    ws.append(["Firms with at least 1 page", cursor.fetchone()[0]])

    auto_width(ws)


def run_stage3(conn: sqlite3.Connection, output_dir: Path) -> Path:
    """Export all results to an Excel workbook."""
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "pe_scrape_results.xlsx"

    wb = Workbook()

    export_firms_sheet(wb, conn)
    export_pages_sheet(wb, conn)
    export_errors_sheet(wb, conn)
    export_stats_sheet(wb, conn)

    wb.save(str(output_path))
    return output_path
