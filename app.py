"""
PE Website Scraper — Web GUI
Run with: python app.py
Opens at:  http://localhost:5000
"""

import json
import sqlite3
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, render_template_string, jsonify, request

# Add project dir to path
sys.path.insert(0, str(Path(__file__).parent.resolve()))

from config import DB_PATH, INPUT_CSV_FULL, INPUT_CSV_TEST, OUTPUT_DIR, DATA_DIR
from models import init_db

app = Flask(__name__)

# ── Global state for background jobs ──────────────────────────────────────────
job_state = {
    "running": False,
    "stage": None,
    "progress": 0,
    "total": 0,
    "message": "",
    "log": [],
    "finished": False,
    "error": None,
}
job_lock = threading.Lock()


def log_msg(msg: str):
    """Add a timestamped log message."""
    ts = datetime.now().strftime("%H:%M:%S")
    with job_lock:
        job_state["log"].append(f"[{ts}] {msg}")
        # Keep last 200 lines
        if len(job_state["log"]) > 200:
            job_state["log"] = job_state["log"][-200:]


def get_db():
    """Get a database connection."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = init_db(DB_PATH)
    return conn


def get_stats():
    """Get current database statistics."""
    stats = {
        "firms_total": 0,
        "firms_pending": 0,
        "firms_crawled": 0,
        "firms_failed": 0,
        "firms_parked": 0,
        "firms_skipped": 0,
        "firms_duplicate": 0,
        "pages_total": 0,
        "pages_ok": 0,
        "page_types": {},
        "has_data": False,
        "output_exists": (OUTPUT_DIR / "pe_scrape_results.xlsx").exists(),
    }

    if not DB_PATH.exists():
        return stats

    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row

        # Firm counts
        for row in conn.execute(
            "SELECT crawl_status, COUNT(*) as cnt FROM firms GROUP BY crawl_status"
        ):
            status, cnt = row["crawl_status"], row["cnt"]
            stats[f"firms_{status}"] = cnt
            stats["firms_total"] += cnt

        stats["has_data"] = stats["firms_total"] > 0

        # Page counts
        row = conn.execute("SELECT COUNT(*) FROM pages").fetchone()
        stats["pages_total"] = row[0] if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM pages WHERE http_status = 200"
        ).fetchone()
        stats["pages_ok"] = row[0] if row else 0

        # Page types
        for row in conn.execute(
            "SELECT page_type, COUNT(*) as cnt FROM pages WHERE http_status=200 GROUP BY page_type ORDER BY cnt DESC"
        ):
            stats["page_types"][row["page_type"]] = row["cnt"]

        conn.close()
    except Exception:
        pass

    return stats


def get_firms_table():
    """Get firms data for the table view."""
    if not DB_PATH.exists():
        return []

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT
            f.firm_id, f.firm_name, f.canonical_url, f.crawl_status,
            f.last_crawled, f.crawl_error, f.domain, f.is_duplicate,
            (SELECT COUNT(*) FROM pages p WHERE p.firm_id = f.firm_id AND p.http_status = 200) as pages_ok,
            (SELECT COUNT(*) FROM pages p WHERE p.firm_id = f.firm_id
             AND p.page_type IN ('criteria','portfolio','about','sectors')
             AND p.http_status = 200) as relevant_pages
        FROM firms f
        WHERE f.is_duplicate = 0
        ORDER BY f.crawl_status, f.firm_name
    """).fetchall()
    result = [dict(r) for r in rows]
    conn.close()
    return result


def get_pages_for_firm(firm_id: int):
    """Get pages for a specific firm."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT page_id, url, page_title, page_type, relevance_score,
               http_status, discovery_method,
               LENGTH(text_content) as text_len,
               SUBSTR(text_content, 1, 300) as preview
        FROM pages WHERE firm_id = ? ORDER BY relevance_score DESC
    """, (firm_id,)).fetchall()
    result = [dict(r) for r in rows]
    conn.close()
    return result


