import os
import json
import pandas as pd
from pathlib import Path
from typing import List

# Input (pipeline output)
IN_CSV = "cleaned_file.csv"

# Outputs
OUT_PAGE1 = "page1_runs.html"
OUT_COMPARE = "compare.html"
OUT_RUN_PLOTS = "run_plots.html"
PACKAGE_ROOT = Path(__file__).resolve().parent

# Metrics you want available for Page1/Compare (only those that exist in CSV are used)
FORCE_METRICS = [
    "% >= Q30", "Yield G", "Error Rate", "% Aligned", "% Read Pf",
    "Cluster Count", "Cluster Count Pf", "First Cycle Intensity", "% Occupied",
    "Reads", "Projected Yield G"
]


def _machine_filter_from_env():
    """Return the optional machine filter shared with the DB exporter."""
    raw = os.getenv("TRENDA_MACHINE", "LH00575").strip()
    if not raw or raw.lower() in {"*", "all", "any"}:
        return None
    return raw


def _guess_metrics(df: pd.DataFrame) -> List[str]:
    exclude = {
        "Date", "Pool ID", "Machine", "Run Name",
        "Samplesheet", "Samplesheet Match",
        "run_id", "run_name", "run_date", "pool_id",
        "Side", "Reagent Kit", "side", "reagent_kit",
    }
    numeric_cols = []
    for c in df.columns:
        if c in exclude:
            continue
        s = pd.to_numeric(df[c], errors="coerce")
        if s.notna().any():
            numeric_cols.append(c)
    return numeric_cols


def load_rows_from_csv(path: str):
    df = pd.read_csv(path)

    # InterOp CSVs store Reads Pf as a raw count. TrendA displays the
    # pass-filter percentage derived from total Reads, leaving the CSV intact.
    if "Reads Pf" in df.columns and "Reads" in df.columns:
        reads_pf = pd.to_numeric(df["Reads Pf"], errors="coerce")
        reads = pd.to_numeric(df["Reads"], errors="coerce")
        df["% Read Pf"] = ((reads_pf / reads) * 100).where(reads > 0)
    elif "Reads PF%" in df.columns:
        df["% Read Pf"] = df["Reads PF%"]
    elif "Reads Pf%" in df.columns:
        df["% Read Pf"] = df["Reads Pf%"]

    if "Run Name" not in df.columns:
        df["Run Name"] = df.get("Pool ID", "").astype(str)

    # Keep the original LH00575 default, but let MGL integration opt into all
    # machines with TRENDA_MACHINE=all.
    machine_filter = _machine_filter_from_env()
    if machine_filter and "Machine" in df.columns:
        expected = machine_filter.lower()
        df = df[df["Machine"].astype(str).str.lower() == expected].copy()

    # UK date: DD/MM/YYYY
    if "Date" in df.columns:
        d = pd.to_datetime(df["Date"], errors="coerce")
        df["Date"] = d.dt.strftime("%d/%m/%Y").fillna("")
    else:
        df["Date"] = ""

    # Metrics list
    metrics: List[str] = []
    if FORCE_METRICS:
        metrics = [m for m in FORCE_METRICS if m in df.columns]
    if not metrics:
        metrics = _guess_metrics(df)

    # Rows payload
    def _safe_text(v) -> str:
        try:
            if pd.isna(v):
                return ""
        except Exception:
            pass
        return str(v) if v is not None else ""

    rows = []
    for idx, r in df.iterrows():
        row = {
            "run_id": int(idx) + 1,
            "run_name": _safe_text(r.get("Run Name", "")),
            "run_date": _safe_text(r.get("Date", "")),
            "pool_id": _safe_text(r.get("Pool ID", "")),
            "side": _safe_text(r.get("Side", "")),
            "reagent_kit": _safe_text(r.get("Reagent Kit", "")),
        }
        for m in metrics:
            val = r.get(m, None)
            try:
                if pd.isna(val):
                    val = None
            except Exception:
                pass
            row[m] = val
        rows.append(row)

    # Sort by date desc (UK format)
    def _sort_key(x):
        s = x.get("run_date", "") or ""
        try:
            return pd.to_datetime(s, format="%d/%m/%Y", errors="coerce")
        except Exception:
            return pd.NaT

    rows.sort(key=_sort_key, reverse=True)
    return rows, metrics