def get_page_text(page_id: int):
    """Get full text for a page."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT url, page_title, page_type, text_content FROM pages WHERE page_id = ?",
        (page_id,),
    ).fetchone()
    result = dict(row) if row else None
    conn.close()
    return result


# ── Background job runner ─────────────────────────────────────────────────────
def run_pipeline_job(input_type: str, stages: list, max_firms: int, reset: bool):
    """Run the pipeline stages in a background thread."""
    global job_state

    with job_lock:
        job_state["running"] = True
        job_state["finished"] = False
        job_state["error"] = None
        job_state["log"] = []
        job_state["progress"] = 0
        job_state["total"] = 0

    try:
        csv_path = INPUT_CSV_TEST if input_type == "test" else INPUT_CSV_FULL

        if not csv_path.exists():
            raise FileNotFoundError(f"CSV not found: {csv_path}")

        if reset and DB_PATH.exists():
            DB_PATH.unlink()
            log_msg("Database deleted (reset)")

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = init_db(DB_PATH)

        # Stage 1
        if 1 in stages:
            with job_lock:
                job_state["stage"] = "Stage 1: Normalizing URLs"
            log_msg("Starting Stage 1: URL Normalization...")

            from stage1_normalize import run_stage1
            stats = run_stage1(conn, csv_path)

            log_msg(f"Stage 1 done: {stats['valid']} valid, {stats['invalid']} invalid, {stats['duplicates']} duplicates")

        # Stage 2
        if 2 in stages:
            with job_lock:
                job_state["stage"] = "Stage 2: Crawling websites"

            # Count pending
            pending = conn.execute(
                "SELECT COUNT(*) FROM firms WHERE crawl_status='pending'"
            ).fetchone()[0]

            if max_firms > 0:
                pending = min(pending, max_firms)

            with job_lock:
                job_state["total"] = pending

            log_msg(f"Starting Stage 2: Crawling {pending} firms...")

            from stage2_crawl import run_stage2
            stats = run_stage2(conn, max_firms)

            log_msg(f"Stage 2 done: {json.dumps(stats)}")

        # Stage 3
        if 3 in stages:
            with job_lock:
                job_state["stage"] = "Stage 3: Exporting to Excel"
            log_msg("Starting Stage 3: Export...")

            from stage3_export import run_stage3
            output_path = run_stage3(conn, OUTPUT_DIR)

            log_msg(f"Stage 3 done: {output_path}")

        conn.close()
        log_msg("Pipeline complete!")

    except Exception as e:
        log_msg(f"ERROR: {str(e)}")
        with job_lock:
            job_state["error"] = str(e)

    finally:
        with job_lock:
            job_state["running"] = False
            job_state["finished"] = True
            job_state["stage"] = None


# ── Routes ────────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    stats = get_stats()
    return render_template_string(MAIN_TEMPLATE, stats=stats)


@app.route("/api/stats")
def api_stats():
    return jsonify(get_stats())


@app.route("/api/job-status")
def api_job_status():
    with job_lock:
        return jsonify(dict(job_state))


@app.route("/api/run", methods=["POST"])
def api_run():
    with job_lock:
        if job_state["running"]:
            return jsonify({"error": "A job is already running"}), 409

    data = request.json or {}
    input_type = data.get("input", "test")
    stages = data.get("stages", [1, 2, 3])
    max_firms = data.get("max_firms", 0)
    reset = data.get("reset", False)

    t = threading.Thread(
        target=run_pipeline_job,
        args=(input_type, stages, max_firms, reset),
        daemon=True,
    )
    t.start()

    return jsonify({"status": "started"})


@app.route("/api/firms")
def api_firms():
    return jsonify(get_firms_table())


@app.route("/api/firms/<int:firm_id>/pages")
def api_firm_pages(firm_id):
    return jsonify(get_pages_for_firm(firm_id))


@app.route("/api/pages/<int:page_id>/text")
def api_page_text(page_id):
    result = get_page_text(page_id)
    if result:
        return jsonify(result)
    return jsonify({"error": "Page not found"}), 404


# ── HTML Template ─────────────────────────────────────────────────────────────
MAIN_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PE Scraper</title>
<style>
  :root {
    --bg: #0f1117;
    --surface: #1a1d27;
    --surface2: #242836;
    --border: #2e3347;
    --text: #e4e6f0;
    --text2: #8b8fa3;
    --accent: #6c63ff;
    --accent2: #8b83ff;
    --green: #22c55e;
    --yellow: #eab308;
    --red: #ef4444;
    --blue: #3b82f6;
    --radius: 10px;
  }
  * { margin:0; padding:0; box-sizing:border-box; }
  body {
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }
  a { color: var(--accent2); text-decoration: none; }
  a:hover { text-decoration: underline; }

  /* Layout */
  .header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 16px 32px;
    display: flex;
    align-items: center;
    gap: 16px;
  }
  .header h1 { font-size: 20px; font-weight: 600; }
  .header .badge {
    background: var(--accent);
    color: white;
    padding: 2px 10px;
    border-radius: 12px;
    font-size: 12px;
    font-weight: 500;
  }
  .container { max-width: 1400px; margin: 0 auto; padding: 24px 32px; }

  /* Cards */
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 20px 24px;
    margin-bottom: 20px;
  }
  .card h2 {
    font-size: 15px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: var(--text2);
    margin-bottom: 16px;
  }

  /* Stats grid */
  .stats-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }
  .stat-card {
    background: var(--surface2);
    border-radius: 8px;
    padding: 16px;
    text-align: center;
  }
  .stat-card .number {
    font-size: 28px;
    font-weight: 700;
    color: var(--text);
  }
  .stat-card .label {
    font-size: 12px;
    color: var(--text2);
    margin-top: 2px;
  }
  .stat-card.green .number { color: var(--green); }
  .stat-card.yellow .number { color: var(--yellow); }
  .stat-card.red .number { color: var(--red); }
  .stat-card.blue .number { color: var(--blue); }

  /* Controls */
  .controls {
    display: flex;
    gap: 12px;
    flex-wrap: wrap;
    align-items: flex-end;
  }
  .control-group { display: flex; flex-direction: column; gap: 4px; }
  .control-group label {
    font-size: 12px;
    color: var(--text2);
    font-weight: 500;
  }
  select, input[type=number] {
    background: var(--surface2);
    border: 1px solid var(--border);
    border-radius: 6px;
    color: var(--text);
    padding: 8px 12px;
    font-size: 14px;
    outline: none;
  }
  select:focus, input:focus { border-color: var(--accent); }
  input[type=number] { width: 100px; }

  .btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 8px 20px;
    border: none;
    border-radius: 6px;
    font-size: 14px;
    font-weight: 500;
    cursor: pointer;
    transition: all 0.15s;
  }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-primary { background: var(--accent); color: white; }
  .btn-primary:hover:not(:disabled) { background: var(--accent2); }
  .btn-danger { background: var(--red); color: white; }
  .btn-danger:hover:not(:disabled) { background: #dc2626; }
  .btn-secondary { background: var(--surface2); color: var(--text); border: 1px solid var(--border); }
  .btn-secondary:hover:not(:disabled) { background: var(--border); }

  .checkbox-row {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 8px 0;
  }
  .checkbox-row input[type=checkbox] { accent-color: var(--accent); }

  /* Progress */
  .progress-bar {
    width: 100%;
    height: 6px;
    background: var(--surface2);
    border-radius: 3px;
    overflow: hidden;
    margin: 12px 0;
  }
  .progress-bar .fill {
    height: 100%;
    background: var(--accent);
    border-radius: 3px;
    transition: width 0.3s;
  }
  .job-status {
    font-size: 14px;
    color: var(--text2);
    margin-bottom: 8px;
  }
  .job-status .active { color: var(--accent2); font-weight: 500; }

  /* Log */
  .log-box {
    background: #0a0c10;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 12px;
    max-height: 200px;
    overflow-y: auto;
    font-family: 'Consolas', 'Courier New', monospace;
    font-size: 12px;
    color: var(--text2);
    line-height: 1.6;
  }
  .log-box .error { color: var(--red); }

  /* Table */
  .table-wrap {
    overflow-x: auto;
    margin-top: 12px;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th {
    text-align: left;
    padding: 10px 12px;
    background: var(--surface2);
    color: var(--text2);
    font-weight: 600;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    position: sticky;
    top: 0;
  }
  td {
    padding: 8px 12px;
    border-top: 1px solid var(--border);
    max-width: 300px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  tr:hover td { background: var(--surface2); }
  .tag {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 600;
  }
  .tag-crawled { background: #16432a; color: var(--green); }
  .tag-failed { background: #3b1419; color: var(--red); }
  .tag-parked { background: #3b2e0e; color: var(--yellow); }
  .tag-pending { background: #1e2a4a; color: var(--blue); }
  .tag-skipped { background: var(--surface2); color: var(--text2); }
  .tag-duplicate { background: var(--surface2); color: var(--text2); }

  .tag-portfolio { background: #16432a; color: var(--green); }
  .tag-criteria { background: #1e2a4a; color: var(--blue); }
  .tag-about { background: #3b2e0e; color: var(--yellow); }
  .tag-team { background: #2d1f4e; color: #a78bfa; }
  .tag-home { background: var(--surface2); color: var(--text2); }
  .tag-sectors { background: #1a3a3a; color: #2dd4bf; }
  .tag-other { background: var(--surface2); color: var(--text2); }

  .clickable { cursor: pointer; }
  .clickable:hover { color: var(--accent2); }

  /* Modal */
  .modal-overlay {
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(0,0,0,0.7);
    z-index: 100;
    justify-content: center;
    align-items: center;
  }
  .modal-overlay.show { display: flex; }
  .modal {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    width: 90%;
    max-width: 900px;
    max-height: 85vh;
    display: flex;
    flex-direction: column;
  }
  .modal-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 16px 20px;
    border-bottom: 1px solid var(--border);
  }
  .modal-header h3 { font-size: 16px; }
  .modal-close {
    background: none;
    border: none;
    color: var(--text2);
    font-size: 24px;
    cursor: pointer;
    padding: 0 4px;
  }
  .modal-close:hover { color: var(--text); }
  .modal-body {
    padding: 20px;
    overflow-y: auto;
    flex: 1;
  }
  .text-block {
    background: #0a0c10;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 16px;
    font-family: 'Consolas', monospace;
    font-size: 13px;
    white-space: pre-wrap;
    word-break: break-word;
    line-height: 1.6;
    max-height: 60vh;
    overflow-y: auto;
  }
  .meta-row {
    display: flex;
    gap: 24px;
    margin-bottom: 12px;
    font-size: 13px;
    color: var(--text2);
  }
  .meta-row strong { color: var(--text); }

  /* Page type distribution */
  .type-bars { display: flex; flex-direction: column; gap: 6px; }
  .type-bar-row { display: flex; align-items: center; gap: 8px; font-size: 13px; }
  .type-bar-label { width: 80px; text-align: right; color: var(--text2); }
  .type-bar {
    flex: 1;
    height: 20px;
    background: var(--surface2);
    border-radius: 4px;
    overflow: hidden;
  }
  .type-bar .bar-fill {
    height: 100%;
    border-radius: 4px;
    transition: width 0.3s;
  }
  .type-bar-count { width: 40px; font-weight: 600; }

  .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
  @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
</style>
</head>
<body>

<div class="header">
  <h1>PE Website Scraper</h1>
  <span class="badge">v1.0</span>
</div>

<div class="container">

  <!-- Stats Cards -->
  <div class="stats-grid" id="stats-grid">
    <div class="stat-card">
      <div class="number" id="stat-total">{{ stats.firms_total }}</div>
      <div class="label">Total Firms</div>
    </div>
    <div class="stat-card green">
      <div class="number" id="stat-crawled">{{ stats.firms_crawled }}</div>
      <div class="label">Crawled</div>
    </div>
    <div class="stat-card blue">
      <div class="number" id="stat-pending">{{ stats.firms_pending }}</div>
      <div class="label">Pending</div>
    </div>
    <div class="stat-card red">
      <div class="number" id="stat-failed">{{ stats.firms_failed }}</div>
      <div class="label">Failed</div>
    </div>
    <div class="stat-card yellow">
      <div class="number" id="stat-parked">{{ stats.firms_parked }}</div>
      <div class="label">Parked</div>
    </div>
    <div class="stat-card">
      <div class="number" id="stat-pages">{{ stats.pages_ok }}</div>
      <div class="label">Pages (200 OK)</div>
    </div>
  </div>

  <div class="two-col">
    <!-- Run Pipeline -->
    <div class="card">
      <h2>Run Pipeline</h2>
      <div class="controls">
        <div class="control-group">
          <label>Input CSV</label>
          <select id="input-select">
            <option value="test">Test (15 URLs)</option>
            <option value="full">Full (1,209 URLs)</option>
          </select>
        </div>
        <div class="control-group">
          <label>Stages</label>
          <select id="stage-select">
            <option value="all">All Stages</option>
            <option value="1">1 — Normalize URLs</option>
            <option value="2">2 — Crawl Sites</option>
            <option value="3">3 — Export Excel</option>
          </select>
        </div>
        <div class="control-group">
          <label>Max Firms</label>
          <input type="number" id="max-firms" value="0" min="0" placeholder="0=all">
        </div>
        <div class="control-group" style="justify-content:flex-end">
          <div class="checkbox-row">
            <input type="checkbox" id="reset-check">
            <label for="reset-check" style="font-size:13px;color:var(--text)">Reset DB</label>
          </div>
        </div>
        <div class="control-group" style="justify-content:flex-end">
          <button class="btn btn-primary" id="run-btn" onclick="startPipeline()">
            &#9654; Run
          </button>
        </div>
      </div>

      <div id="job-panel" style="display:none; margin-top: 16px;">
        <div class="job-status">
          Status: <span class="active" id="job-stage">—</span>
        </div>
        <div class="progress-bar"><div class="fill" id="job-progress" style="width:0%"></div></div>
        <div class="log-box" id="job-log"></div>
      </div>
    </div>

    <!-- Page Type Distribution -->
    <div class="card">
      <h2>Page Type Distribution</h2>
      <div class="type-bars" id="type-bars">
        {% if stats.page_types %}
          {% set max_count = stats.page_types.values()|max %}
          {% for ptype, cnt in stats.page_types.items() %}
          <div class="type-bar-row">
            <div class="type-bar-label">{{ ptype }}</div>
            <div class="type-bar">
              <div class="bar-fill tag-{{ ptype }}" style="width: {{ (cnt / max_count * 100)|round }}%; opacity:0.7"></div>
            </div>
            <div class="type-bar-count">{{ cnt }}</div>
          </div>
          {% endfor %}
        {% else %}
          <div style="color:var(--text2); font-size:14px;">No data yet. Run the pipeline first.</div>
        {% endif %}
      </div>
    </div>
  </div>

  <!-- Firms Table -->
  <div class="card">
    <h2>Firms <span id="firms-count" style="color:var(--text);font-size:14px;text-transform:none;letter-spacing:0"></span></h2>
    <div class="table-wrap" style="max-height: 500px; overflow-y: auto;">
      <table>
        <thead>
          <tr>
            <th>Firm Name</th>
            <th>Website</th>
            <th>Status</th>
            <th>Pages</th>
            <th>Relevant</th>
            <th>Last Crawled</th>
          </tr>
        </thead>
        <tbody id="firms-tbody">
          <tr><td colspan="6" style="color:var(--text2);text-align:center;padding:32px">Loading...</td></tr>
        </tbody>
      </table>
    </div>
  </div>

</div>

<!-- Pages Modal -->
<div class="modal-overlay" id="pages-modal">
  <div class="modal">
    <div class="modal-header">
      <h3 id="modal-title">Pages</h3>
      <button class="modal-close" onclick="closeModal('pages-modal')">&times;</button>
    </div>
    <div class="modal-body">
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Page Title</th>
              <th>Type</th>
              <th>Relevance</th>
              <th>Status</th>
              <th>Text</th>
            </tr>
          </thead>
          <tbody id="pages-tbody"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<!-- Text Modal -->
<div class="modal-overlay" id="text-modal">
  <div class="modal" style="max-width:800px">
    <div class="modal-header">
      <h3 id="text-modal-title">Page Text</h3>
      <button class="modal-close" onclick="closeModal('text-modal')">&times;</button>
    </div>
    <div class="modal-body">
      <div class="meta-row" id="text-meta"></div>
      <div class="text-block" id="text-content"></div>
    </div>
  </div>
</div>

<script>
// ── State ──
let pollTimer = null;

// ── Pipeline ──
async function startPipeline() {
  const input = document.getElementById('input-select').value;
  const stageVal = document.getElementById('stage-select').value;
  const maxFirms = parseInt(document.getElementById('max-firms').value) || 0;
  const reset = document.getElementById('reset-check').checked;

  const stages = stageVal === 'all' ? [1,2,3] : [parseInt(stageVal)];

  document.getElementById('run-btn').disabled = true;
  document.getElementById('job-panel').style.display = 'block';
  document.getElementById('job-log').innerHTML = '';

  try {
    const resp = await fetch('/api/run', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ input, stages, max_firms: maxFirms, reset })
    });
    if (!resp.ok) {
      const data = await resp.json();
      alert(data.error || 'Failed to start');
      document.getElementById('run-btn').disabled = false;
      return;
    }
    pollTimer = setInterval(pollJob, 1000);
  } catch(e) {
    alert('Error: ' + e.message);
    document.getElementById('run-btn').disabled = false;
  }
}

async function pollJob() {
  try {
    const resp = await fetch('/api/job-status');
    const data = await resp.json();

    // Update stage
    document.getElementById('job-stage').textContent = data.stage || (data.finished ? 'Done' : 'Starting...');

    // Update progress
    if (data.total > 0) {
      // We can't easily get real-time progress from the tqdm, so just show indeterminate while running
      const pct = data.running ? null : 100;
      document.getElementById('job-progress').style.width = data.running ? '100%' : '100%';
      document.getElementById('job-progress').style.opacity = data.running ? '0.4' : '1';
    }

    // Update log
    const logBox = document.getElementById('job-log');
    logBox.innerHTML = data.log.map(l =>
      l.includes('ERROR') ? `<div class="error">${esc(l)}</div>` : `<div>${esc(l)}</div>`
    ).join('');
    logBox.scrollTop = logBox.scrollHeight;

    if (!data.running && data.finished) {
      clearInterval(pollTimer);
      pollTimer = null;
      document.getElementById('run-btn').disabled = false;
      document.getElementById('job-progress').style.opacity = '1';
      // Refresh data
      refreshStats();
      loadFirms();
    }
  } catch(e) { /* ignore */ }
}

// ── Stats ──
async function refreshStats() {
  try {
    const resp = await fetch('/api/stats');
    const s = await resp.json();
    document.getElementById('stat-total').textContent = s.firms_total;
    document.getElementById('stat-crawled').textContent = s.firms_crawled;
    document.getElementById('stat-pending').textContent = s.firms_pending;
    document.getElementById('stat-failed').textContent = s.firms_failed;
    document.getElementById('stat-parked').textContent = s.firms_parked;
    document.getElementById('stat-pages').textContent = s.pages_ok;

    // Update type bars
    const container = document.getElementById('type-bars');
    if (Object.keys(s.page_types).length) {
      const maxCnt = Math.max(...Object.values(s.page_types));
      container.innerHTML = Object.entries(s.page_types).map(([t, c]) =>
        `<div class="type-bar-row">
          <div class="type-bar-label">${t}</div>
          <div class="type-bar"><div class="bar-fill tag-${t}" style="width:${Math.round(c/maxCnt*100)}%;opacity:0.7"></div></div>
          <div class="type-bar-count">${c}</div>
        </div>`
      ).join('');
    }
  } catch(e) { /* ignore */ }
}

// ── Firms Table ──
async function loadFirms() {
  try {
    const resp = await fetch('/api/firms');
    const firms = await resp.json();
    const tbody = document.getElementById('firms-tbody');
    document.getElementById('firms-count').textContent = `(${firms.length})`;

    if (!firms.length) {
      tbody.innerHTML = '<tr><td colspan="6" style="color:var(--text2);text-align:center;padding:32px">No firms yet. Run the pipeline first.</td></tr>';
      return;
    }

    tbody.innerHTML = firms.map(f => {
      const name = f.firm_name || '(unknown)';
      const url = f.canonical_url || '';
      const shortUrl = url.replace(/^https?:\/\//, '').replace(/\/$/, '');
      const date = f.last_crawled ? new Date(f.last_crawled).toLocaleString() : '—';
      return `<tr>
        <td class="clickable" onclick="showPages(${f.firm_id}, '${esc(name)}')" title="Click to view pages">${esc(name)}</td>
        <td><a href="${url}" target="_blank" title="${url}">${esc(shortUrl)}</a></td>
        <td><span class="tag tag-${f.crawl_status}">${f.crawl_status}</span></td>
        <td>${f.pages_ok}</td>
        <td>${f.relevant_pages}</td>
        <td style="font-size:12px;color:var(--text2)">${date}</td>
      </tr>`;
    }).join('');
  } catch(e) {
    console.error(e);
  }
}

// ── Pages Modal ──
async function showPages(firmId, firmName) {
  document.getElementById('modal-title').textContent = `Pages — ${firmName}`;
  document.getElementById('pages-modal').classList.add('show');
  document.getElementById('pages-tbody').innerHTML = '<tr><td colspan="5">Loading...</td></tr>';

  try {
    const resp = await fetch(`/api/firms/${firmId}/pages`);
    const pages = await resp.json();

    document.getElementById('pages-tbody').innerHTML = pages.map(p => {
      const title = p.page_title || '(no title)';
      const textBtn = p.text_len ? `<button class="btn btn-secondary" style="padding:3px 10px;font-size:11px" onclick="showText(${p.page_id})">View (${Math.round(p.text_len/1024)}KB)</button>` : '—';
      return `<tr>
        <td title="${esc(p.url)}"><a href="${p.url}" target="_blank">${esc(title.substring(0,60))}</a></td>
        <td><span class="tag tag-${p.page_type}">${p.page_type}</span></td>
        <td>${p.relevance_score || '—'}</td>
        <td>${p.http_status || '—'}</td>
        <td>${textBtn}</td>
      </tr>`;
    }).join('');
  } catch(e) {
    document.getElementById('pages-tbody').innerHTML = '<tr><td colspan="5">Error loading pages</td></tr>';
  }
}

// ── Text Modal ──
async function showText(pageId) {
  document.getElementById('text-modal').classList.add('show');
  document.getElementById('text-content').textContent = 'Loading...';
  document.getElementById('text-meta').innerHTML = '';

  try {
    const resp = await fetch(`/api/pages/${pageId}/text`);
    const data = await resp.json();
    document.getElementById('text-modal-title').textContent = data.page_title || 'Page Text';
    document.getElementById('text-meta').innerHTML = `
      <div><strong>URL:</strong> <a href="${data.url}" target="_blank">${data.url}</a></div>
      <div><strong>Type:</strong> <span class="tag tag-${data.page_type}">${data.page_type}</span></div>
    `;
    document.getElementById('text-content').textContent = data.text_content || '(no text)';
  } catch(e) {
    document.getElementById('text-content').textContent = 'Error loading text';
  }
}

function closeModal(id) {
  document.getElementById(id).classList.remove('show');
}

// Close on overlay click
document.querySelectorAll('.modal-overlay').forEach(el => {
  el.addEventListener('click', e => { if (e.target === el) el.classList.remove('show'); });
});

// Close on Escape
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    document.querySelectorAll('.modal-overlay.show').forEach(m => m.classList.remove('show'));
  }
});

function esc(s) {
  if (!s) return '';
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}

// ── Init ──
loadFirms();
</script>

</body>
</html>
"""


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = 5000
    print(f"\n  PE Scraper GUI starting at http://localhost:{port}\n")

    # Open browser after a short delay
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()

    app.run(host="127.0.0.1", port=port, debug=False)