def write_page1(rows, metrics, out_path):
    rows_json = json.dumps(rows)
    metrics_json = json.dumps(metrics)

    template = r"""<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Trend Analysis — Runs</title>
  <style>
    :root {
      --bg: #f3f6fb;
      --panel: #ffffff;
      --text: #1f2937;
      --muted: #64748b;
      --line: #dbe2ea;
      --accent: #0f766e;
      --accent-soft: #ccfbf1;
      --accent-2: #0ea5e9;
      --accent-3: #f59e0b;
      --row-hover: #f0f9ff;
      --row-selected: #ecfeff;
    }
    body {
      font-family: "Avenir Next", "Segoe UI", sans-serif;
      margin: 22px;
      max-width: 1500px;
      background:
        radial-gradient(circle at 100% 0%, #fff4db 0%, transparent 26%),
        radial-gradient(circle at 0% 0%, #dff6ff 0%, transparent 30%),
        linear-gradient(180deg, var(--bg) 0%, #ffffff 35%);
      color: var(--text);
    }
    .app-name {
      width: 100%;
      margin: 0 0 14px 0;
      text-align: center;
      font-size: 46px;
      font-weight: 900;
      letter-spacing: 1.2px;
      line-height: 1;
      background: linear-gradient(90deg, #0f766e 0%, #06b6d4 45%, #0369a1 100%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      text-shadow: 0 8px 22px rgba(14, 165, 233, 0.22);
    }
    .top {
      display:flex;
      gap:16px;
      flex-wrap:wrap;
      align-items:center;
      justify-content:space-between;
      margin-bottom:14px;
      background:var(--panel);
      border:1px solid var(--line);
      border-radius:16px;
      padding:14px 16px;
      box-shadow: 0 10px 24px rgba(15, 23, 42, 0.08);
    }
    .left-controls { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
    .left-controls h2 {
      margin:0;
      font-size:23px;
      margin-right:8px;
      letter-spacing:0.1px;
      background: linear-gradient(90deg, #0f766e 0%, #0369a1 65%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }
    .right-controls { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
    .filter-wrap { display:flex; align-items:center; gap:8px; }
    .search-input-wrap { position: relative; display: inline-flex; align-items: center; }
    .filter-label { font-size:12px; color:var(--muted); font-weight:600; }
    input[type="text"] {
      padding:9px 11px;
      border:1px solid var(--line);
      border-radius:10px;
      min-width:260px;
      background:#fff;
      color:var(--text);
      padding-right:34px;
    }
    #filterBox {
      min-width: 260px;
      width: 260px;
      height: 42px;
      border-radius: 11px;
      padding: 10px 34px 10px 14px;
      box-sizing: border-box;
    }
    .clear-search-btn {
      position:absolute;
      right:8px;
      top:50%;
      transform:translateY(-50%);
      width:20px;
      height:20px;
      border:0;
      border-radius:999px;
      background:#e2e8f0;
      color:#475569;
      cursor:pointer;
      font-weight:700;
      line-height:1;
      display:none;
      align-items:center;
      justify-content:center;
      padding:0;
    }
    .clear-search-btn:hover { background:#cbd5e1; }
    .runCheck { min-width: 0; width: 16px; height: 16px; padding: 0; margin: 0; }
    button { padding:10px 14px; border-radius:11px; border:1px solid var(--line); background:#fff; color:var(--text); cursor:pointer; font-weight:600; }
    button:hover { background:#f8fafc; }
    #openSelectedBtn, #openAllBtn {
      color: #ffffff;
      border-color: transparent;
      text-shadow: 0 1px 0 rgba(0, 0, 0, 0.12);
    }
    #openSelectedBtn {
      background: linear-gradient(180deg, #06b6d4 0%, #0284c7 100%);
      box-shadow: 0 6px 16px rgba(2, 132, 199, 0.28);
    }
    #openAllBtn {
      background: linear-gradient(180deg, #14b8a6 0%, #0f766e 100%);
      box-shadow: 0 6px 16px rgba(15, 118, 110, 0.28);
    }
    #openSelectedBtn:hover, #openAllBtn:hover { filter: brightness(1.05); }
    #clearBtn {
      border-color: #f5d0a8;
      background: linear-gradient(180deg, #fff7ed 0%, #ffedd5 100%);
      color: #9a3412;
    }
    #clearBtn:hover { border-color: var(--accent-3); background: #fff1de; }
    .muted { color:var(--muted); font-size:12px; }
    .pill {
      background: var(--accent-soft);
      color: #0f766e;
      border: 1px solid #99f6e4;
      border-radius: 999px;
      font-weight: 700;
      padding: 5px 10px;
      font-size: 12px;
    }
    .table-wrap {
      overflow-x:auto;
      border:1px solid var(--line);
      border-radius:12px;
      background:#fff;
      box-shadow: 0 8px 20px rgba(15, 23, 42, 0.05);
    }
    table { border-collapse:collapse; width:100%; font-size:12px; table-layout: fixed; }
    th, td { border:1px solid #e6edf4; padding:9px; text-align:left; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    th { background:#f8fafc; font-weight:700; position: sticky; top: 0; z-index: 1; }
    tbody tr:nth-child(even) td { background:#fcfdff; }
    tbody tr:hover td { background: var(--row-hover); }
    td a { color: #0369a1; font-weight: 600; }
    td a:hover { color: #0f766e; }
    .no-data {
      background: #fff1f2 !important;
      color: #be123c !important;
      font-weight: 700;
    }

    th.select-col, td.select-col {
      width: 55px; min-width: 55px; max-width: 55px; text-align: center;
    }
    th.run-col, td.run-col { width: 360px; max-width: 360px; }
    th.pool-col, td.pool-col { width: 260px; max-width: 260px; }
    th.date-col, td.date-col { width: 140px; max-width: 140px; }
    th.side-col, td.side-col { width: 90px; max-width: 90px; }
    th.reag-col, td.reag-col { width: 220px; max-width: 220px; }
    th.lj-col, td.lj-col { width: 250px; max-width: 250px; }
    th.lj-col {
      white-space: normal;
      overflow: visible;
      text-overflow: clip;
      line-height: 1.25;
    }
    .col-main { display:block; font-weight:700; }
    .col-warning {
      display:block;
      margin-top:3px;
      font-size:10px;
      font-weight:700;
      color:#b91c1c;
      text-transform: none;
    }
    tr.selected-row td { background: var(--row-selected); }
    th.sortable { cursor:pointer; }
    .lj-pill {
      display:inline-block;
      padding:4px 10px;
      border-radius:999px;
      font-size:11px;
      font-weight:700;
      border:1px solid transparent;
    }
    .lj-ok { background:#ecfdf5; color:#166534; border-color:#bbf7d0; }
    .lj-low { background:#fef2f2; color:#dc2626; border-color:#fecaca; }
    .lj-high { background:#eff6ff; color:#1d4ed8; border-color:#bfdbfe; }
    .lj-mixed { background:#fff1f2; color:#9f1239; border-color:#fecdd3; }
    .lj-nd { background:#f8fafc; color:#475569; border-color:#cbd5e1; }
  </style>
</head>
<body>

<div class="app-name">TrendA</div>
<div class="top">
  <div class="left-controls">
    <h2>Nova X (LH00575) — QC Metrics</h2>
    <button id="openSelectedBtn">Selected runs quality metrics</button>
    <button id="openAllBtn">All runs quality metrics</button>
    <button id="clearBtn">Clear selection</button>
  </div>

  <div class="right-controls">
    <span id="selectedCount" class="pill">Selected 0</span>
    <div class="filter-wrap">
    <span class="filter-label">Quick filter</span>
    <div class="search-input-wrap">
      <input id="filterBox" placeholder="e.g. Run_ID, Pool_ID, Side, Reagent Kit, Date" />
      <button id="clearFilterBtn" class="clear-search-btn" title="Clear search">×</button>
    </div>
    </div>
    <div id="status" class="muted">Ready</div>
  </div>
</div>

<div class="table-wrap">
  <table id="runsTable">
    <thead id="runsThead"></thead>
    <tbody id="runsTbody"></tbody>
  </table>
</div>

<script>
  const RUNS = __RUNS_JSON__;
  const METRICS = __METRICS_JSON__;
  const thead = document.getElementById("runsThead");
  const tbody = document.getElementById("runsTbody");
  const status = document.getElementById("status");
  const filterBox = document.getElementById("filterBox");
  const clearFilterBtn = document.getElementById("clearFilterBtn");
  const selectedCount = document.getElementById("selectedCount");
  const SELECTED_RUN_IDS = new Set();

  let SORT_COL = "run_date";
  let SORT_DIR = "desc";

  function setStatus(msg) { status.textContent = msg; }
  function refreshSelectedCount() { selectedCount.textContent = `Selected ${SELECTED_RUN_IDS.size}`; }

  function fmt(x) {
    if (x === null || x === undefined) return "No data";
    if (typeof x === "string" && x.trim() === "") return "No data";
    if (typeof x === "number") {
      const abs = Math.abs(x);
      if (abs >= 1000) return x.toFixed(0);
      if (abs >= 10) return x.toFixed(2);
      return x.toFixed(3);
    }
    return String(x);
  }

  function setCellText(td, rawVal) {
    const s = fmt(rawVal);
    td.textContent = s;
    if (s === "No data") td.classList.add("no-data");
  }

  function parseUKDateToISO(dmy) {
    if (!dmy) return "";
    const parts = String(dmy).split("/");
    if (parts.length !== 3) return "";
    const [dd, mm, yyyy] = parts;
    return `${yyyy}-${mm}-${dd}`;
  }

  function compareValues(a, b, col) {
    if (col === "run_date") {
      a = parseUKDateToISO(a);
      b = parseUKDateToISO(b);
    }
    a = (a === null || a === undefined) ? "" : a;
    b = (b === null || b === undefined) ? "" : b;

    const na = Number(a), nb = Number(b);
    const bothNumeric =
      !Number.isNaN(na) && !Number.isNaN(nb) &&
      String(a).trim() !== "" && String(b).trim() !== "";

    if (bothNumeric) return na - nb;
    return String(a).localeCompare(String(b));
  }

  function rowMatchesFilter(r, q) {
    if (!q) return true;
    q = q.toLowerCase();
    const a = (r.run_name || "").toLowerCase();
    const b = (r.pool_id || "").toLowerCase();
    const c = (r.side || "").toLowerCase();
    const d = (r.reagent_kit || "").toLowerCase();
    const e = (r.run_date || "").toLowerCase(); // DD/MM/YYYY
    const eIso = parseUKDateToISO(r.run_date || "").toLowerCase(); // YYYY-MM-DD
    return a.includes(q) || b.includes(q) || c.includes(q) || d.includes(q) || e.includes(q) || eIso.includes(q);
  }

  function buildLjStats() {
    const out = {};
    for (const m of METRICS) {
      const vals = RUNS.map(r => Number(r[m])).filter(v => Number.isFinite(v));
      if (!vals.length) {
        out[m] = null;
        continue;
      }
      const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
      const variance = vals.reduce((a, b) => a + ((b - mean) ** 2), 0) / vals.length;
      const sd = Math.sqrt(variance);
      out[m] = { mean, sd };
    }
    return out;
  }

  const LJ_STATS = buildLjStats();

  function overallPerformanceForRun(r) {
    let low = 0;
    let high = 0;
    let used = 0;

    for (const m of METRICS) {
      const s = LJ_STATS[m];
      const v = Number(r[m]);
      if (!s || !Number.isFinite(v) || !Number.isFinite(s.sd) || s.sd === 0) continue;
      used += 1;
      const z = (v - s.mean) / s.sd;
      if (z <= -2) low += 1;
      else if (z >= 2) high += 1;
    }

    if (!used) return { label: "No data", cls: "lj-nd", title: "No numeric metrics available for comparison." };
    if (!low && !high) return { label: "Within range", cls: "lj-ok", title: "Within ±2SD across available metrics." };
    if (low && !high) return { label: "Low", cls: "lj-low", title: `${low} metric(s) below -2SD.` };
    if (high && !low) return { label: "High", cls: "lj-high", title: `${high} metric(s) above +2SD.` };
    return { label: "High & Low", cls: "lj-mixed", title: `${low} low and ${high} high metric outlier(s).` };
  }

  function visibleRuns() {
    const q = (filterBox.value || "").trim();
    const arr = RUNS.filter(r => rowMatchesFilter(r, q));

    const dir = (SORT_DIR === "asc") ? 1 : -1;
    const col = SORT_COL;

    arr.sort((ra, rb) => {
      const va =
        col === "run_name" ? ra.run_name :
        col === "pool_id" ? ra.pool_id :
        col === "side" ? ra.side :
        col === "reagent_kit" ? ra.reagent_kit :
        col === "run_date" ? ra.run_date :
        "";
      const vb =
        col === "run_name" ? rb.run_name :
        col === "pool_id" ? rb.pool_id :
        col === "side" ? rb.side :
        col === "reagent_kit" ? rb.reagent_kit :
        col === "run_date" ? rb.run_date :
        "";
      return dir * compareValues(va, vb, col);
    });

    return arr;
  }

  function buildTableHeader() {
    const cols = [
      { label: "Select", key: null, cls: "select-col" },
      { label: "Run_ID", key: "run_name", cls: "run-col" },
      { label: "Pool_ID", key: "pool_id", cls: "pool-col" },
      { label: "Side", key: "side", cls: "side-col" },
      { label: "Reagent Kit", key: "reagent_kit", cls: "reag-col" },
      { label: "Date", key: "run_date", cls: "date-col" },
      {
        label: "Overall performance",
        warning: "Not validated - not for clinical use",
        key: null,
        cls: "lj-col"
      },
    ];

    const tr = document.createElement("tr");

    for (const c of cols) {
      const th = document.createElement("th");
      if (c.warning) {
        const main = document.createElement("span");
        main.className = "col-main";
        main.textContent = c.label;
        const warning = document.createElement("span");
        warning.className = "col-warning";
        warning.textContent = c.warning;
        th.appendChild(main);
        th.appendChild(warning);
      } else {
        th.textContent = c.label;
      }
      if (c.cls) th.classList.add(c.cls);
      if (c.key) {
        th.classList.add("sortable");
        th.title = "Click to sort";
        th.addEventListener("click", () => {
          if (SORT_COL === c.key) {
            SORT_DIR = (SORT_DIR === "asc") ? "desc" : "asc";
          } else {
            SORT_COL = c.key;
            SORT_DIR = (c.key === "run_date") ? "desc" : "asc";
          }
          buildTableBody();
        });
      }
      tr.appendChild(th);
    }

    thead.innerHTML = "";
    thead.appendChild(tr);
  }

  function buildTableBody() {
    tbody.innerHTML = "";

    const rowsToShow = visibleRuns();
    for (const r of rowsToShow) {
      const tr = document.createElement("tr");

      const td0 = document.createElement("td");
      td0.className = "select-col";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "runCheck";
      cb.dataset.runId = r.run_id;
      cb.checked = SELECTED_RUN_IDS.has(r.run_id);

      if (cb.checked) tr.classList.add("selected-row");

      cb.addEventListener("change", () => {
        if (cb.checked) {
          SELECTED_RUN_IDS.add(r.run_id);
          tr.classList.add("selected-row");
        } else {
          SELECTED_RUN_IDS.delete(r.run_id);
          tr.classList.remove("selected-row");
        }
        refreshSelectedCount();
      });

      td0.appendChild(cb);
      tr.appendChild(td0);

      const tdRun = document.createElement("td");
      tdRun.classList.add("run-col");
      const a = document.createElement("a");
      // Per-run overview page
      a.href = "run_plots.html?run=" + encodeURIComponent(String(r.run_name || ""));
      a.target = "_blank";
      a.textContent = fmt(r.run_name);
      tdRun.appendChild(a);
      tr.appendChild(tdRun);

      const tdPool = document.createElement("td");
      tdPool.classList.add("pool-col");
      setCellText(tdPool, r.pool_id);
      tr.appendChild(tdPool);

      const tdSide = document.createElement("td");
      tdSide.classList.add("side-col");
      setCellText(tdSide, r.side);
      tr.appendChild(tdSide);

      const tdReag = document.createElement("td");
      tdReag.classList.add("reag-col");
      setCellText(tdReag, r.reagent_kit);
      tr.appendChild(tdReag);

      const tdDate = document.createElement("td");
      tdDate.classList.add("date-col");
      setCellText(tdDate, r.run_date);
      tr.appendChild(tdDate);

      const tdLj = document.createElement("td");
      tdLj.classList.add("lj-col");
      const st = overallPerformanceForRun(r);
      const badge = document.createElement("span");
      badge.className = `lj-pill ${st.cls}`;
      badge.textContent = st.label;
      badge.title = st.title;
      tdLj.appendChild(badge);
      tr.appendChild(tdLj);

      tbody.appendChild(tr);
    }

    setStatus(`Showing ${rowsToShow.length} runs`);
    refreshSelectedCount();
  }

  function getSelectedRunIds() { return Array.from(SELECTED_RUN_IDS); }

  function openCompare(runIds) {
    if (!runIds.length) {
      setStatus("No runs selected. Tick some rows first.");
      return;
    }
    const qs = new URLSearchParams();
    qs.set("runs", runIds.join(","));
    window.open("compare.html?" + qs.toString(), "_blank");
  }

  document.getElementById("openSelectedBtn").addEventListener("click", () => {
    openCompare(getSelectedRunIds());
  });

  document.getElementById("openAllBtn").addEventListener("click", () => {
    openCompare(RUNS.map(r => r.run_id));
  });

  document.getElementById("clearBtn").addEventListener("click", () => {
    SELECTED_RUN_IDS.clear();
    document.querySelectorAll(".runCheck").forEach(cb => cb.checked = false);
    document.querySelectorAll("tr.selected-row").forEach(tr => tr.classList.remove("selected-row"));
    setStatus("Selection cleared.");
    refreshSelectedCount();
  });

  filterBox.addEventListener("input", buildTableBody);
  filterBox.addEventListener("input", () => {
    clearFilterBtn.style.display = filterBox.value ? "inline-flex" : "none";
  });
  clearFilterBtn.addEventListener("click", () => {
    filterBox.value = "";
    clearFilterBtn.style.display = "none";
    buildTableBody();
    filterBox.focus();
  });

  buildTableHeader();
  buildTableBody();
</script>

</body>
</html>
"""
    html = template.replace("__RUNS_JSON__", rows_json).replace("__METRICS_JSON__", metrics_json)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def write_compare(rows, metrics, out_path):
    rows_json = json.dumps(rows)
    metrics_json = json.dumps(metrics)

    template = r"""<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Trend Analysis — Compare</title>
  <script src="https://cdn.plot.ly/plotly-2.30.0.min.js"></script>
  <style>
    :root {
      --bg: #f3f6fb;
      --panel: #ffffff;
      --text: #1f2937;
      --muted: #64748b;
      --line: #dbe2ea;
      --accent: #0f766e;
      --accent-2: #0ea5e9;
      --accent-3: #f59e0b;
    }
    body {
      font-family: "Avenir Next", "Segoe UI", sans-serif;
      margin: 22px;
      max-width: 1500px;
      background:
        radial-gradient(circle at 100% 0%, #fff4db 0%, transparent 26%),
        radial-gradient(circle at 0% 0%, #dff6ff 0%, transparent 30%),
        linear-gradient(180deg, var(--bg) 0%, #ffffff 35%);
      color: var(--text);
    }
    .app-name {
      width: 100%;
      margin: 0 0 14px 0;
      text-align: center;
      font-size: 46px;
      font-weight: 900;
      letter-spacing: 1.2px;
      line-height: 1;
      background: linear-gradient(90deg, #0f766e 0%, #06b6d4 45%, #0369a1 100%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      text-shadow: 0 8px 22px rgba(14, 165, 233, 0.22);
    }
    .top {
      display:flex;
      gap:16px;
      flex-wrap:wrap;
      align-items:center;
      justify-content:space-between;
      margin-bottom:14px;
      background:var(--panel);
      border:1px solid var(--line);
      border-radius:16px;
      padding:14px 16px;
      box-shadow: 0 10px 24px rgba(15, 23, 42, 0.08);
    }
    .title-row { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
    .title-row h2 {
      margin:0;
      font-size:23px;
      letter-spacing:0.1px;
      background: linear-gradient(90deg, #0f766e 0%, #0369a1 65%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }
    .metric-wrap { display:flex; align-items:center; gap:8px; }
    .search-wrap { display:flex; align-items:center; gap:8px; }
    .search-input-wrap { position: relative; display: inline-flex; align-items: center; }
    .metric-label { font-size:12px; color:var(--muted); font-weight:600; }
    select {
      padding:9px 11px;
      border:1px solid var(--line);
      border-radius:10px;
      min-width:320px;
      background:#fff;
      color:var(--text);
    }
    input[type="text"] {
      padding:9px 11px;
      border:1px solid var(--line);
      border-radius:10px;
      min-width:260px;
      background:#fff;
      color:var(--text);
      padding-right:34px;
    }
    .clear-search-btn {
      position:absolute;
      right:8px;
      top:50%;
      transform:translateY(-50%);
      width:20px;
      height:20px;
      border:0;
      border-radius:999px;
      background:#e2e8f0;
      color:#475569;
      cursor:pointer;
      font-weight:700;
      line-height:1;
      display:none;
      align-items:center;
      justify-content:center;
      padding:0;
    }
    .clear-search-btn:hover { background:#cbd5e1; }
    .muted { color:var(--muted); font-size:12px; }
    .pill {
      background: linear-gradient(180deg, #ecfeff 0%, #cffafe 100%);
      color: #0f766e;
      border: 1px solid #99f6e4;
      border-radius: 999px;
      font-weight: 700;
      padding: 5px 10px;
      font-size: 12px;
    }
    #plot {
      margin-top: 14px;
      border:1px solid var(--line);
      border-radius:12px;
      padding:12px;
      background:#fff;
      box-shadow: 0 8px 20px rgba(15, 23, 42, 0.05);
    }
    .color-legend {
      margin-top: 10px;
      display: flex;
      align-items: center;
      gap: 16px;
      flex-wrap: wrap;
      font-size: 12px;
      color: var(--muted);
      font-weight: 600;
    }
    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 7px;
    }
    .legend-dot {
      width: 11px;
      height: 11px;
      border-radius: 999px;
      display: inline-block;
      border: 1.5px solid #0f172a;
    }
    .no-data {
      background: #fff1f2 !important;
      color: #be123c !important;
      font-weight: 700;
    }
  </style>
</head>
<body>

<div class="app-name">TrendA</div>
<div class="top">
  <div class="title-row">
    <h2>Compare runs</h2>
    <div class="metric-wrap">
      <span class="metric-label">Select metric</span>
      <select id="metricSelect2"></select>
    </div>
    <div class="search-wrap">
      <span class="metric-label">Search</span>
      <div class="search-input-wrap">
        <input id="pointSearch" type="text" placeholder="Run / Pool / Date" />
        <button id="clearPointSearchBtn" class="clear-search-btn" title="Clear search">×</button>
      </div>
    </div>
  </div>

  <div id="status2" class="pill">Ready</div>
</div>

<div class="color-legend">
  <span class="legend-item"><span class="legend-dot" style="background: #22c55e;"></span>Green: within range (mean ±2 SD)</span>
  <span class="legend-item"><span class="legend-dot" style="background: #dc2626;"></span>Red: low (&lt; mean -2 SD)</span>
  <span class="legend-item"><span class="legend-dot" style="background: #0ea5e9;"></span>Blue: high (&gt; mean +2 SD)</span>
  <span class="legend-item">○ Circle: standard Pool ID format (`Pool_XXXX`)</span>
  <span class="legend-item">◆ Diamond: non-standard Pool ID format</span>
</div>

<div id="plot"></div>

<script>
  const RUNS = __RUNS_JSON__;
  const METRICS = __METRICS_JSON__;

  const metricSelect2 = document.getElementById("metricSelect2");
  const pointSearch = document.getElementById("pointSearch");
  const clearPointSearchBtn = document.getElementById("clearPointSearchBtn");
  const status2 = document.getElementById("status2");

  function setStatus2(msg) { status2.textContent = msg; }

  function fmt(x) {
    if (x === null || x === undefined) return "No data";
    if (typeof x === "string" && x.trim() === "") return "No data";
    if (typeof x === "number") {
      const abs = Math.abs(x);
      if (abs >= 1000) return x.toFixed(0);
      if (abs >= 10) return x.toFixed(2);
      return x.toFixed(3);
    }
    return String(x);
  }

  function buildMetricDropdown2() {
    metricSelect2.innerHTML = "";
    for (const m of METRICS) {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m;
      metricSelect2.appendChild(opt);
    }
  }

  function parseUKDateToISO(dmy) {
    if (!dmy) return "";
    const parts = String(dmy).split("/");
    if (parts.length !== 3) return "";
    const [dd, mm, yyyy] = parts;
    return `${yyyy}-${mm}-${dd}`;
  }

  function parseQuery() {
    const qs = new URLSearchParams(window.location.search);
    const metric = qs.get("metric") || (METRICS[0] || "");
    const runsStr = qs.get("runs") || "";
    const runIds = runsStr.split(",").filter(Boolean).map(x => Number(x));
    return { metric, runIds };
  }

  function plot(metric, runIds) {
    const selected = RUNS.filter(r => runIds.includes(r.run_id));
    if (!selected.length) {
      Plotly.purge("plot");
      setStatus2("No runs passed in URL.");
      return;
    }

    selected.sort((a,b) => parseUKDateToISO(a.run_date).localeCompare(parseUKDateToISO(b.run_date)));

    const x = selected.map(r => parseUKDateToISO(r.run_date));
    const y = selected.map(r => r[metric]);
    const yn = y.map(v => Number(v));
    const validSelected = yn.filter(v => Number.isFinite(v));
    const validAll = RUNS
      .map(r => Number(r[metric]))
      .filter(v => Number.isFinite(v));
    const poolOk = selected.map(r => /^Pool_\d{4}$/.test(String(r.pool_id || "")));
    const q = (pointSearch.value || "").trim().toLowerCase();
    const matchMask = selected.map((r, i) => {
      if (!q) return true;
      const hay = `${r.run_name || ""} ${r.pool_id || ""} ${r.run_date || ""} ${fmt(y[i])}`.toLowerCase();
      return hay.includes(q);
    });
    const matchCount = matchMask.filter(Boolean).length;
    const hover = selected.map(r =>
      `Run: ${r.run_name}<br>Pool: ${r.pool_id}<br>Date: ${r.run_date}<br>${metric}: ${fmt(r[metric])}`
    );

    let mean = null;
    let sd = null;
    if (validAll.length) {
      // Levey-Jennings baseline is calculated from all available runs.
      mean = validAll.reduce((a, b) => a + b, 0) / validAll.length;
      const variance = validAll.reduce((a, b) => a + ((b - mean) ** 2), 0) / validAll.length;
      sd = Math.sqrt(variance);
    }

    const trace = {
      x, y,
      type: "scatter",
      mode: "markers",
      marker: {
        size: selected.map((r, i) => matchMask[i] ? 11 : 7),
        symbol: selected.map((r, i) => poolOk[i] ? 'circle' : 'diamond'),
        color: selected.map((r, i) => {
          if (!matchMask[i]) return "#cbd5e1"; // fade non-matches while searching
          const v = Number(y[i]);
          if (!Number.isFinite(v)) return "#9ca3af"; // missing metric value
          if (mean === null || sd === null) return "#9ca3af"; // no baseline
          if (v < mean - 2 * sd) return "#dc2626"; // red for low
          if (v > mean + 2 * sd) return "#0ea5e9"; // blue for high
          return "#22c55e"; // green for within range
        }),
        line: {
          color: selected.map((r, i) => matchMask[i] ? "#0f172a" : "#94a3b8"),
          width: selected.map((r, i) => matchMask[i] ? 2 : 1)
        }
      },
      text: hover,
      hoverinfo: "text",
      customdata: selected.map(r => r.run_name),
      name: metric
    };

    const layout = {
      title: `Compare (${selected.length} runs) — ${metric}`,
      dragmode: "zoom",
      xaxis: {
        title: { text: "Run date", standoff: 18 },
        type: "date",
        tickformat: "%d/%m/%Y",
        automargin: true,
        fixedrange: false,
        gridcolor: "#eef2f7"
      },
      yaxis: {
        title: { text: metric, standoff: 18 },
        automargin: true,
        fixedrange: false,
        gridcolor: "#eef2f7"
      },
      margin: { t: 60, l: 120, r: 120, b: 85 },
      plot_bgcolor: "#ffffff",
      paper_bgcolor: "#ffffff",
      shapes: [],
      annotations: [],
    };

    // Add small date padding so edge points/labels are not cramped.
    // The padded range is also reused for the SD guide lines so they are
    // tied to the same x-axis that the data points use during zooming.
    const xNums = x
      .map(d => Date.parse(d))
      .filter(n => Number.isFinite(n));
    let guideX0 = x[0];
    let guideX1 = x[x.length - 1];
    if (xNums.length) {
      const minX = Math.min(...xNums);
      const maxX = Math.max(...xNums);
      const padMs = Math.max((maxX - minX) * 0.04, 2 * 24 * 60 * 60 * 1000); // >=2 days
      guideX0 = new Date(minX - padMs).toISOString();
      guideX1 = new Date(maxX + padMs).toISOString();
      layout.xaxis.range = [
        guideX0,
        guideX1,
      ];
    }

    if (mean !== null && sd !== null) {
      const levels = [
        { label: "-3 SD", val: mean - 3 * sd, color: "#dc2626", dash: "dot" },
        { label: "-2 SD", val: mean - 2 * sd, color: "#ef4444", dash: "dot" },
        { label: "-1 SD", val: mean - 1 * sd, color: "#f97316", dash: "dot" },
        { label: "Mean",  val: mean,          color: "#f59e0b", dash: "dash" },
        { label: "+1 SD", val: mean + 1 * sd, color: "#22c55e", dash: "dot" },
        { label: "+2 SD", val: mean + 2 * sd, color: "#16a34a", dash: "dot" },
        { label: "+3 SD", val: mean + 3 * sd, color: "#15803d", dash: "dot" },
      ];
      const firstVal = levels[0].val;
      const allLevelsSame = levels.every(l => Math.abs(l.val - firstVal) < 1e-12);
      for (const l of levels) {
        layout.shapes.push({
          type: "line",
          xref: "x",
          yref: "y",
          x0: guideX0,
          x1: guideX1,
          y0: l.val,
          y1: l.val,
          line: { color: l.color, width: 1.8, dash: l.dash },
        });
      }

      if (!allLevelsSame) {
        for (const l of levels) {
          layout.annotations.push({
            xref: "paper",
            yref: "y",
            x: 1.01,
            y: l.val,
            xanchor: "left",
            yanchor: "middle",
            align: "left",
            showarrow: false,
            text: l.label,
            font: { size: 11, color: l.color }
          });
        }
      }
    }

    Plotly.newPlot("plot", [trace], layout, {
      displayModeBar: true,
      scrollZoom: true,
      doubleClick: "reset"
    });
    // Add click handler after each plot update
    document.getElementById('plot').on('plotly_click', function(data){
      const point = data.points[0];
      const runName = point.customdata;
      window.open(`run_plots.html?run=${encodeURIComponent(runName)}`, '_blank');
    });
    if (mean !== null && sd !== null) {
      const above = validSelected.filter(v => v > mean).length;
      const below = validSelected.filter(v => v < mean).length;
      const nonStandardPools = poolOk.filter(ok => !ok).length;
      const searchMsg = q ? ` · Matches ${matchCount}` : "";
      setStatus2(`Plotted ${selected.length} run(s) · Baseline ${validAll.length} total run(s) · Mean ${fmt(mean)} · SD ${fmt(sd)} · Above mean ${above} · Below mean ${below} · Non-standard Pool_ID ${nonStandardPools}${searchMsg}`);
    } else {
      setStatus2(`No numeric data found for metric "${metric}" in the current dataset.`);
      status2.classList.add("no-data");
      return;
    }
    status2.classList.remove("no-data");
  }

  buildMetricDropdown2();

  const q = parseQuery();
  metricSelect2.value = q.metric;

  plot(metricSelect2.value, q.runIds);

  metricSelect2.addEventListener("change", () => {
    const { runIds } = parseQuery();
    plot(metricSelect2.value, runIds);
  });

  pointSearch.addEventListener("input", () => {
    clearPointSearchBtn.style.display = pointSearch.value ? "inline-flex" : "none";
    const { runIds } = parseQuery();
    plot(metricSelect2.value, runIds);
  });

  clearPointSearchBtn.addEventListener("click", () => {
    pointSearch.value = "";
    clearPointSearchBtn.style.display = "none";
    const { runIds } = parseQuery();
    plot(metricSelect2.value, runIds);
    pointSearch.focus();
  });
</script>

</body>
</html>
"""
    html = template.replace("__RUNS_JSON__", rows_json).replace("__METRICS_JSON__", metrics_json)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def write_run_plots_overview_only(rows, metrics, out_path: str):
    # This is the SAME single-file approach you already had:
    # run_plots.html?run=<RUN_NAME>
    runs_json = json.dumps(rows)
    metrics_json = json.dumps(metrics)

    template = r"""<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Run overview</title>
  <style>
    :root {
      --bg: #f3f6fb;
      --panel: #ffffff;
      --text: #1f2937;
      --muted: #64748b;
      --line: #dbe2ea;
    }
    body {
      font-family: "Avenir Next", "Segoe UI", sans-serif;
      margin: 22px;
      max-width: 1500px;
      background:
        radial-gradient(circle at 100% 0%, #fff4db 0%, transparent 26%),
        radial-gradient(circle at 0% 0%, #dff6ff 0%, transparent 30%),
        linear-gradient(180deg, var(--bg) 0%, #ffffff 35%);
      color: var(--text);
    }
    .app-name {
      width: 100%;
      margin: 0 0 14px 0;
      text-align: center;
      font-size: 46px;
      font-weight: 900;
      letter-spacing: 1.2px;
      line-height: 1;
      background: linear-gradient(90deg, #0f766e 0%, #06b6d4 45%, #0369a1 100%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
      text-shadow: 0 8px 22px rgba(14, 165, 233, 0.22);
    }
    .top {
      display:flex;
      align-items:center;
      justify-content:space-between;
      gap:12px;
      flex-wrap:wrap;
      background:var(--panel);
      border:1px solid var(--line);
      border-radius:16px;
      padding:14px 16px;
      box-shadow: 0 10px 24px rgba(15, 23, 42, 0.08);
      margin-bottom:14px;
    }
    h2 {
      margin:0;
      font-size:23px;
      letter-spacing:0.1px;
      background: linear-gradient(90deg, #0f766e 0%, #0369a1 65%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }
    .muted { color:var(--muted); font-size:12px; }
    .pill {
      background: linear-gradient(180deg, #fff7ed 0%, #ffedd5 100%);
      color: #9a3412;
      border: 1px solid #fed7aa;
      border-radius: 999px;
      font-weight: 700;
      padding: 5px 10px;
      font-size: 12px;
    }
    .card {
      border:1px solid var(--line);
      border-radius:14px;
      padding:12px;
      margin-top:12px;
      background:#fff;
      box-shadow: 0 8px 20px rgba(15, 23, 42, 0.05);
    }
    .meta-grid {
      margin-top:8px;
      display:grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap:8px;
    }
    .meta-item {
      border:1px solid #e6edf4;
      background:#f8fafc;
      border-radius:10px;
      padding:8px 10px;
    }
    .meta-label {
      font-size:11px;
      color:#64748b;
      letter-spacing:0.2px;
      text-transform:uppercase;
      font-weight:700;
      margin-bottom:3px;
    }
    .meta-value {
      font-size:13px;
      color:#1f2937;
      font-weight:600;
      word-break:break-word;
      line-height:1.3;
    }
    .meta-value.no-data {
      color:#be123c;
      background:#fff1f2;
      border:1px solid #fecdd3;
      border-radius:8px;
      padding:3px 6px;
      display:inline-block;
    }
    .status-pill {
      display:inline-block;
      padding:4px 10px;
      border-radius:999px;
      font-size:11px;
      font-weight:700;
      border:1px solid transparent;
    }
    .st-within { background:#ecfdf5; color:#166534; border-color:#bbf7d0; }
    .st-low { background:#fef2f2; color:#dc2626; border-color:#fecaca; }
    .st-high { background:#eff6ff; color:#1d4ed8; border-color:#bfdbfe; }
    .st-nd { background:#f8fafc; color:#475569; border-color:#cbd5e1; }
    table { border-collapse:collapse; width:100%; margin-top:10px; font-size:12px; table-layout:fixed; }
    th, td { border:1px solid #e6edf4; padding:9px; text-align:left; vertical-align:middle; }
    th { background:#f8fafc; font-weight:700; }
    th.metric-col, td.metric-col { width:36%; }
    th.value-col, td.value-col { width:24%; }
    th.status-col, td.status-col { width:40%; }
    th.status-col {
      white-space: normal;
      line-height: 1.25;
    }
    th.status-col .col-main { display:block; font-weight:700; }
    th.status-col .col-warning {
      display:block;
      margin-top:3px;
      font-size:10px;
      font-weight:700;
      color:#b91c1c;
      text-transform:none;
    }
    tbody tr:nth-child(even) td { background:#fcfdff; }
    .no-data {
      background: #fff1f2 !important;
      color: #be123c !important;
      font-weight: 700;
    }
  </style>
</head>
<body>

<div class="app-name">TrendA</div>
<div class="top">
  <h2 id="hdr">Run —</h2>
</div>

<div class="card">
  <h3>Overview</h3>
  <div id="ovMeta" class="meta-grid"></div>
  <div style="overflow-x:auto;">
    <table>
      <thead><tr><th class="metric-col">Metric</th><th class="value-col">Value</th><th class="status-col"><span class="col-main">Status</span><span class="col-warning">Not validated - not for clinical use</span></th></tr></thead>
      <tbody id="ovTbody"></tbody>
    </table>
  </div>
</div>

<script>
  const RUNS = __RUNS_JSON__;
  const METRICS = __METRICS_JSON__;

  function getRunFromQuery() {
    const qs = new URLSearchParams(window.location.search);
    return qs.get("run") || "";
  }

  function fmt(x) {
    if (x === null || x === undefined) return "No data";
    if (typeof x === "string" && x.trim() === "") return "No data";
    if (typeof x === "number") {
      const abs = Math.abs(x);
      if (abs >= 1000) return x.toFixed(0);
      if (abs >= 10) return x.toFixed(2);
      return x.toFixed(3);
    }
    return String(x);
  }

  function escHtml(x) {
    return String(x ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function metaItem(label, value) {
    const v = fmt(value);
    const noDataClass = v === "No data" ? " no-data" : "";
    return `
      <div class="meta-item">
        <div class="meta-label">${escHtml(label)}</div>
        <div class="meta-value${noDataClass}">${escHtml(v)}</div>
      </div>
    `;
  }

  function metricBaselines() {
    const out = {};
    for (const m of METRICS) {
      const vals = RUNS.map(r => Number(r[m])).filter(v => Number.isFinite(v));
      if (!vals.length) {
        out[m] = null;
        continue;
      }
      const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
      const variance = vals.reduce((a, b) => a + ((b - mean) ** 2), 0) / vals.length;
      const sd = Math.sqrt(variance);
      out[m] = { mean, sd };
    }
    return out;
  }

  const BASELINES = metricBaselines();

  function metricStatus(metric, rawVal) {
    const v = Number(rawVal);
    const b = BASELINES[metric];
    if (!b || !Number.isFinite(v) || !Number.isFinite(b.sd)) {
      return { label: "No data", cls: "st-nd", title: "No numeric value or baseline." };
    }
    if (b.sd === 0) {
      return { label: "Within range", cls: "st-within", title: `All runs have same value (mean ${fmt(b.mean)}, SD 0).` };
    }
    if (v < b.mean - 2 * b.sd) {
      return { label: "Low", cls: "st-low", title: `Below -2SD (mean ${fmt(b.mean)}, SD ${fmt(b.sd)}).` };
    }
    if (v > b.mean + 2 * b.sd) {
      return { label: "High", cls: "st-high", title: `Above +2SD (mean ${fmt(b.mean)}, SD ${fmt(b.sd)}).` };
    }
    return { label: "Within range", cls: "st-within", title: `Within ±2SD (mean ${fmt(b.mean)}, SD ${fmt(b.sd)}).` };
  }

  function renderOverview(runName) {
    const ovMeta = document.getElementById("ovMeta");
    const ovTbody = document.getElementById("ovTbody");

    const row = RUNS.find(r => String(r.run_name || "") === String(runName || ""));
    if (!row) {
      ovMeta.textContent = "";
      ovTbody.innerHTML = "";
      return;
    }

    ovMeta.innerHTML = [
      metaItem("Run ID", row.run_name || ""),
      metaItem("Pool ID", row.pool_id || ""),
      metaItem("Side", row.side || ""),
      metaItem("Reagent", row.reagent_kit || ""),
      metaItem("Date", row.run_date || ""),
    ].join("");

    ovTbody.innerHTML = "";
    for (const m of METRICS) {
      const tr = document.createElement("tr");
      const tdM = document.createElement("td");
      const tdV = document.createElement("td");
      const tdS = document.createElement("td");
      tdM.className = "metric-col";
      tdV.className = "value-col";
      tdS.className = "status-col";
      tdM.textContent = m;
      const val = fmt(row[m]);
      tdV.textContent = val;
      if (val === "No data") tdV.classList.add("no-data");
      const st = metricStatus(m, row[m]);
      const badge = document.createElement("span");
      badge.className = `status-pill ${st.cls}`;
      badge.textContent = st.label;
      badge.title = st.title;
      tdS.appendChild(badge);
      tr.appendChild(tdM);
      tr.appendChild(tdV);
      tr.appendChild(tdS);
      ovTbody.appendChild(tr);
    }
  }

  const run = getRunFromQuery();
  document.getElementById("hdr").textContent = "Run — " + run;
  renderOverview(run);
</script>

</body>
</html>
"""
    html = (
        template
        .replace("__RUNS_JSON__", runs_json)
        .replace("__METRICS_JSON__", metrics_json)
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def _output_root(output_dir=None) -> Path:
    root = Path(output_dir or os.getenv("TRENDA_OUTPUT_ROOT", str(PACKAGE_ROOT)))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _data_root(input_csv=None, output_root=None) -> Path:
    """Return the directory TrendA reads its cleaned CSV from.

    Teaching note:
    - ``TRENDA_OUTPUT_ROOT`` is where generated HTML/CSV artifacts are written.
    - ``TRENDA_DATA_ROOT`` lets container deployments read ``cleaned_file.csv``
      from a writable runtime directory without assuming the source checkout is
      writable.
    """
    if input_csv:
        return Path(input_csv).parent
    root = Path(os.getenv("TRENDA_DATA_ROOT") or output_root or PACKAGE_ROOT)
    return root


def main(input_csv=None, output_dir=None):
    root = _output_root(output_dir)
    data_root = _data_root(input_csv, root)
    input_path = Path(input_csv) if input_csv else data_root / IN_CSV
    if not input_path.exists():
        raise FileNotFoundError(f"Input CSV not found: {input_path}")

    rows, metrics = load_rows_from_csv(str(input_path))

    if not rows:
        print("⚠️ No rows loaded from CSV (after LH00575 filter). Check Machine column.")
    else:
        print(f"✅ Loaded {len(rows)} runs from: {input_path}")
        print(f"✅ Metrics shown: {len(metrics)} columns")

    # Keep these exactly (page1 compare graph ✅)
    page1_path = root / OUT_PAGE1
    compare_path = root / OUT_COMPARE
    run_plots_path = root / OUT_RUN_PLOTS

    write_page1(rows, metrics, page1_path)
    write_compare(rows, metrics, compare_path)

    # Per-run overview page ✅ (no graphs, no tabs, no plotly)
    write_run_plots_overview_only(rows, metrics, run_plots_path)

    print(f"✅ Wrote: {page1_path}")
    print(f"✅ Wrote: {compare_path}")
    print(f"✅ Wrote: {run_plots_path}")
    return page1_path, compare_path, run_plots_path


if __name__ == "__main__":
    main()
