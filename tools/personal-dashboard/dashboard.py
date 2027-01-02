#!/usr/bin/env python3
"""
Personal Dashboard — jm
Points/day and time/day stacked bar charts + AI turns/day
Run: python3 dashboard.py
Then open: http://localhost:5558
"""

import base64
import json
import os
import re
import sys
import subprocess
import threading
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, date, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py
sys.path.insert(0, str(Path(__file__).parent))
import jmreads  # noqa: E402  /jmreads Goodreads-style page (hcmc reviews / o315)
import events  # noqa: E402  /slice: points + time as one table, sliced by project or source


def _tz() -> ZoneInfo:
    """Live-resolved active timezone — see lib/daytime.py. Not cached: an
    in-progress /travel change or an OS TZ change must be picked up on the
    next call, not frozen at import (this server is long-lived)."""
    return daytime.active_zone()

import openpyxl
from flask import Flask, render_template_string, jsonify, request

# GA4 imports (optional — dashboard works without analytics)
try:
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import (
        RunReportRequest, DateRange, Metric, Dimension, OrderBy,
    )
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    GA4_AVAILABLE = True
except ImportError:
    GA4_AVAILABLE = False

# Load .env file if present (for local dev without exporting vars)
_env_file = Path(__file__).parent / ".env"
if _env_file.exists():
    for _line in _env_file.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

app = Flask(__name__)

EXPECTED_HOST = "ix"
_host_marker = Path.home() / ".claude" / ".host-name"
_current_host = _host_marker.read_text().strip() if _host_marker.exists() else "unknown"


@app.before_request
def _enforce_canonical_host():
    if _current_host == EXPECTED_HOST:
        return None
    return (
        f"""<!doctype html><html><head><title>Wrong Host</title>
<style>
  html,body{{margin:0;height:100%;background:#b00020;color:#fff;
    font:600 28px/1.4 -apple-system,BlinkMacSystemFont,sans-serif;
    display:flex;align-items:center;justify-content:center;text-align:center}}
  .box{{padding:2em;max-width:640px}}
  code{{background:rgba(0,0,0,.25);padding:.1em .4em;border-radius:4px;font-size:.9em}}
</style></head><body><div class="box">
<div style="font-size:64px">⚠</div>
<div>This dashboard only serves canonical data from <code>{EXPECTED_HOST}</code>.</div>
<div style="margin-top:.6em;font-weight:400;font-size:.7em;opacity:.85">
You're on <code>{_current_host}</code> — bookmark <code>http://ix.local:5558</code> instead.
</div></div></body></html>""",
        503,
        {"Content-Type": "text/html; charset=utf-8"},
    )


_VAULT_EXCEL = Path.home() / "OneDrive" / "vault-excel"


_NEON_NAME_RE = r"Neon分v[\d.]+\.xlsx$"
# Current workbook name, matching the rest of the stack (/0t,
# refresh-points-cache.sh). Bump on the next version rename.
_NEON_FALLBACK_NAME = "Neon分v12.2.xlsx"


def _resolve_neon_path():
    """Newest Neon分v*.xlsx by version number, else the hardcoded current name.

    The old hardcoded Neon-current.xlsx vanished in the v12.2 rename and every
    xlwings read silently nulled out, so the cache card went blank. NB: under
    launchd this process has no Full Disk Access, so the glob lists nothing
    and the fallback name is what actually gets used there -- the glob only
    helps interactive runs survive a future rename. launchd reads survive a
    rename via the open-workbook match in load_cache_data.
    """
    candidates = []
    try:
        # OneDrive's file provider intermittently fails the scandir with
        # EINTR (seen 2026-10-18: the whole dashboard crash-looped at import
        # because this module-level glob raised InterruptedError). Any OS
        # hiccup here just means "use the fallback name", never a crash.
        names = list(_VAULT_EXCEL.glob("Neon分v*.xlsx"))
    except OSError as e:
        print(f"WARN: neon glob failed ({e}); using {_NEON_FALLBACK_NAME}",
              file=sys.stderr)
        names = []
    for p in names:
        m = re.match(r"Neon分v([\d.]+)\.xlsx$", p.name)
        if not m:
            continue
        try:
            ver = tuple(int(x) for x in m.group(1).split("."))
        except ValueError:
            continue
        candidates.append((ver, p))
    # The workbook the ledger is seeded from wins over "newest version": v13
    # (a stale copy) and v14 (the daily read-only export of the ledger) both
    # outrank it by number and neither is where writes land.
    for _ver, p in candidates:
        if p.name == _NEON_FALLBACK_NAME:
            return p
    if candidates:
        return max(candidates)[1]
    return _VAULT_EXCEL / _NEON_FALLBACK_NAME


NEON_PATH = _resolve_neon_path()


def _no_excel():
    """2026-12-19: v12.2 is retired and Excel on Ix is closed. The xlwings
    fallbacks below ran when a book read failed; today they would launch
    Excel on a stale workbook (v13, once v12.2 is archived) and show old
    numbers as live. A failed book read now shows a blank and a log line."""
    raise RuntimeError("Excel fallback retired (the book is the only store)")

EMAIL_GIST_ID = "7c08fd1a83c8f3bbab3917bdb3d33df1"

# ── Column mappings ────────────────────────────────────────────────────────────
# 0分 sheet: column index (1-based) → label + domain
POINTS_COLS = {
    16: {"label": "-1₦", "domain": None,    "color": "#9e9e9e"},  # P
    17: {"label": "0₲",  "domain": None,    "color": "#0a0a0a"},  # Q — Abyss
    18: {"label": "i9",  "domain": "i9",    "color": "#2979ff"},  # R
    19: {"label": "m5",  "domain": "m5x2",  "color": "#d50032"},  # S
    20: {"label": "个",  "domain": "g245",  "color": "#00e676"},  # T
    21: {"label": "媒",  "domain": "hcmc",  "color": "#0d3b66"},  # U
    22: {"label": "思",  "domain": None,    "color": "#7c4dff"},  # V
    23: {"label": "hcb", "domain": "hcb",   "color": "#f81d78"},  # W
    24: {"label": "xk",  "domain": "xk87",  "color": "#fd6c1d"},  # X
    25: {"label": "社",  "domain": "s897",  "color": "#1b5e20"},  # Y
}

# Toggl project code → color (neon palette)
PROJECT_COLORS = {
    "g245":  "#00e676",  # Matrix
    "h335":  "#00bfa5",  # Miami Vice
    "hcb":   "#f81d78",  # Bubblegum Shock
    "hcbp":  "#ff4081",  # Flamingo
    "hcm":   "#470bf6",  # Ultraviolet
    "hcmc":  "#0d3b66",  # Deep Sea
    "hcmc2": "#ffd600",  # Lightning
    "hci":   "#63ede0",  # Vaporwave
    "i444":  "#616161",  # Graphite
    "i447":  "#303030",  # Shadow
    "i9":    "#2979ff",  # Electric Blue
    "infra": "#9e9e9e",  # Concrete
    "m5x2":  "#d50032",  # Crimson
    "m828":  "#9b0023",  # Velvet
    "n156":  "#1249b4",  # Sapphire
    "q5n7":  "#c3fc0d",  # Radioactive
    "qz12":  "#aa00ff",  # Purple Haze
    "s897":  "#1b5e20",  # Emerald Shadow
    "xk87":  "#fd6c1d",  # Tangerine Dream
    "xk88":  "#e65100",  # Molten
    "epcn":  "#00bfa5",  # Miami Vice
    "家":    "#00bfa5",  # Miami Vice (teal)
    "睡觉":  "#303030",  # Shadow
    "no project": "#424242",
}

PROJECT_ID_TO_CODE = {
    108537163: "g245", 153212856: "h335", 154064792: "hcb", 108359995: "hcm",
    109932707: "hcmc", 109216950: "hci", 158134455: "i447", 209635316: "i9",
    108359987: "m5x2", 112310620: "m828", 152057340: "qz12", 109719141: "s897",
    163129781: "xk87", 108433670: "xk88", 108547409: "家", 108358083: "睡觉",
    150114323: "epcn", 120844877: "infra", 108357451: "n156", 174372636: "q5n7",
    185952786: "i444", 160959920: "h5c7", 45122191: "f8", 108360024: "hcbp",
    108359992: "hcmc2",
}

DAYS = 30

# 地支 2-hour blocks (卯..亥, 04:00-22:00) — skips the 22:00-04:00 sleep
# window. Mirrors scripts/build-order-daemon.py's BRANCH_HOURS; G:O are the
# per-block points columns in the 0分 sheet (see g245/CLAUDE.md's column map).
BRANCH_BLOCKS = [
    ("卯", 4, "G"), ("辰", 6, "H"), ("巳", 8, "I"), ("午", 10, "J"),
    ("未", 12, "K"), ("申", 14, "L"), ("酉", 16, "M"), ("戌", 18, "N"),
    ("亥", 20, "O"),
]
N_BLOCKS_PER_DAY = len(BRANCH_BLOCKS)
GRANULAR_BLOCK_DAYS = 3  # trailing days shown in the per-block chart view (27 bars)


def _block_index_for_hour(hour):
    """0-8 index into BRANCH_BLOCKS for a wall-clock hour, or None if asleep (22-04)."""
    for i, (_, start_hour, _) in enumerate(BRANCH_BLOCKS):
        if start_hour <= hour < start_hour + 2:
            return i
    return None


# GA4 config
GA4_PROPERTY_ID = os.environ.get("GA4_PROPERTY_ID", "")
GA4_OAUTH_KEYS = Path(__file__).parent / "ga4-oauth.keys.json"
GA4_TOKENS = Path(__file__).parent / "ga4-tokens.json"
GA4_SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]


# ── Data loaders ───────────────────────────────────────────────────────────────

# A full B2:end(down) scan of 0分 reaches ~365 rows (the sheet is pre-templated
# with calendar rows into next January). Reading the whole G:Y block range
# (359 rows x 19 cols) in one xlwings/AppleEvent call reliably crashes with
# `appscript.reference.CommandError: OSERROR -609 (Connection is invalid)`
# (confirmed live 2026-07-21). Older rows never change once the build-order
# daemon locks them at fire time, so only a bounded window around "today"
# ever needs a live re-read — this both avoids the crash and is what made
# Points/Block silently go empty (see _get_points_cache below).
_BLOCK_REFRESH_WINDOW_DAYS = 45

_POINTS_CACHE_PATH = Path(__file__).parent / ".points-cache.json"


def _points_col_letter(idx):
    return chr(64 + idx) if idx <= 26 else "A" + chr(64 + idx - 26)


_XLWINGS_BLOCK_RETRIES = 3


def _neon_book_reads():
    """tools/tg/neon_book_reads: the Neon book (seed + ledger) janus reads."""
    tg = str(Path.home() / "i446-monorepo" / "tools" / "tg")
    if tg not in sys.path:
        sys.path.append(tg)
    import neon_book_reads
    return neon_book_reads


def _book_block_window(window_days=_BLOCK_REFRESH_WINDOW_DAYS):
    """The last `window_days` days of 0分's G:Y columns from the Neon book,
    in _xlwings_block_window's shape. None when the book cannot answer, so
    the caller falls back to live Excel. 2026-11-24 per JM: the dash reads
    the ledger janus reads, not Excel."""
    try:
        today = date.today()
        days = [today - timedelta(days=i) for i in range(window_days)]
        min_idx, max_idx = 7, max(POINTS_COLS)   # G .. the last domain column
        letters = {i: _points_col_letter(i) for i in range(min_idx, max_idx + 1)}
        rows = _neon_book_reads().date_rows("0分", days, list(letters.values()))
        if rows is None:
            return None
        result = {}
        for day_str, vals in rows.items():
            day_data = {}
            for col_idx, meta in POINTS_COLS.items():
                val = vals.get(letters[col_idx])
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    day_data[meta["label"]] = int(round(float(val)))
            block_data = {}
            for j, (branch, _, _) in enumerate(BRANCH_BLOCKS):
                val = vals.get(letters[min_idx + j])
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    block_data[branch] = int(round(float(val)))
            if block_data:
                day_data["__block__"] = block_data
            if day_data:
                result[day_str] = day_data
        return result
    except Exception as e:
        print(f"_book_block_window failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return None


def _xlwings_block_window(window_days=_BLOCK_REFRESH_WINDOW_DAYS):
    """Bounded live re-read of the last `window_days` rows of 0分's G:Y
    columns via xlwings. Returns {date_str: day_data} for just that window
    (empty dict if every retry fails) — never the full sheet, see the crash
    note above.

    Retries with a fresh xw.Book() connection each time: the same bounded
    read was observed (live, 2026-07-21) to fail with
    `CommandError: OSERROR -609/-1728` on one attempt and succeed
    immediately on the next with identical arguments — the AppleEvent
    bridge to Excel is just intermittently flaky (same family as the
    save-hang issue found the same day), not deterministically broken by
    range size or row position. Bounding the range lowers how often this
    hits; it doesn't eliminate it, hence the retry.
    """
    for attempt in range(_XLWINGS_BLOCK_RETRIES):
        try:
            _no_excel()
            import xlwings as xw
            wb = xw.Book(str(NEON_PATH))
            ws = wb.sheets["0分"]
            # 0分 is pre-templated with calendar rows reaching months into the
            # future (empty, no real data) — `end("down")` on B2 walks all the
            # way to that far frontier (row ~365, into next January), NOT to
            # today's row. Bounding the window relative to THAT end row (as an
            # earlier version of this function did) targeted blank future rows
            # instead of the recent past, which is the whole point of this
            # function — self-caught live, 2026-07-21: the window computed
            # this way silently read zero real data every time. Locate today's
            # actual row via the single-column B scan (bulk single-column
            # reads have proven reliable even across the full sheet in
            # testing) and bound the window around THAT instead.
            last_row = ws.range("B2").end("down").row
            b_scan = ws.range(f"B3:B{last_row}").value
            if not isinstance(b_scan, list):
                b_scan = [b_scan]
            today = date.today()
            anchor_row = None
            for i, b in enumerate(b_scan):
                d = b.date() if isinstance(b, datetime) else (b if isinstance(b, date) else None)
                if d is not None and d <= today:
                    anchor_row = i + 3  # most recent row seen so far that isn't in the future
                elif d is not None and d > today:
                    break
            if anchor_row is None:
                anchor_row = last_row
            window_start = max(3, anchor_row - window_days + 1)
            window_end = anchor_row
            min_idx = 7  # G — first per-block points column, precedes POINTS_COLS' P:Y range
            max_idx = max(POINTS_COLS)
            first_col = _points_col_letter(min_idx)
            last_col = _points_col_letter(max_idx)
            b_vals = b_scan[window_start - 3:window_end - 3 + 1]
            block = ws.range(f"{first_col}{window_start}:{last_col}{window_end}").value
            if not isinstance(block, list):
                block = [[block]]
            elif block and not isinstance(block[0], list):
                block = [block]

            result = {}
            for i, b in enumerate(b_vals):
                if b is None:
                    continue
                if isinstance(b, datetime):
                    d = b.date()
                elif isinstance(b, date):
                    d = b
                else:
                    continue
                day_str = d.isoformat()
                day_data = {}
                row_vals = block[i] if i < len(block) else []
                for col_idx, meta in POINTS_COLS.items():
                    offset = col_idx - min_idx
                    val = row_vals[offset] if offset < len(row_vals) else None
                    if val is not None and isinstance(val, (int, float)) and val > 0:
                        day_data[meta["label"]] = int(round(float(val)))
                block_data = {}
                for j, (branch, _, _) in enumerate(BRANCH_BLOCKS):
                    val = row_vals[j] if j < len(row_vals) else None
                    if val is not None and isinstance(val, (int, float)) and val > 0:
                        block_data[branch] = int(round(float(val)))
                if block_data:
                    day_data["__block__"] = block_data
                if day_data:
                    result[day_str] = day_data
            return result
        except Exception:
            if attempt == _XLWINGS_BLOCK_RETRIES - 1:
                return {}
            continue
    return {}


def _get_points_cache():
    """Full, unfiltered {date_str: day_data} points cache, self-healing on
    staleness.

    Bug (2026-07-21): the block-granularity chart called load_points_all(),
    which just trusted whatever was on disk forever — no staleness check at
    all. The ONLY writer of this cache is /0t's refresh_points_cache(), which
    runs on whichever machine invokes /0t (usually the laptop, not ix where
    the dashboard server actually lives); i446-monorepo isn't synced between
    hosts, so that write never reached ix's copy and Points/Block silently
    went stale indefinitely. This function is now the single source both
    load_points_data() and load_points_all() call: it compares the cache's
    mtime against the live Neon file's mtime and, if stale, does a bounded
    live xlwings re-read (see _xlwings_block_window) and MERGES it into the
    on-disk cache — merged, not overwritten, so this never destroys the
    older history the weekly/monthly views depend on (the old xlwings path
    here used to rebuild+overwrite the whole file with only its own 30-day
    window, silently truncating everything older every time it ran)."""
    cached = {}
    if _POINTS_CACHE_PATH.exists():
        try:
            cached = json.loads(_POINTS_CACHE_PATH.read_text())
        except Exception:
            cached = {}

    # The Neon book first (2026-11-24): the same seed + ledger janus reads,
    # current to the last journaled write, no Excel round trip and no mtime
    # guess. Its window is merged over the on-disk history every call.
    from_book = _book_block_window()
    if from_book is not None:
        merged = dict(cached)
        merged.update(from_book)
        if merged != cached:
            try:
                _POINTS_CACHE_PATH.write_text(json.dumps(merged))
            except Exception:
                pass
        return merged

    try:
        cache_mtime = _POINTS_CACHE_PATH.stat().st_mtime if _POINTS_CACHE_PATH.exists() else 0
        excel_mtime = NEON_PATH.stat().st_mtime if NEON_PATH.exists() else 0
    except Exception:
        cache_mtime = excel_mtime = 0

    if cached and cache_mtime >= excel_mtime:
        return cached

    fresh = _xlwings_block_window()
    if not fresh:
        return cached  # live read failed; stale-but-present beats nothing

    merged = dict(cached)
    merged.update(fresh)
    try:
        _POINTS_CACHE_PATH.write_text(json.dumps(merged))
    except Exception:
        pass
    return merged


def load_points_data():
    """Read 0分 sheet, return {date_str: {label: value}} for last DAYS days.

    Each day's dict also carries a "__block__": {branch: points} entry read
    from the G:O per-block columns (卯..亥) in the same pass — independent
    numbers from the P:Y domain totals (each block column is locked to a
    literal value as the daemon fires; see build-order-daemon.py's
    LOCK_AT_FIRE_HOUR), not derived from POINTS_COLS.

    Backed by _get_points_cache()'s self-healing full cache, filtered here
    to the trailing DAYS-day window this function has always returned.
    """
    today = date.today()
    cutoff = today - timedelta(days=DAYS)
    full = _get_points_cache()
    return {d: v for d, v in full.items()
            if cutoff < date.fromisoformat(d) <= today}


# Each card pulls a single cell from 0n (or the sheet named by an optional
# "sheet" key), optionally summed with more cells listed in "extra" (each
# {col, row, sheet?} — sheet defaults to the card's own). Headers live on
# row 369 (and row 1 for xk88). We hardcode (col, row) per card since
# headers span two rows.
CACHE_CARDS = [
    # Overall hcb standing: the sheet's own combined cell hcbi!X388 — the
    # SAME cell the janus CLI chip reads (HCBI_HCB_TOTAL_CELL), so the two
    # can never disagree (2026-10-20 per JM; the card used to sum X375+X378+
    # X381 itself and showed -557 while the CLI showed -1416). JM edits the
    # X388 formula when the window moves; the period label is the year.
    {"label": "hcb:io", "col": "X", "row": 388, "sheet": "hcbi", "period": "2026", "color": "#f81d78"},
    {"label": "xk88",   "col": "AN", "row": 375, "period": "2026", "color": "#e65100"},
    {"label": "ص",      "col": "AP", "row": 375, "period": "2026", "color": "#9c27b0"},
    {"label": "o314",   "col": "AQ", "row": 375, "period": "2026", "color": "#7c4dff"},
    {"label": "冥想",   "col": "AR", "row": 375, "period": "2026", "color": "#aa00ff"},
    {"label": "其他人", "col": "AS", "row": 375, "period": "2026", "color": "#673ab7"},
]

# Balances with no cell in the sheet (2026-12-06, JM): logged − target × days,
# computed here from the same Neon book. A day counts once it has passed, or
# today once something is logged (the o314/其他人 rule in 0n row 373). Kid
# minutes are charged from the first logged day, not Jan 1, since the
# columns only started in April. i9 = 0分 i9 points against 480 a workday
# (Mon-Fri), counted from Jan 1.
TARGET_CACHE_CARDS = [
    {"label": "xk20", "sheet": "0n", "col": "AJ", "target": 40, "color": "#ff6d00"},
    {"label": "xk22", "sheet": "0n", "col": "AK", "target": 30, "color": "#ff9100"},
    {"label": "xk26", "sheet": "0n", "col": "AL", "target": 10, "color": "#ffab40"},
    {"label": "i9",   "points": "i9", "target": 480, "workdays": True, "since": "2026-01-01", "color": "#00a4ef"},
]


def _target_balance(values: dict, card: dict, today: date):
    """values {ISO day: number or None} → logged − target × counted days."""
    days = sorted(d for d in values if d <= today.isoformat())
    since = card.get("since") or next(
        (d for d in days if isinstance(values[d], (int, float)) and values[d]), None)
    if since is None:
        return None
    total, n = 0.0, 0
    for d in days:
        if d < since:
            continue
        v = values[d]
        logged = isinstance(v, (int, float)) and not isinstance(v, bool)
        if card.get("workdays") and date.fromisoformat(d).weekday() >= 5:
            total += v if logged else 0.0   # weekend work still counts, no charge
            continue
        if d < today.isoformat() or (logged and v):
            n += 1
        total += v if logged else 0.0
    return round(total - card["target"] * n, 1)


def load_target_cache():
    """{label: balance or None} for TARGET_CACHE_CARDS."""
    today = date.today()
    year = [date(today.year, 1, 1) + timedelta(days=i)
            for i in range((today - date(today.year, 1, 1)).days + 1)]
    out = {c["label"]: None for c in TARGET_CACHE_CARDS}
    sheet_cards = [c for c in TARGET_CACHE_CARDS if "sheet" in c]
    try:
        rows = _neon_book_reads().date_rows("0n", year, [c["col"] for c in sheet_cards]) or {}
        for c in sheet_cards:
            out[c["label"]] = _target_balance({d: r.get(c["col"]) for d, r in rows.items()}, c, today)
    except Exception as e:
        print(f"load_target_cache 0n failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    try:
        pts = load_points_all()
        for c in TARGET_CACHE_CARDS:
            if "points" in c:
                vals = {d.isoformat(): (pts.get(d.isoformat()) or {}).get(c["points"]) for d in year}
                out[c["label"]] = _target_balance(vals, c, today)
    except Exception as e:
        print(f"load_target_cache points failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return out


def _cache_from_book():
    """The Cache card's cells from the Neon book: the seeded workbook plus
    every write the ledger journaled since (tools/tg/neon_book_reads), the
    SAME source janus reads, so the card and the janus chips cannot disagree
    (2026-11-24 per JM: "I want the dash to read from the same ledger that I
    see in Janus"; the card was reading a stale Neon分v13.xlsx that happened
    to be open beside the live v12.2 and showed hcb -1553 against janus's
    -1413). Returns {label: value or None}, or None when the book cannot
    answer (no seed, seed behind the workbook, an unknown journaled write)."""
    try:
        nbr = _neon_book_reads()
        result = {}
        for card in CACHE_CARDS:
            total = None
            for cell in [card] + list(card.get("extra", [])):
                sheet = cell.get("sheet", card.get("sheet", "0n"))
                vals, _ts = nbr.row(sheet, cell["row"], [cell["col"]])
                if vals is None:
                    return None
                v = vals.get(cell["col"])
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    total = v if total is None else total + v
            result[card["label"]] = None if total is None else round(float(total), 1)
        return result
    except Exception as e:
        print(f"_cache_from_book failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return None


def _ledger_workbook_name():
    """The workbook the ledger is seeded from: the one to ask when the book
    cannot answer and more than one Neon version is open in Excel."""
    try:
        lib = str(Path.home() / "i446-monorepo" / "lib")
        if lib not in sys.path:
            sys.path.append(lib)
        from neon import book as nb
        return nb.SRC.name
    except Exception:
        return NEON_PATH.name


def load_cache_data():
    """Read each configured cell: from the Neon book (see _cache_from_book),
    else live from Excel.

    The Excel fallback uses xlwings so the values are current; openpyxl can't
    read OneDrive paths from launchd-spawned processes (no Full Disk Access).
    Returns {label: value or None}.
    """
    from_book = _cache_from_book()
    if from_book is not None:
        return from_book
    result = {card["label"]: None for card in CACHE_CARDS}
    try:
        _no_excel()
        import xlwings as xw
        # Prefer matching an already-open workbook by name: this asks Excel
        # (which has file access) rather than the filesystem (which this
        # process can't list under launchd), and survives version renames.
        # With two versions open, the ledger's own workbook wins: "first
        # match" picked a stale copy for weeks.
        books = [b for b in xw.books if re.match(_NEON_NAME_RE, b.name)]
        want = _ledger_workbook_name()
        wb = next((b for b in books if b.name == want), books[0] if books else None)
        if wb is None:
            wb = xw.Book(str(NEON_PATH))
        for card in CACHE_CARDS:
            ws = wb.sheets[card.get("sheet", "0n")]
            v = ws.range(f"{card['col']}{card['row']}").value
            for extra in card.get("extra", []):
                ews = wb.sheets[extra.get("sheet", card.get("sheet", "0n"))]
                ev = ews.range(f"{extra['col']}{extra['row']}").value
                if isinstance(ev, (int, float)):
                    v = ev if not isinstance(v, (int, float)) else v + ev
            if isinstance(v, (int, float)):
                result[card["label"]] = round(float(v), 1)
    except Exception as e:
        # Nulls on the cache card are always a plumbing failure worth a log
        # line -- a fully silent pass here hid a broken NEON_PATH for weeks.
        print(f"load_cache_data failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return result


def _toggl_api():
    """The shared Toggl client (mcp/toggl_server/toggl_api.py). Entry reads go
    through its get_entries so they share the cross-process throttle, the
    per-bucket 402 cooldown and the request log with every other caller
    (2026-10-20), instead of a raw urllib GET that ignored all of that."""
    root = str(Path.home() / "i446-monorepo")
    if root not in sys.path:
        sys.path.insert(0, root)
    from mcp.toggl_server import toggl_api  # noqa: E402
    return toggl_api


def load_toggl_data():
    """Fetch Toggl entries for last DAYS days, return {date_str: {project: minutes}}."""
    api_key = os.environ.get("TOGGL_API_KEY", "")
    if not api_key:
        return {}

    # Through the shared live read (same window as before), not its own GET:
    # this one bypassed it and cost 30 reads an hour by itself (2026-11-29).
    entries = _fetch_toggl_entries(DAYS)

    result = defaultdict(lambda: defaultdict(int))
    entry_counts = defaultdict(lambda: defaultdict(int))
    for e in entries:
        dur = e.get("duration", 0)
        if dur <= 0:
            continue
        start_str = e.get("start", "")
        if not start_str:
            continue
        try:
            start_dt = datetime.fromisoformat(start_str).astimezone(_tz())
        except (ValueError, TypeError):
            continue
        d = start_dt.date()
        if d <= (today - timedelta(days=DAYS)) or d > today:
            continue

        proj_id = e.get("project_id")
        code = PROJECT_ID_TO_CODE.get(proj_id, "no project") if proj_id else "no project"
        result[d.isoformat()][code] += dur // 60
        entry_counts[d.isoformat()][code] += 1

    return {k: dict(v) for k, v in result.items()}, {k: dict(v) for k, v in entry_counts.items()}


# ── Weekly (1s) aggregation ─────────────────────────────────────────────────────

def _week_start(d):
    """Sunday on/before date d (Su-Sa weeks). weekday(): Mon=0..Sun=6."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _month_start(d):
    """First of the month containing date d."""
    return d.replace(day=1)


def _add_month(d, n=1):
    """First-of-month date n months after d (d must be day=1)."""
    m0 = d.month - 1 + n
    y, m = d.year + m0 // 12, m0 % 12 + 1
    return date(y, m, 1)


def load_points_all():
    """Full points cache {date_str: {label: value}} with no day clipping.

    Backed by _get_points_cache(), same self-healing staleness check
    load_points_data() uses — previously this just read disk unconditionally
    forever, which is why Points/Block went stale (see _get_points_cache).
    """
    try:
        return _get_points_cache()
    except Exception:
        return {}


_TOGGL_DAILY_CACHE_PATH = Path(__file__).parent / ".toggl-daily-cache.json"
# Days re-read live on top of the daily cache for freshness. The cache is an
# export of the entries store (tools/toggl-db, complete through yesterday
# after the 05:10 Ix sync), so the live tail only has to cover today and a
# safety day or two (2026-10-21; was the only reason a multi-week v9 fetch
# ran on every dashboard load).
TOGGL_CACHE_TAIL_DAYS = 3


def load_toggl_daily_cache():
    """Persistent per-day Toggl minutes + entry-counts, populated by
    backfill_toggl_cache.py via the Reports v3 API (reaches back further than
    the live v9 endpoint's ~90-day floor — see that script's docstring for why
    the live endpoint can't just be asked for a longer range).

    Returns ({date_str: {code: minutes}}, {date_str: {code: entry_count}}), a
    point-in-time snapshot — callers needing today/yesterday to be current
    should overlay a live load_toggl_range() tail on top.
    """
    if not _TOGGL_DAILY_CACHE_PATH.exists():
        return {}, {}
    try:
        raw = json.loads(_TOGGL_DAILY_CACHE_PATH.read_text())
    except Exception:
        return {}, {}
    minutes = {d: v.get("minutes", {}) for d, v in raw.items()}
    entries = {d: v.get("entries", {}) for d, v in raw.items()}
    return minutes, entries


# One live Toggl read shared by every builder (2026-11-29). GET
# /me/time_entries is capped at 240 an hour across every client on every
# machine; the warmer's three builds each made their own read (4 per 120 s
# cycle, ~118 an hour, around the clock), which with janus on top ran the
# quota out and left /did unable to read entries. Windows ending today are
# now served from one read of at least _TOGGL_LIVE_MIN_DAYS days, kept for
# _TOGGL_LIVE_TTL (under the 300 s payload TTLs): ~13 reads an hour.
_TOGGL_LIVE_TTL = 280.0
_TOGGL_LIVE_MIN_DAYS = DAYS
_TOGGL_LIVE_STALE_MAX = 3600.0   # a failed read may serve a copy this old
_TOGGL_LIVE_MEMO = {"start": None, "end_excl": None, "ts": 0.0, "entries": []}
_TOGGL_LIVE_LOCK = threading.Lock()


def _toggl_live_clear() -> None:
    with _TOGGL_LIVE_LOCK:
        _TOGGL_LIVE_MEMO.update(start=None, end_excl=None, ts=0.0, entries=[])


def _entries_in_window(entries, start, end_excl):
    """The entries whose start falls on the local days [start, end_excl), the
    same windowing toggl_api.get_entries applies (local-midnight instants)."""
    tz = _tz()
    lo = datetime.combine(start, datetime.min.time(), tzinfo=tz)
    hi = datetime.combine(end_excl, datetime.min.time(), tzinfo=tz)
    out = []
    for e in entries:
        try:
            st = datetime.fromisoformat(str(e.get("start", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if st.tzinfo is None:
            st = st.replace(tzinfo=tz)
        if lo <= st < hi:
            out.append(e)
    return out


def _fetch_toggl_entries(days, end=None):
    """Raw Toggl time entries for the `days` days ending at `end` (default
    today; empty list on any failure). Shared by load_toggl_range
    (day-bucketed) and the per-block chart builder (2-hour-bucketed) so both
    consume the same API call shape without duplicating the request/auth
    boilerplate. Via the shared client since 2026-10-20 (see _toggl_api); the
    v9 endpoint only reaches back ~90 days, so the daily Toggl cache still
    covers the older day/week/month views.

    A window ending today comes out of the shared live read above (returned
    as a new list; callers must not mutate the entry dicts). A paged-back
    window is immutable history and is fetched exactly as asked."""
    api_key = os.environ.get("TOGGL_API_KEY", "")
    if not api_key:
        return []
    today = date.today()
    last = end or today
    start = last - timedelta(days=days)
    end_excl = last + timedelta(days=1)
    if last != today:
        try:
            return _toggl_api().get_entries(start.isoformat(), end_excl.isoformat(),
                                            include_running=False)
        except Exception as e:  # noqa: BLE001
            print(f"_fetch_toggl_entries: toggl read failed: {e}", file=sys.stderr, flush=True)
            return []

    def covers(m):
        return (m["start"] is not None and m["start"] <= start and m["end_excl"] >= end_excl)

    # The lock is held across the read on purpose (single flight): the
    # builders run in a thread pool and would otherwise all miss together.
    with _TOGGL_LIVE_LOCK:
        m = _TOGGL_LIVE_MEMO
        if covers(m) and time.time() - m["ts"] < _TOGGL_LIVE_TTL:
            return _entries_in_window(m["entries"], start, end_excl)
        wide_start = min(start, today - timedelta(days=_TOGGL_LIVE_MIN_DAYS))
        try:
            entries = _toggl_api().get_entries(wide_start.isoformat(), end_excl.isoformat(),
                                               include_running=False)
        except Exception as e:  # noqa: BLE001
            age = time.time() - m["ts"]
            if covers(m) and age < _TOGGL_LIVE_STALE_MAX:
                print(f"_fetch_toggl_entries: toggl read failed, serving a {age:.0f}s-old copy: {e}",
                      file=sys.stderr, flush=True)
                return _entries_in_window(m["entries"], start, end_excl)
            print(f"_fetch_toggl_entries: toggl read failed: {e}", file=sys.stderr, flush=True)
            return []
        m.update(start=wide_start, end_excl=end_excl, ts=time.time(), entries=entries)
        return _entries_in_window(entries, start, end_excl)


def load_toggl_range(days, return_counts=False, end=None):
    """Toggl entries for the `days` days ending at `end` (default today) →
    {date_str: {project: minutes}}.

    With return_counts=True, also returns {date_str: {project: entry_count}}
    as a second tuple element (mirrors load_toggl_data's shape for arbitrary
    day ranges, so granular chart views can compute the Entries chart too).
    """
    if not os.environ.get("TOGGL_API_KEY", ""):
        return ({}, {}) if return_counts else {}
    today = end or date.today()
    floor = today - timedelta(days=days)
    entries = _fetch_toggl_entries(days, end=today)
    result = defaultdict(lambda: defaultdict(int))
    entry_counts = defaultdict(lambda: defaultdict(int))
    for e in entries:
        dur = e.get("duration", 0)
        if dur <= 0:
            continue
        start_str = e.get("start", "")
        if not start_str:
            continue
        try:
            start_dt = datetime.fromisoformat(start_str).astimezone(_tz())
        except (ValueError, TypeError):
            continue
        d = start_dt.date()
        if d < floor or d > today:
            continue
        proj_id = e.get("project_id")
        code = PROJECT_ID_TO_CODE.get(proj_id, "no project") if proj_id else "no project"
        result[d.isoformat()][code] += dur // 60
        entry_counts[d.isoformat()][code] += 1
    minutes = {k: dict(v) for k, v in result.items()}
    if return_counts:
        return minutes, {k: dict(v) for k, v in entry_counts.items()}
    return minutes


def _build_weekly_data(n_weeks=8, offset=0):
    """Weekly time/points by category + cumulative this-week vs last-week shadow.

    `offset` pages the two weekly bar charts back by whole windows (offset=1
    → the n_weeks before the current window). The cumulative this-vs-last
    panel always describes the current week regardless of offset."""
    today = date.today()
    this_week_start = _week_start(today)
    offset = max(0, int(offset or 0))
    window_end_start = this_week_start - timedelta(weeks=n_weeks * offset)
    first_week_start = window_end_start - timedelta(weeks=n_weeks - 1)
    window_last_day = min(today, window_end_start + timedelta(days=6))

    points_all = load_points_all()
    days_span = (window_last_day - first_week_start).days + 2
    toggl_all, _ = load_toggl_daily_cache()
    if offset == 0:
        # Current window: the daily cache plus a short live tail for today
        # (2026-10-21; was one multi-week live v9 fetch per load).
        toggl_all = {**toggl_all, **load_toggl_range(TOGGL_CACHE_TAIL_DAYS)}

    week_starts = [first_week_start + timedelta(weeks=i) for i in range(n_weeks)]
    week_labels = [ws.strftime("%-m/%-d") for ws in week_starts]

    def week_index(d):
        delta = (d - first_week_start).days
        if delta < 0:
            return None
        wi = delta // 7
        return wi if wi < n_weeks else None

    pts_cats = [m["label"] for m in POINTS_COLS.values()]
    pts_colors = {m["label"]: m["color"] for m in POINTS_COLS.values()}
    pts_week = {cat: [0] * n_weeks for cat in pts_cats}
    for dstr, day in points_all.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        wi = week_index(d)
        if wi is None:
            continue
        for cat, val in day.items():
            if cat in pts_week and isinstance(val, (int, float)):
                pts_week[cat][wi] += val

    time_week = defaultdict(lambda: [0] * n_weeks)
    for dstr, day in toggl_all.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        wi = week_index(d)
        if wi is None:
            continue
        for code, mins in day.items():
            time_week[code][wi] += mins

    POINTS_PRIORITY = ["i9", "xk", "m5"]
    def pts_sort(label):
        if label in POINTS_PRIORITY:
            return (0, POINTS_PRIORITY.index(label))
        return (1, pts_cats.index(label))
    ordered_pts = sorted([c for c in pts_cats if any(pts_week[c])], key=pts_sort)
    points_datasets = [{
        "label": c, "data": pts_week[c],
        "backgroundColor": pts_colors.get(c, "#9e9e9e"),
    } for c in ordered_pts]

    TIME_PRIORITY = ["i9", "xk87", "m5x2"]
    def time_sort(code):
        if code in TIME_PRIORITY:
            return (0, TIME_PRIORITY.index(code))
        if code == "睡觉":
            return (2, 0)
        return (1, -sum(time_week[code]))
    time_codes = sorted([c for c in time_week if any(time_week[c])], key=time_sort)
    time_datasets = [{
        "label": c,
        "data": [round(m / 60, 1) for m in time_week[c]],
        "backgroundColor": PROJECT_COLORS.get(c, "#424242"),
    } for c in time_codes]

    # cumulative this week vs last week, by category, Su..Sa
    last_week_start = this_week_start - timedelta(weeks=1)
    dow_labels = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
    today_dow = (today - this_week_start).days  # 0..6

    def cumulative_by_cat(week_start, clip_to=None):
        per = {cat: [0] * 7 for cat in pts_cats}
        for off in range(7):
            d = (week_start + timedelta(days=off)).isoformat()
            day = points_all.get(d, {})
            for cat in pts_cats:
                prev = per[cat][off - 1] if off > 0 else 0
                add = day.get(cat, 0)
                add = add if isinstance(add, (int, float)) else 0
                per[cat][off] = prev + add
        if clip_to is not None:
            for cat in pts_cats:
                for off in range(7):
                    if off > clip_to:
                        per[cat][off] = None
        return per

    this_cum = cumulative_by_cat(this_week_start, clip_to=today_dow)
    last_cum = cumulative_by_cat(last_week_start, clip_to=None)

    cum_cats = [c for c in pts_cats
                if any(v for v in (this_cum[c] + last_cum[c]) if v)]
    cum_cats = sorted(cum_cats, key=pts_sort)

    cum_datasets = []
    for c in cum_cats:
        cum_datasets.append({
            "label": c, "stack": "this", "data": this_cum[c],
            "backgroundColor": pts_colors.get(c, "#9e9e9e"),
        })
    for c in cum_cats:
        cum_datasets.append({
            "label": c + " ·last", "stack": "last", "data": last_cum[c],
            "backgroundColor": pts_colors.get(c, "#9e9e9e") + "40",
        })

    this_total = sum((this_cum[c][today_dow] or 0) for c in cum_cats)
    last_to_date = sum((last_cum[c][today_dow] or 0) for c in cum_cats)
    last_full = sum((last_cum[c][6] or 0) for c in cum_cats)

    return {
        "weeks": week_labels,
        "points_week": {"datasets": points_datasets},
        "time_week": {"datasets": time_datasets},
        "cumulative": {
            "labels": dow_labels,
            "today_index": today_dow,
            "datasets": cum_datasets,
            "this_total": int(this_total),
            "last_to_date": int(last_to_date),
            "last_full": int(last_full),
        },
        "this_week_start": this_week_start.strftime("%-m/%-d"),
        "window": _window_meta(first_week_start, window_last_day, offset),
    }


def _window_meta(first_day, last_day, offset):
    """Shared shape the pagers read: the window's date span + its offset."""
    return {
        "offset": int(offset or 0),
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "label": f"{first_day.strftime('%-m/%-d')} – {last_day.strftime('%-m/%-d')}",
    }


# ── Granular chart data (Task/Entries/Time/Points dropdown: weekly/monthly) ────
# Daily granularity reuses the existing /api/data payload client-side (no
# server code path here) — this only builds the weekly/monthly bucketed views,
# kept deliberately separate from _build_api_data so the daily payload (and
# everything else it feeds — email/ga4/imessage/cache cards) is untouched.

GRANULAR_WEEKS = 26   # ~6 months of Su-Sa weeks
GRANULAR_MONTHS = 12  # 1 year of calendar months


def _build_block_chart_data(n_days=GRANULAR_BLOCK_DAYS, offset=0):
    """Points/Time/Tasks/Entries chart data bucketed into trailing 2-hour 地支
    blocks (last n_days days x 9 blocks/day, skipping the 22:00-04:00 sleep
    window). Each bar's label is a [branch, "M/D"] pair — Chart.js renders a
    2-element label array as two tick lines, so every bar shows both its
    block (卯..亥) and the date it belongs to, making day boundaries in the
    trailing window legible without a separate grouped-axis renderer.

    Unlike the weekly/monthly buckets in _build_granular_chart_data, Points
    here is a single "分" series (the sheet's G:O columns are per-block
    totals, not broken out by domain like P:Y), not a stacked-by-domain set.

    `offset` pages the window back by whole n_days spans. Time/Entries come
    from the live v9 endpoint, which only reaches back ~90 days, so very old
    block windows show Points/Tasks/Edits but empty Time/Entries.
    """
    offset = max(0, int(offset or 0))
    today = date.today() - timedelta(days=n_days * offset)
    day_list = [today - timedelta(days=n) for n in range(n_days - 1, -1, -1)]
    bucket_labels = [[branch, d.strftime("%-m/%-d")]
                     for d in day_list for branch, _, _ in BRANCH_BLOCKS]
    n_buckets = len(bucket_labels)
    day_pos = {d: i for i, d in enumerate(day_list)}
    branch_pos = {branch: i for i, (branch, _, _) in enumerate(BRANCH_BLOCKS)}

    def bucket_index(d, branch):
        di = day_pos.get(d)
        bi = branch_pos.get(branch)
        if di is None or bi is None:
            return None
        return di * N_BLOCKS_PER_DAY + bi

    # Points — single series, summed from the "__block__" per-day breakdown
    points_all = load_points_all()
    pts_bucketed = [0] * n_buckets
    for dstr, day in points_all.items():
        block_data = day.get("__block__") if isinstance(day, dict) else None
        if not block_data:
            continue
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        for branch, val in block_data.items():
            idx = bucket_index(d, branch)
            if idx is not None and isinstance(val, (int, float)):
                pts_bucketed[idx] += val
    points_datasets = [{"label": "分", "data": pts_bucketed, "backgroundColor": "#7c4dff"}]

    # Time (minutes) + entry counts — bucketed from raw Toggl entries via
    # their real start timestamps (unlike weekly/monthly, no daily-cache
    # overlay needed: n_days is small enough for a single live fetch).
    #
    # Minutes are CLIPPED to each block's own 120-min window: an entry that
    # runs past its start block's boundary (or spans several blocks) used to
    # dump its FULL duration into the block containing its start, so a single
    # block's Time bar could exceed the 120 real minutes physically available
    # in a 2h block. Each entry's overlap with every block is computed via
    # simple interval intersection and only the overlapping minutes land in
    # that block, so per-block Time now naturally caps at 120.
    entries = _fetch_toggl_entries(n_days, end=today)
    time_bucketed = defaultdict(lambda: [0] * n_buckets)
    entries_bucketed = defaultdict(lambda: [0] * n_buckets)
    for e in entries:
        dur = e.get("duration", 0)
        if dur <= 0:
            continue
        start_str = e.get("start", "")
        if not start_str:
            continue
        try:
            start_dt = datetime.fromisoformat(start_str).astimezone(_tz())
        except (ValueError, TypeError):
            continue
        end_dt = start_dt + timedelta(seconds=dur)
        proj_id = e.get("project_id")
        code = PROJECT_ID_TO_CODE.get(proj_id, "no project") if proj_id else "no project"

        # Entry count stays attributed to the block the entry STARTED in
        # (unchanged) — only the minutes get split/clipped across blocks.
        start_bi = _block_index_for_hour(start_dt.hour)
        if start_bi is not None:
            start_idx = bucket_index(start_dt.date(), BRANCH_BLOCKS[start_bi][0])
            if start_idx is not None:
                entries_bucketed[code][start_idx] += 1

        for d in day_list:
            for branch, block_start_hour, _ in BRANCH_BLOCKS:
                idx = bucket_index(d, branch)
                if idx is None:
                    continue
                block_start_dt = datetime(d.year, d.month, d.day, block_start_hour, 0, tzinfo=_tz())
                block_end_dt = block_start_dt + timedelta(hours=2)
                overlap_start = max(start_dt, block_start_dt)
                overlap_end = min(end_dt, block_end_dt)
                overlap_min = (overlap_end - overlap_start).total_seconds() / 60
                if overlap_min > 0:
                    time_bucketed[code][idx] += round(overlap_min)

    TIME_PRIORITY = ["i9", "xk87", "m5x2"]
    def time_sort(code):
        if code in TIME_PRIORITY:
            return (0, TIME_PRIORITY.index(code))
        if code == "睡觉":
            return (2, 0)
        return (1, -sum(time_bucketed[code]))
    time_codes = sorted([c for c in time_bucketed if any(time_bucketed[c])], key=time_sort)
    time_datasets = [{
        "label": c, "data": time_bucketed[c],
        "backgroundColor": PROJECT_COLORS.get(c, "#424242"),
    } for c in time_codes]

    entry_codes_sorted = [c for c in time_codes if c in entries_bucketed] + \
        [c for c in entries_bucketed if c not in time_codes]
    entries_datasets = [{
        "label": c, "data": entries_bucketed[c],
        "backgroundColor": PROJECT_COLORS.get(c, "#424242"),
    } for c in entry_codes_sorted if any(entries_bucketed[c])]
    time_entries_values = [sum(entries_bucketed[c][i] for c in entries_bucketed) for i in range(n_buckets)]

    # Tasks — bucketed from each completion's completed_at via load_tasks_by_block
    tasks_all_blocked = load_tasks_by_block(n_days, end=today)
    tasks_neon = [0] * n_buckets
    tasks_posthoc = [0] * n_buckets
    tasks_1n = [0] * n_buckets
    tasks_neg1n = [0] * n_buckets
    tasks_other = [0] * n_buckets
    for dstr, counts in tasks_all_blocked.items():
        by_block = (counts or {}).get("by_block") or {}
        if not by_block:
            continue
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        for branch, cat_counts in by_block.items():
            idx = bucket_index(d, branch)
            if idx is None:
                continue
            tasks_neon[idx] += cat_counts.get("neon", 0)
            tasks_posthoc[idx] += cat_counts.get("posthoc", 0)
            tasks_1n[idx] += cat_counts.get("one_n", 0)
            tasks_neg1n[idx] += cat_counts.get("neg1n", 0)
            tasks_other[idx] += cat_counts.get("other", 0)

    # Project Bocking — real per-block comms data (see
    # _build_email_by_account_blocked for what makes this possible). Re-key
    # each account's {(day,branch): entry} onto this chart's own bucket_index
    # so _build_email_datasets (shared with the daily/weekly/monthly views)
    # can build the same Chart.js dataset shape unchanged.
    email_raw = load_email_data()
    email_by_account_blocked = _build_email_by_account_blocked(email_raw, day_list)
    email_data = None
    if email_by_account_blocked:
        block_keys = [str(i) for i in range(n_buckets)]
        keyed = defaultdict(dict)
        for acct, day_branch_map in email_by_account_blocked.items():
            for (dstr, branch), entry in day_branch_map.items():
                try:
                    d = date.fromisoformat(dstr)
                except Exception:
                    continue
                idx = bucket_index(d, branch)
                if idx is not None:
                    keyed[acct][str(idx)] = entry
        if keyed:
            email_data = {"datasets": _build_email_datasets(keyed, block_keys)}

    # Neon manual edits — each ledger event has a full timestamp, so it lands
    # in the 2-hour block it happened in (not just the day).
    def edit_bucket(ts):
        try:
            d = date.fromisoformat(ts[:10])
        except ValueError:
            return None
        branch = _branch_for_ts(ts)
        return bucket_index(d, branch) if branch else None
    neon_edits = bucket_neon_edits(
        _neon_edit_events(day_list[0], day_list[-1]), edit_bucket, n_buckets)

    result = {
        "dates": bucket_labels,
        "points": {"datasets": points_datasets},
        "time": {"datasets": time_datasets},
        "tasks_neon": tasks_neon,
        "tasks_posthoc": tasks_posthoc,
        "tasks_1n": tasks_1n,
        "tasks_neg1n": tasks_neg1n,
        "tasks_other": tasks_other,
        "time_entries": time_entries_values,
        "entries": {"datasets": entries_datasets},
        "neon_edits": neon_edits,
        "window": _window_meta(day_list[0], day_list[-1], offset),
    }
    if email_data:
        result["email"] = email_data
    return result


def _build_granular_chart_data(granularity, offset=0):
    """Points/Time/Tasks/Entries chart data bucketed daily, weekly or monthly.

    Returns the same shape as the relevant subset of _build_api_data()'s
    payload (dates/points/time/tasks_*/entries/time_entries), so the
    frontend's chart-building code can treat daily/weekly/monthly uniformly.

    `offset` pages the window back by whole spans (offset=1 → the window
    immediately before the current one). "daily" at offset 0 is still served
    from /api/data client-side; it is built here only for offset > 0.
    """
    if granularity == "block":
        return _build_block_chart_data(offset=offset)

    offset = max(0, int(offset or 0))
    real_today = date.today()

    if granularity == "monthly":
        this_month = _add_month(_month_start(real_today), -GRANULAR_MONTHS * offset)
        first_month = _add_month(this_month, -(GRANULAR_MONTHS - 1))
        bucket_starts = []
        cur = first_month
        for _ in range(GRANULAR_MONTHS):
            bucket_starts.append(cur)
            cur = _add_month(cur)
        bucket_labels = [bs.strftime("%b '%y") for bs in bucket_starts]
        window_last = min(real_today, _add_month(this_month) - timedelta(days=1))
        today = window_last
        days_span = (today - first_month).days + 2

        def bucket_index(d):
            if d < first_month:
                return None
            for i in range(len(bucket_starts) - 1, -1, -1):
                if d >= bucket_starts[i]:
                    return i
            return None
    elif granularity == "daily":
        today = real_today - timedelta(days=DAYS * offset)
        first_day = today - timedelta(days=DAYS - 1)
        bucket_starts = [first_day + timedelta(days=i) for i in range(DAYS)]
        bucket_labels = [d.isoformat() for d in bucket_starts]  # matches /api/data
        days_span = DAYS + 1

        def bucket_index(d):
            delta = (d - first_day).days
            return delta if 0 <= delta < DAYS else None
    else:  # "weekly" (default fallback for anything unrecognized)
        this_week_start = _week_start(real_today) - timedelta(weeks=GRANULAR_WEEKS * offset)
        first_week_start = this_week_start - timedelta(weeks=GRANULAR_WEEKS - 1)
        bucket_starts = [first_week_start + timedelta(weeks=i) for i in range(GRANULAR_WEEKS)]
        bucket_labels = [ws.strftime("%-m/%-d") for ws in bucket_starts]
        today = min(real_today, this_week_start + timedelta(days=6))
        days_span = (today - first_week_start).days + 2

        def bucket_index(d):
            delta = (d - first_week_start).days
            if delta < 0:
                return None
            wi = delta // 7
            return wi if wi < GRANULAR_WEEKS else None

    n_buckets = len(bucket_starts)
    window_first = bucket_starts[0]

    points_all = load_points_all()
    # Time/Entries: base data comes from the persistent .toggl-daily-cache.json
    # (built by backfill_toggl_cache.py via the Reports v3 API, chunked into
    # ~60-day windows to stay fast — see that script's docstring for why a
    # single large Reports v3 request is too slow, and why the live v9
    # endpoint can't reach back this far at all). That cache is a
    # point-in-time snapshot, so the last few days are overlaid with a live v9
    # fetch (fast, and within v9's ~90-day floor) for freshness — same
    # refetch-tail pattern as load_tasks_data's _TASKS_REFETCH_TAIL.
    toggl_all, toggl_counts = load_toggl_daily_cache()
    if offset == 0:
        live_minutes, live_counts = load_toggl_range(TOGGL_CACHE_TAIL_DAYS, return_counts=True)
        toggl_all = {**toggl_all, **live_minutes}
        toggl_counts = {**toggl_counts, **live_counts}
    tasks_all = load_tasks_data(n_days=days_span, end=today)

    # Points, bucketed and summed
    pts_cats = [m["label"] for m in POINTS_COLS.values()]
    pts_colors = {m["label"]: m["color"] for m in POINTS_COLS.values()}
    pts_bucketed = {cat: [0] * n_buckets for cat in pts_cats}
    for dstr, day in points_all.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        bi = bucket_index(d)
        if bi is None:
            continue
        for cat, val in day.items():
            if cat in pts_bucketed and isinstance(val, (int, float)):
                pts_bucketed[cat][bi] += val

    POINTS_PRIORITY = ["i9", "xk", "m5"]
    def pts_sort(label):
        if label in POINTS_PRIORITY:
            return (0, POINTS_PRIORITY.index(label))
        return (1, pts_cats.index(label))
    ordered_pts = sorted([c for c in pts_cats if any(pts_bucketed[c])], key=pts_sort)
    points_datasets = [{
        "label": c, "data": pts_bucketed[c],
        "backgroundColor": pts_colors.get(c, "#9e9e9e"),
    } for c in ordered_pts]

    # Time (minutes) + entry counts, bucketed and summed, same project order/colors as daily
    TIME_PRIORITY = ["i9", "xk87", "m5x2"]
    time_bucketed = defaultdict(lambda: [0] * n_buckets)
    for dstr, day in toggl_all.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        bi = bucket_index(d)
        if bi is None:
            continue
        for code, mins in day.items():
            time_bucketed[code][bi] += mins

    def time_sort(code):
        if code in TIME_PRIORITY:
            return (0, TIME_PRIORITY.index(code))
        if code == "睡觉":
            return (2, 0)
        return (1, -sum(time_bucketed[code]))
    time_codes = sorted([c for c in time_bucketed if any(time_bucketed[c])], key=time_sort)
    time_datasets = [{
        "label": c, "data": time_bucketed[c],
        "backgroundColor": PROJECT_COLORS.get(c, "#424242"),
    } for c in time_codes]

    entries_bucketed = defaultdict(lambda: [0] * n_buckets)
    for dstr, day in toggl_counts.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        bi = bucket_index(d)
        if bi is None:
            continue
        for code, cnt in day.items():
            entries_bucketed[code][bi] += cnt
    entry_codes_sorted = [c for c in time_codes if c in entries_bucketed] + \
        [c for c in entries_bucketed if c not in time_codes]
    entries_datasets = [{
        "label": c, "data": entries_bucketed[c],
        "backgroundColor": PROJECT_COLORS.get(c, "#424242"),
    } for c in entry_codes_sorted if any(entries_bucketed[c])]
    time_entries_values = [sum(entries_bucketed[c][i] for c in entries_bucketed) for i in range(n_buckets)]

    # Tasks, bucketed and summed
    tasks_neon = [0] * n_buckets
    tasks_posthoc = [0] * n_buckets
    tasks_1n = [0] * n_buckets
    tasks_neg1n = [0] * n_buckets
    tasks_other = [0] * n_buckets
    for dstr, counts in tasks_all.items():
        try:
            d = date.fromisoformat(dstr)
        except Exception:
            continue
        bi = bucket_index(d)
        if bi is None or counts is None:
            continue
        tasks_neon[bi] += counts.get("neon", 0)
        tasks_posthoc[bi] += counts.get("posthoc", 0)
        tasks_1n[bi] += counts.get("one_n", 0)
        tasks_neg1n[bi] += counts.get("neg1n", 0)
        tasks_other[bi] += counts.get("other", 0)

    # Email (Project Bocking) — bucket the same per-day merge used by the
    # daily builder (_build_email_by_account) into weekly/monthly buckets via
    # _bucket_email_by_account, then build Chart.js datasets with the SAME
    # function the daily builder uses (it only cares that labels/keys line up).
    daily_dates = [(bucket_starts[0] + timedelta(days=i)).isoformat() for i in range(days_span)]
    email_raw = load_email_data()
    email_by_account_daily = _build_email_by_account(email_raw, daily_dates)
    email_by_account_bucketed = _bucket_email_by_account(
        email_by_account_daily, lambda dstr: bucket_index(date.fromisoformat(dstr)), bucket_labels)
    email_datasets = _build_email_datasets(email_by_account_bucketed, bucket_labels)

    # Neon manual edits, bucketed exactly like the other series.
    def edit_bucket(ts):
        try:
            return bucket_index(date.fromisoformat(ts[:10]))
        except ValueError:
            return None
    neon_edits = bucket_neon_edits(
        _neon_edit_events(window_first, today), edit_bucket, n_buckets)

    return {
        "dates": bucket_labels,
        "points": {"datasets": points_datasets},
        "time": {"datasets": time_datasets},
        "tasks_neon": tasks_neon,
        "tasks_posthoc": tasks_posthoc,
        "tasks_1n": tasks_1n,
        "tasks_neg1n": tasks_neg1n,
        "tasks_other": tasks_other,
        "time_entries": time_entries_values,
        "entries": {"datasets": entries_datasets},
        "email": {"datasets": email_datasets},
        "neon_edits": neon_edits,
        "window": _window_meta(window_first, today, offset),
    }


# 5-min TTL cache for /api/weekly
_WEEKLY_CACHE: dict = {"payload": None, "ts": 0.0}
_WEEKLY_LOCK = threading.Lock()


def _weekly_cached():
    now = time.time()
    with _WEEKLY_LOCK:
        if _WEEKLY_CACHE["payload"] is not None and (now - _WEEKLY_CACHE["ts"]) < 300.0:
            return _WEEKLY_CACHE["payload"]
    payload = _build_weekly_data()
    with _WEEKLY_LOCK:
        _WEEKLY_CACHE["payload"] = payload
        _WEEKLY_CACHE["ts"] = time.time()
    return payload


_TASKS_CACHE_PATH = Path(__file__).parent / ".tasks-cache.json"
# Always refetch today + yesterday (late-evening completions can shift buckets).
# Days older than this are immutable — read from disk cache only.
_TASKS_REFETCH_TAIL = 2


def _fetch_tasks_for_day(day, token):
    """Fetch one day's completed-task counts from Todoist. Returns (date_str, counts) or (date_str, None).

    counts also carries counts["by_block"]: {branch: {"neon":n, "posthoc":n,
    "one_n":n, "neg1n":n, "other":n}}, bucketed from each completion's
    completed_at timestamp into the BRANCH_BLOCKS 2-hour window (skipped if
    it falls in the 22:00-04:00 sleep gap) — read alongside the day-level
    counts above since both come from the same API response.
    """
    since_dt = datetime.combine(day, datetime.min.time(), tzinfo=_tz()).astimezone(timezone.utc)
    until_dt = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=_tz()).astimezone(timezone.utc)
    since = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    until = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"https://api.todoist.com/api/v1/tasks/completed?since={since}&until={until}&limit=200"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    counts = {"neon": 0, "posthoc": 0, "one_n": 0, "neg1n": 0, "other": 0}
    by_block = {branch: {"neon": 0, "posthoc": 0, "one_n": 0, "neg1n": 0, "other": 0}
                for branch, _, _ in BRANCH_BLOCKS}
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception:
        return day.isoformat(), None
    counts["deferred_task"] = counts["deferred_habit"] = 0
    for item in data.get("items", []):
        content = item.get("content", "")
        kind = _deferral_kind(content, day)
        if kind:
            counts[kind] += 1
        if "@0neon" in content:
            cat = "neon"
        elif "@posthoc" in content:
            cat = "posthoc"
        elif "@-1neon" in content:
            cat = "neg1n"
        elif "@1neon" in content:
            cat = "one_n"
        else:
            cat = "other"
        counts[cat] += 1
        completed_str = item.get("completed_at", "")
        if completed_str:
            try:
                completed_dt = datetime.fromisoformat(
                    completed_str.replace("Z", "+00:00")).astimezone(_tz())
                bi = _block_index_for_hour(completed_dt.hour)
                if bi is not None:
                    by_block[BRANCH_BLOCKS[bi][0]][cat] += 1
            except (ValueError, TypeError):
                pass
    counts["total"] = (counts["neon"] + counts["posthoc"] + counts["one_n"]
                        + counts["neg1n"] + counts["other"])
    counts["by_block"] = by_block
    return day.isoformat(), counts


_DEFER_TARGET_RX = re.compile(r"\u2192 (next occurrence )?(\d{4}-\d{2}-\d{2})")
_HABIT_TAGS = ("@0neon", "@1neon", "@-1neon", "@\u591cneon", "@5^2\u20a6")


def _deferral_kind(content, day):
    """Classify a completed item as a deferral stub written by defer-fast
    ("deferred: <task> \u2192 <date> ..."): "deferred_task" for a one-off moved
    to a later day, "deferred_habit" for a habit card or a skip to the next
    occurrence, None otherwise. A move to the same day or earlier is JM's
    "delay by 0" (clearing duplicates), not a deferral."""
    if not content.startswith("deferred:"):
        return None
    m = _DEFER_TARGET_RX.search(content)
    skip = bool(m and m.group(1))
    if m and not skip:
        try:
            if date.fromisoformat(m.group(2)) <= day:
                return None
        except ValueError:
            pass
    if skip or any(tag in content for tag in _HABIT_TAGS):
        return "deferred_habit"
    return "deferred_task"


def load_focus_data(n_days=DAYS):
    """{date_str: {"longest", "deep", "work"}}: how long work on i9 and m5x2
    runs before it is interrupted (focus.py), from the raw Toggl entries."""
    import focus
    return focus.daily_focus(_fetch_toggl_entries(n_days), _tz(), PROJECT_ID_TO_CODE)


def load_tasks_data(n_days=DAYS, end=None):
    """Fetch completed tasks from Todoist, split by category tag in content.
    Returns {date_str: {"neon", "posthoc", "one_n", "neg1n", "other", "total"}}
    for the n_days+1 days ending at `end` (default today).

    Performance:
    - Historical days (older than today/yesterday) are read from a disk cache
      and never refetched (they're immutable).
    - Today + yesterday are always refetched in parallel.
    - Cold cache: parallel fetch of all n_days+1 days. The disk cache is
      shared across all callers regardless of n_days, so widening the window
      (e.g. for a monthly chart view) only pays the network cost once.
    """
    token = (Path.home() / ".config/todoist/token").read_text().strip()
    today = date.today()
    last = end or today
    all_days = [last - timedelta(days=n) for n in range(n_days, -1, -1)]
    refresh_cutoff = today - timedelta(days=_TASKS_REFETCH_TAIL - 1)

    # Load disk cache
    cache = {}
    if _TASKS_CACHE_PATH.exists():
        try:
            cache = json.loads(_TASKS_CACHE_PATH.read_text())
        except Exception:
            cache = {}

    # Decide which days need a network fetch
    # A day cached before deferral counts existed is refetched once.
    to_fetch = [d for d in all_days
                if d >= refresh_cutoff or d.isoformat() not in cache
                or "deferred_task" not in cache[d.isoformat()]]

    # Parallel fetch — Todoist has no published rate limit issue at this scale,
    # 10 workers gives ~4s for 31 cold days vs 41s serial.
    if to_fetch:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futures = [ex.submit(_fetch_tasks_for_day, d, token) for d in to_fetch]
            for fut in futures:
                day_str, counts = fut.result()
                if counts is not None:
                    cache[day_str] = counts

        # Persist (best-effort; cache is just a perf win, not a correctness req)
        try:
            _TASKS_CACHE_PATH.write_text(json.dumps(cache))
        except Exception:
            pass

    # Build return dict from cache (only days in our window)
    wanted = {d.isoformat() for d in all_days}
    return {d: counts for d, counts in cache.items() if d in wanted}


def load_tasks_by_block(n_days=GRANULAR_BLOCK_DAYS, end=None):
    """Completed-task counts for the n_days ending at `end` (default today),
    bucketed into BRANCH_BLOCKS via _fetch_tasks_for_day's "by_block"
    breakdown.

    Shares load_tasks_data's disk cache (.tasks-cache.json), but a cached day
    written before "by_block" existed won't have it — so unlike
    load_tasks_data's 2-day refetch tail, this refetches ANY day in the
    window missing the key, not just today/yesterday. Bounded cost since the
    per-block view only spans GRANULAR_BLOCK_DAYS days.
    """
    token = (Path.home() / ".config/todoist/token").read_text().strip()
    today = end or date.today()
    day_list = [today - timedelta(days=n) for n in range(n_days - 1, -1, -1)]

    cache = {}
    if _TASKS_CACHE_PATH.exists():
        try:
            cache = json.loads(_TASKS_CACHE_PATH.read_text())
        except Exception:
            cache = {}

    to_fetch = [d for d in day_list
                if d.isoformat() not in cache or "by_block" not in cache[d.isoformat()]]
    if to_fetch:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futures = [ex.submit(_fetch_tasks_for_day, d, token) for d in to_fetch]
            for fut in futures:
                day_str, counts = fut.result()
                if counts is not None:
                    cache[day_str] = counts
        try:
            _TASKS_CACHE_PATH.write_text(json.dumps(cache))
        except Exception:
            pass

    return {d.isoformat(): cache[d.isoformat()] for d in day_list if d.isoformat() in cache}


def load_turns_data():
    """Fetch pre-computed daily turns from ai-dashboard API (localhost:5555/api/turns).
    Falls back to empty if ai-dashboard is not running."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:5555/api/turns", timeout=5) as resp:
            entries = json.loads(resp.read())
        return {e["date"]: e["total"] for e in entries if e.get("date")}
    except Exception:
        return {}


NEON_LEDGER_DIR = os.path.expanduser("~/vault/g245/neon-ledger")


def load_neon_manual_edits(n_days=DAYS):
    """Detected out-of-band ("manual") Neon edits per day, from the write ledger.

    The excel-http daemon on ix journals every pipeline write with the cell's
    before-formula. `chain: "broken"` marks a write that found the cell changed
    outside the pipeline since its last journaled write; `kind: "ack"` marks a
    deliberately blessed manual edit (the hourly neon-ledger-audit live check
    prompts these). Counted as distinct cells per day, so a break followed by
    its own ack the same day is one edit, not two.

    Caveats (by construction, not bugs): detection is lazy — a hand edit only
    surfaces the NEXT time the pipeline writes that cell or the audit's 48h
    live check sees it — so today's number can rise tomorrow; and sync
    clobbers / out-of-band scripts register identically to hand edits. Treat
    it as a lower bound on out-of-pipeline edits, not an exact keystroke count.
    """
    dates = last_n_days(n_days)
    events = _neon_edit_events(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]))
    pos = {d: i for i, d in enumerate(dates)}
    return bucket_neon_edits(events, lambda ts: pos.get(ts[:10]), len(dates))


def _neon_edit_events(first_day, last_day):
    """Out-of-pipeline edit events from the write ledger between first_day
    and last_day inclusive: [(ts_iso, cell_key, via)] in file order. Each
    event carries its full timestamp so callers can bucket it by day, week,
    month, or 2-hour 地支 block (bucket_neon_edits)."""
    events = []
    months = []
    cur = date(first_day.year, first_day.month, 1)
    while cur <= last_day:
        months.append(cur.strftime("%Y-%m"))
        cur = _add_month(cur)
    lo, hi = first_day.isoformat(), last_day.isoformat()
    for month in months:
        path = os.path.join(NEON_LEDGER_DIR, month + ".jsonl")
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # torn trailing line from a live append
                    ts = e.get("ts") or ""
                    if not (lo <= ts[:10] <= hi):
                        continue
                    is_break = e.get("chain") == "broken"
                    is_ack = e.get("kind") == "ack"
                    if not (is_break or is_ack):
                        continue
                    key = (e.get("sheet", ""), e.get("col", ""),
                           str(e.get("date") or f"r{e.get('row')}"))
                    via = "ack: " + (e.get("note") or "") if is_ack else (e.get("src") or "?")
                    events.append((ts, key, via))
        except FileNotFoundError:
            continue
    return events


def bucket_neon_edits(events, bucket_index_fn, n_buckets):
    """Count distinct edited cells per bucket. bucket_index_fn maps an event's
    ISO timestamp to a bucket index (or None to drop it) — the same per-day /
    per-week / per-month / per-block bucketing the other chart series use,
    so Neon Manual Edits follows the granularity selector like everything
    else. "Distinct" is per bucket: a break and its own ack on one cell in
    the same bucket count once. Today's cells are listed for the summary
    line whenever today falls inside the window."""
    today = date.today().isoformat()
    seen_by_bucket: dict[int, set] = {}
    today_cells: dict[tuple, dict] = {}
    for ts, key, via in events:
        bi = bucket_index_fn(ts)
        if bi is None or bi < 0 or bi >= n_buckets:
            continue
        seen_by_bucket.setdefault(bi, set()).add(key)
        if ts[:10] == today and key not in today_cells:
            today_cells[key] = {"cell": f"{key[0]}!{key[1]} @{key[2]}",
                                "via": via, "ts": ts[11:16]}
    today_count = len({k for ts, k, _ in events if ts[:10] == today})
    return {
        "counts": [len(seen_by_bucket.get(i, ())) for i in range(n_buckets)],
        "today": today_count,
        "today_cells": list(today_cells.values()),
    }


def _branch_for_ts(ts):
    """地支 branch name for an ISO timestamp's local hour, or None if asleep."""
    try:
        hour = int(ts[11:13])
    except (ValueError, TypeError):
        return None
    bi = _block_index_for_hour(hour)
    return BRANCH_BLOCKS[bi][0] if bi is not None else None


def load_imessage_stats():
    """Load iMessage stats from response DB + live chat.db for today/yesterday."""
    import sqlite3

    stats = {}
    response_db = Path.home() / "vault" / "i447" / "i446" / "imsg-responses.db"
    today_str = date.today().isoformat()
    yesterday_str = (date.today() - timedelta(days=1)).isoformat()

    # Live counts from chat.db
    chatdb = Path.home() / "Library" / "Messages" / "chat.db"
    if chatdb.exists():
        try:
            conn = sqlite3.connect(f"file:{chatdb}?mode=ro", uri=True)
            apple_epoch = 978307200
            rows = conn.execute("""
                SELECT
                    date(m.date / 1000000000 + ?, 'unixepoch', 'localtime') as day,
                    m.is_from_me,
                    COUNT(*) as cnt
                FROM message m
                WHERE m.date / 1000000000 + ? >= strftime('%s', ?, 'utc') - 86400*2
                  AND (m.text IS NOT NULL OR m.attributedBody IS NOT NULL)
                  AND m.associated_message_type = 0
                GROUP BY day, m.is_from_me
            """, (apple_epoch, apple_epoch, yesterday_str)).fetchall()
            conn.close()

            for day, is_from_me, cnt in rows:
                if day == today_str:
                    key = "today"
                elif day == yesterday_str:
                    key = "yesterday"
                else:
                    continue
                if key not in stats:
                    stats[key] = {"sent": 0, "received": 0, "responses": 0, "avg_hours": None}
                if is_from_me:
                    stats[key]["sent"] = cnt
                else:
                    stats[key]["received"] = cnt
        except Exception:
            pass

    # Response pair stats from imsg-responses.db
    if response_db.exists():
        try:
            conn = sqlite3.connect(f"file:{response_db}?mode=ro", uri=True)
            for day_str, key in [(today_str, "today"), (yesterday_str, "yesterday")]:
                row = conn.execute(
                    "SELECT response_count, avg_response_hours FROM daily_stats WHERE day = ?",
                    (day_str,)
                ).fetchone()
                if row and key in stats:
                    stats[key]["responses"] = row[0] or 0
                    stats[key]["avg_hours"] = round(row[1], 1) if row[1] else None
            conn.close()
        except Exception:
            pass

    return stats


def load_email_data():
    """Fetch email response time stats from GitHub Gist.
    Returns {"daily": [{date, account, avg_hours, count}], "summary": {...}}.
    """
    try:
        token = subprocess.check_output(
            ["gh", "auth", "token"], text=True, timeout=5
        ).strip()
    except Exception:
        token = ""

    url = f"https://api.github.com/gists/{EMAIL_GIST_ID}"
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/vnd.github+json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            gist = json.loads(resp.read())
        # Gist has one file; grab its content
        file_content = next(iter(gist["files"].values()))["content"]
        return json.loads(file_content)
    except Exception:
        return {"daily": [], "summary": {}}


def _build_email_by_account(email_raw, dates):
    """Build {account: {date: {avg_hours, avg_hours_daytime, count,
    count_daytime, sent_count}}} for the given list of YYYY-MM-DD date
    strings, merging the response-time gist, imsg-responses.db, and
    archive_log.db (unified source of truth, overrides when it has more
    replies). Shared by the daily builder and the weekly/monthly granular
    builder (via _bucket_email_by_account) so the three-source merge logic
    lives in exactly one place."""
    email_daily = email_raw.get("daily", [])
    date_set = set(dates)
    email_by_account = defaultdict(dict)
    for entry in email_daily:
        acct = entry.get("account", "unknown")
        d = entry.get("date", "")
        if d and d in date_set:
            count = entry.get("count", 0)
            email_by_account[acct][d] = {
                "avg_hours": entry.get("avg_hours"),
                "avg_hours_daytime": entry.get("avg_hours_daytime"),
                "count": count,
                "count_daytime": entry.get("count_daytime", count),
                "sent_count": entry.get("sent_count", count),
            }
    # Add iMessage daily stats from response DB
    import sqlite3 as _sq3
    _imsg_db = Path.home() / "vault" / "i447" / "i446" / "imsg-responses.db"
    if _imsg_db.exists():
        try:
            _conn = _sq3.connect(f"file:{_imsg_db}?mode=ro", uri=True)
            _rows = _conn.execute(
                "SELECT day, median_response_hours, response_count, sent_count, "
                "median_response_hours_daytime, response_count_daytime "
                "FROM daily_stats"
            ).fetchall()
            _conn.close()
            for day, median_h, resp_count, sent, median_h_dt, resp_count_dt in _rows:
                if day in date_set:
                    email_by_account["imessage"][day] = {
                        "avg_hours": median_h,
                        "avg_hours_daytime": median_h_dt,
                        "count": resp_count or 0,
                        "count_daytime": resp_count_dt or 0,
                        "sent_count": sent,
                    }
        except Exception:
            pass

    # Overlay archive_log.db (unified source of truth, shared with /inbound idle screen).
    # For each day in `dates`, replace per-type counts with archive_log data
    # so the dashboard matches what /inbound shows.
    _archive_db = Path.home() / ".config" / "ibx" / "archive_log.db"
    if _archive_db.exists():
        try:
            _aconn = _sq3.connect(f"file:{_archive_db}?mode=ro", uri=True)
            _TYPE_TO_ACCT = {
                "email": "m5x2 gmail",
                "outlook": "outlook",
                "teams": "teams",
                "slack": "slack",
                "imsg": "imessage",
            }
            for d in dates:
                day_start = datetime.strptime(d, "%Y-%m-%d").timestamp()
                day_end = day_start + 86400
                rows = _aconn.execute(
                    "SELECT message_type, COUNT(DISTINCT item_uid), AVG(response_min) "
                    "FROM archive_log WHERE timestamp >= ? AND timestamp < ? "
                    "AND action = 'reply' AND response_min IS NOT NULL "
                    "GROUP BY message_type",
                    (day_start, day_end),
                ).fetchall()
                for msg_type, count, avg_min in rows:
                    acct = _TYPE_TO_ACCT.get(msg_type)
                    if not acct or count == 0:
                        continue
                    avg_h = avg_min / 60.0 if avg_min else None
                    existing = email_by_account[acct].get(d, {})
                    # Only override if archive_log has MORE replies (it's more complete)
                    if count >= existing.get("count", 0):
                        email_by_account[acct][d] = {
                            "avg_hours": avg_h,
                            "avg_hours_daytime": avg_h,
                            "count": count,
                            "count_daytime": count,
                            "sent_count": count,
                        }
            _aconn.close()
        except Exception:
            pass
    return email_by_account


def _build_email_by_account_blocked(email_raw, day_list):
    """Project Bocking at 2-hour 地支 block granularity.

    Feature (2026-07-21): previously the block-granularity chart had NO
    email/comms signal at all — every source _build_email_by_account reads
    (the gist's "daily" list, imsg-responses.db's daily_stats table) was
    pre-aggregated to daily granularity before being persisted, so there was
    no real per-block number to show. Two of those sources turned out to
    still have (or cheaply expose) real per-event timestamps:

    - gen_email_stats.py now also pushes a "by_block" key to the gist,
      bucketed from the same per-event recv_hour every producer already
      attaches to each reply (see build_block_stats() there) — covers
      gmail/outlook/teams/slack.
    - imsg-responses.db's response_pairs table already stores each pair's
      real recv_time (it's just daily_stats, read elsewhere, that discards
      the hour) — bucket that directly instead of adding a new table.
    - archive_log.db already has a raw per-message timestamp column; the
      day-level overlay in _build_email_by_account becomes a block-level
      overlay here using the same (day, branch) 2-hour window instead of a
      full day.

    Returns {account: {(date_iso, branch): {avg_hours, count,
    avg_hours_daytime, count_daytime, sent_count}}}. No per-block sent_count
    exists anywhere upstream (only day-level sent totals are tracked), so
    sent_count == count here — the "sent without reply" dark bars the daily
    view shows are intentionally absent at block granularity rather than
    faked.
    """
    day_set = {d.isoformat() for d in day_list}
    by_acct_bucket = defaultdict(dict)

    # gist by_block (gmail/outlook/teams/slack, iMessage overlaid below)
    for acct, day_map in (email_raw.get("by_block") or {}).items():
        for dstr, branch_map in day_map.items():
            if dstr not in day_set:
                continue
            for branch, entry in branch_map.items():
                count = entry.get("count", 0)
                by_acct_bucket[acct][(dstr, branch)] = {
                    "avg_hours": entry.get("avg_hours"),
                    "avg_hours_daytime": entry.get("avg_hours_daytime"),
                    "count": count,
                    "count_daytime": entry.get("count_daytime", 0),
                    "sent_count": count,
                }

    # iMessage — bucket response_pairs' real recv_time directly (mirrors the
    # daily view's choice to prefer the local db over the gist for imessage).
    import sqlite3 as _sq3
    _imsg_db = Path.home() / "vault" / "i447" / "i446" / "imsg-responses.db"
    if _imsg_db.exists() and day_list:
        try:
            _conn = _sq3.connect(f"file:{_imsg_db}?mode=ro", uri=True)
            lo, hi = min(day_list).isoformat(), max(day_list).isoformat()
            _rows = _conn.execute(
                "SELECT recv_time, response_hours FROM response_pairs "
                "WHERE day >= ? AND day <= ?", (lo, hi),
            ).fetchall()
            _conn.close()
            slots = defaultdict(list)
            for recv_time, hours in _rows:
                try:
                    recv_dt = datetime.fromisoformat(recv_time)
                except (ValueError, TypeError):
                    continue
                day_iso = recv_dt.date().isoformat()
                if day_iso not in day_set:
                    continue
                bi = _block_index_for_hour(recv_dt.hour)
                if bi is None:
                    continue
                branch = BRANCH_BLOCKS[bi][0]
                slots[(day_iso, branch)].append(hours)
            for key, hours_list in slots.items():
                count = len(hours_list)
                by_acct_bucket["imessage"][key] = {
                    "avg_hours": round(sum(hours_list) / count, 2) if count else None,
                    "avg_hours_daytime": None,
                    "count": count,
                    "count_daytime": 0,
                    "sent_count": count,
                }
        except Exception:
            pass

    # archive_log.db overlay — same source _build_email_by_account uses for
    # the daily view, same "override only if it has more replies" rule, just
    # windowed to each 2-hour block instead of the full day.
    _archive_db = Path.home() / ".config" / "ibx" / "archive_log.db"
    if _archive_db.exists() and day_list:
        try:
            _aconn = _sq3.connect(f"file:{_archive_db}?mode=ro", uri=True)
            _TYPE_TO_ACCT = {
                "email": "m5x2 gmail", "outlook": "outlook",
                "teams": "teams", "slack": "slack", "imsg": "imessage",
            }
            for d in day_list:
                for branch, start_hour, _ in BRANCH_BLOCKS:
                    block_start = datetime(d.year, d.month, d.day, start_hour, 0, tzinfo=_tz())
                    block_end = block_start + timedelta(hours=2)
                    rows = _aconn.execute(
                        "SELECT message_type, COUNT(DISTINCT item_uid), AVG(response_min) "
                        "FROM archive_log WHERE timestamp >= ? AND timestamp < ? "
                        "AND action = 'reply' AND response_min IS NOT NULL "
                        "GROUP BY message_type",
                        (block_start.timestamp(), block_end.timestamp()),
                    ).fetchall()
                    for msg_type, count, avg_min in rows:
                        acct = _TYPE_TO_ACCT.get(msg_type)
                        if not acct or count == 0:
                            continue
                        key = (d.isoformat(), branch)
                        existing = by_acct_bucket[acct].get(key, {})
                        if count >= existing.get("count", 0):
                            avg_h = avg_min / 60.0 if avg_min else None
                            by_acct_bucket[acct][key] = {
                                "avg_hours": avg_h, "avg_hours_daytime": avg_h,
                                "count": count, "count_daytime": count, "sent_count": count,
                            }
            _aconn.close()
        except Exception:
            pass

    return dict(by_acct_bucket)


def _bucket_email_by_account(email_by_account, bucket_index_fn, bucket_labels):
    """Fold a per-day email_by_account (see _build_email_by_account) into
    per-bucket totals, keyed by bucket LABEL — the result has the exact same
    {account: {key: {...}}} shape as the daily version, so
    _build_email_datasets builds Chart.js datasets from either unchanged.
    Response-time hours are count-weighted averages per bucket; counts and
    sent_counts are summed."""
    n = len(bucket_labels)
    acc = defaultdict(lambda: [{"h": 0.0, "c": 0, "h_dt": 0.0, "c_dt": 0, "sent": 0}
                               for _ in range(n)])
    for acct, day_map in email_by_account.items():
        for dstr, entry in day_map.items():
            bi = bucket_index_fn(dstr)
            if bi is None:
                continue
            slot = acc[acct][bi]
            h, c = entry.get("avg_hours"), entry.get("count", 0)
            if h is not None and c > 0:
                slot["h"] += h * c
                slot["c"] += c
            h_dt, c_dt = entry.get("avg_hours_daytime"), entry.get("count_daytime", 0)
            if h_dt is not None and c_dt > 0:
                slot["h_dt"] += h_dt * c_dt
                slot["c_dt"] += c_dt
            slot["sent"] += entry.get("sent_count", 0) or 0

    bucketed = defaultdict(dict)
    for acct, slots in acc.items():
        for bi, slot in enumerate(slots):
            if slot["c"] == 0 and slot["c_dt"] == 0 and slot["sent"] == 0:
                continue
            bucketed[acct][bucket_labels[bi]] = {
                "avg_hours": round(slot["h"] / slot["c"], 3) if slot["c"] > 0 else None,
                "avg_hours_daytime": round(slot["h_dt"] / slot["c_dt"], 3) if slot["c_dt"] > 0 else None,
                "count": slot["c"],
                "count_daytime": slot["c_dt"],
                "sent_count": slot["sent"],
            }
    return bucketed


def _build_email_datasets(email_by_account, labels):
    """Chart.js datasets (blended response-time lines + per-account stacked
    inbound/outbound count bars) from an email_by_account dict keyed by
    `labels` — raw daily YYYY-MM-DD dates OR weekly/monthly bucket labels,
    same shape either way (see _bucket_email_by_account)."""
    EMAIL_BAR_COLORS = {
        "m5x2 gmail": "#d5003266", "m5x2": "#d5003266",
        "s897 gmail": "#1b5e2066", "personal": "#1b5e2066", "gmail": "#1b5e2066",
        "imessage": "#34c75966",
        "slack": "#9b002366",
        "outlook": "#00b8d466",
        "teams": "#1249b466",
    }
    # Compute blended avg response time (minutes), weighted by reply pair count
    blended_response = []
    blended_daytime = []
    for label in labels:
        total_hours = 0
        total_count = 0
        total_hours_dt = 0
        total_count_dt = 0
        for acct, day_map in email_by_account.items():
            entry = day_map.get(label, {})
            h = entry.get("avg_hours")
            c = entry.get("count", 0)
            h_dt = entry.get("avg_hours_daytime")
            c_dt = entry.get("count_daytime", 0)
            if h is not None and c > 0:
                total_hours += h * c
                total_count += c
            if h_dt is not None and c_dt > 0:
                total_hours_dt += h_dt * c_dt
                total_count_dt += c_dt
        blended_response.append(round(total_hours / total_count * 60, 1) if total_count > 0 else None)
        blended_daytime.append(round(total_hours_dt / total_count_dt * 60, 1) if total_count_dt > 0 else None)

    email_datasets = []
    # Purple blended line — overall (no exclusions)
    email_datasets.append({
        "type": "line",
        "label": "avg response",
        "data": blended_response,
        "borderColor": "#aa00ff",
        "backgroundColor": "transparent",
        "borderWidth": 2,
        "pointRadius": 3,
        "tension": 0,
        "spanGaps": True,
        "yAxisID": "y",
    })
    # Pink line — daytime only (excludes inbound 9pm–6am)
    email_datasets.append({
        "type": "line",
        "label": "avg response - daytime",
        "data": blended_daytime,
        "borderColor": "#ff4081",
        "backgroundColor": "transparent",
        "borderWidth": 2,
        "pointRadius": 3,
        "tension": 0,
        "spanGaps": True,
        "yAxisID": "y",
    })
    # Per-account inbound/reply count bars (stacked) — ordered so m5x2+slack are adjacent
    EMAIL_BAR_ORDER = ["outlook", "teams", "m5x2 gmail", "slack", "imessage", "s897 gmail"]
    for acct in EMAIL_BAR_ORDER:
        day_map = email_by_account.get(acct, {})
        if not day_map:
            continue
        email_datasets.append({
            "type": "bar",
            "label": acct,
            "data": [day_map.get(label, {}).get("count", 0) for label in labels],
            "backgroundColor": EMAIL_BAR_COLORS.get(acct, "#aaaaaa44"),
            "borderWidth": 0,
            "yAxisID": "y2",
            "stack": "inbound",
        })
    # Any accounts not in the explicit order
    for acct, day_map in sorted(email_by_account.items()):
        if acct not in EMAIL_BAR_ORDER:
            email_datasets.append({
                "type": "bar",
                "label": acct,
                "data": [day_map.get(label, {}).get("count", 0) for label in labels],
                "backgroundColor": EMAIL_BAR_COLORS.get(acct, "#aaaaaa44"),
                "borderWidth": 0,
                "yAxisID": "y2",
                "stack": "inbound",
            })
    # Outbound/sent bars per channel (stacked, darker versions of inbound colors)
    EMAIL_BAR_COLORS_DARK = {
        "m5x2 gmail": "#d50032aa", "m5x2": "#d50032aa",
        "s897 gmail": "#1b5e20aa", "personal": "#1b5e20aa", "gmail": "#1b5e20aa",
        "imessage": "#34c759aa",
        "slack": "#9b0023aa",
        "outlook": "#00b8d4aa",
        "teams": "#1249b4aa",
    }
    for acct in EMAIL_BAR_ORDER:
        day_map = email_by_account.get(acct, {})
        if not day_map:
            continue
        email_datasets.append({
            "type": "bar",
            "label": acct + " sent",
            "data": [max(0, day_map.get(label, {}).get("sent_count", 0) - day_map.get(label, {}).get("count", 0)) for label in labels],
            "backgroundColor": EMAIL_BAR_COLORS_DARK.get(acct, "#aaaaaaaa"),
            "borderWidth": 0,
            "yAxisID": "y2",
            "stack": "outbound",
        })
    for acct, day_map in sorted(email_by_account.items()):
        if acct not in EMAIL_BAR_ORDER:
            email_datasets.append({
                "type": "bar",
                "label": acct + " sent",
                "data": [max(0, day_map.get(label, {}).get("sent_count", 0) - day_map.get(label, {}).get("count", 0)) for label in labels],
                "backgroundColor": EMAIL_BAR_COLORS_DARK.get(acct, "#aaaaaaaa"),
                "borderWidth": 0,
                "yAxisID": "y2",
                "stack": "outbound",
            })
    return email_datasets


def _ga4_credentials():
    """Load or refresh GA4 OAuth credentials."""
    if not GA4_AVAILABLE or not GA4_OAUTH_KEYS.exists():
        return None
    creds = None
    if GA4_TOKENS.exists():
        info = json.loads(GA4_TOKENS.read_text())
        creds = Credentials.from_authorized_user_info(info, GA4_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        from google.auth.transport.requests import Request
        creds.refresh(Request())
        GA4_TOKENS.write_text(creds.to_json())
    if not creds or not creds.valid:
        return None
    return creds


def load_ga4_data():
    """Fetch GA4 pageviews/day and top pages for last DAYS days.
    Returns {"daily": {date_str: pageviews}, "top_pages": [{path, views}]}.
    """
    creds = _ga4_credentials()
    if not creds or not GA4_PROPERTY_ID:
        return {"daily": {}, "top_pages": []}

    try:
        client = BetaAnalyticsDataClient(credentials=creds)

        # Daily pageviews
        today = date.today()
        start = (today - timedelta(days=DAYS)).isoformat()
        end = today.isoformat()

        resp = client.run_report(RunReportRequest(
            property=f"properties/{GA4_PROPERTY_ID}",
            date_ranges=[DateRange(start_date=start, end_date=end)],
            metrics=[Metric(name="screenPageViews")],
            dimensions=[Dimension(name="date")],
        ))
        daily = {}
        for row in resp.rows:
            d = row.dimension_values[0].value  # YYYYMMDD
            d_iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            daily[d_iso] = int(row.metric_values[0].value)

        # Top pages
        resp2 = client.run_report(RunReportRequest(
            property=f"properties/{GA4_PROPERTY_ID}",
            date_ranges=[DateRange(start_date=start, end_date=end)],
            metrics=[Metric(name="screenPageViews")],
            dimensions=[Dimension(name="pagePath")],
            order_bys=[OrderBy(metric=OrderBy.MetricOrderBy(metric_name="screenPageViews"), desc=True)],
            limit=10,
        ))
        top_pages = []
        for row in resp2.rows:
            top_pages.append({
                "path": row.dimension_values[0].value,
                "views": int(row.metric_values[0].value),
            })

        return {"daily": daily, "top_pages": top_pages}
    except Exception as e:
        print(f"GA4 error: {e}")
        return {"daily": {}, "top_pages": []}


# ── Date range helper ──────────────────────────────────────────────────────────

def last_n_days(n=DAYS):
    today = date.today()
    return [(today - timedelta(days=n - 1 - i)).isoformat() for i in range(n)]


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/favicon.png")
def favicon():
    from PIL import Image, ImageDraw
    import io
    from flask import send_file
    img = Image.new("RGB", (32, 32), (17, 17, 17))
    d = ImageDraw.Draw(img)
    d.rectangle([2, 16, 9, 31],  fill=(41, 121, 255))
    d.rectangle([2,  8, 9, 15],  fill=(253, 108, 29))
    d.rectangle([12, 22, 19, 31], fill=(41, 121, 255))
    d.rectangle([12, 12, 19, 21], fill=(253, 108, 29))
    d.rectangle([12,  4, 19, 11], fill=(213, 0, 50))
    d.rectangle([22, 22, 29, 31], fill=(41, 121, 255))
    d.rectangle([22, 14, 29, 21], fill=(253, 108, 29))
    d.rectangle([22, 10, 29, 13], fill=(213, 0, 50))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


@app.route("/api/data")
def api_data():
    cached = _api_data_cached()
    return jsonify(cached)


# Today's 0分 total, kept warm by _warm_loop (2026-10-25): the live xlwings
# read takes ~1s, so the page never waits on it. 90s TTL: the warmer refreshes
# it every 60s, so a request only builds it itself when the warmer isn't running.
_POINTS_TODAY_CACHE: dict = {"payload": None, "ts": 0.0}
_POINTS_TODAY_TTL = 90.0


@app.route("/api/points-today")
def api_points_today():
    c = _POINTS_TODAY_CACHE
    if c["payload"] is None or time.time() - c["ts"] >= _POINTS_TODAY_TTL:
        c["payload"], c["ts"] = _build_points_today(), time.time()
    return jsonify(c["payload"])


def _build_points_today() -> dict:
    """0分 column D for today's row (today's #points total): from the Neon
    book (what janus shows), else a live Excel read."""
    today = date.today()
    try:
        rows = _neon_book_reads().date_rows("0分", [today], ["D"])
        if rows is not None:
            v = (rows.get(today.isoformat()) or {}).get("D")
            ok = isinstance(v, (int, float)) and not isinstance(v, bool)
            return {"value": round(float(v), 1) if ok else None}
    except Exception as e:
        print(f"points-today book read failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    try:
        _no_excel()
        import xlwings as xw
        wb = xw.Book(str(NEON_PATH))
        ws = wb.sheets["0分"]
        last_row = ws.range("B2").end("down").row
        # Scan from bottom up — today's row is near the end.
        b_vals = ws.range(f"B3:B{last_row}").value
        if not isinstance(b_vals, list):
            b_vals = [b_vals]
        target_row = None
        for i in range(len(b_vals) - 1, -1, -1):
            b = b_vals[i]
            d = None
            if isinstance(b, datetime):
                d = b.date()
            elif isinstance(b, date):
                d = b
            if d == today:
                target_row = i + 3
                break
        if target_row is None:
            return {"value": None}
        v = ws.range(f"D{target_row}").value
        if isinstance(v, (int, float)):
            return {"value": round(float(v), 1)}
        return {"value": None}
    except Exception as e:
        return {"value": None, "error": str(e)}


@app.route("/api/chart-granular")
def api_chart_granular():
    granularity = request.args.get("granularity", "weekly")
    if granularity not in ("weekly", "monthly", "block", "daily"):
        granularity = "weekly"
    offset = _parse_offset(request.args.get("offset"))
    return jsonify(_granular_cached(granularity, offset))


@app.route("/api/refresh", methods=["GET", "POST"])
def api_refresh():
    """Invalidate the data cache so the next /api/data fetch is fresh."""
    with _API_DATA_LOCK:
        _API_DATA_CACHE["payload"] = None
        _API_DATA_CACHE["ts"] = 0.0
    with _WEEKLY_LOCK:
        _WEEKLY_CACHE["payload"] = None
        _WEEKLY_CACHE["ts"] = 0.0
    with _GRANULAR_LOCK:
        _GRANULAR_CACHE.clear()
    _POINTS_TODAY_CACHE["payload"] = None
    _toggl_live_clear()
    jmreads.invalidate()
    return jsonify({"status": "ok"})


# 60s TTL cache for /api/data — avoids re-fetching everything on refresh-spam.
_API_DATA_CACHE: dict = {"payload": None, "ts": 0.0}
_API_DATA_LOCK = threading.Lock()
_API_DATA_TTL = 300.0


def _api_data_cached():
    now = time.time()
    with _API_DATA_LOCK:
        if _API_DATA_CACHE["payload"] is not None and (now - _API_DATA_CACHE["ts"]) < _API_DATA_TTL:
            return _API_DATA_CACHE["payload"]
    payload = _build_api_data()
    with _API_DATA_LOCK:
        _API_DATA_CACHE["payload"] = payload
        _API_DATA_CACHE["ts"] = time.time()
    return payload


# 5-min TTL cache for /api/chart-granular, keyed by granularity
_GRANULAR_CACHE: dict = {}
_GRANULAR_LOCK = threading.Lock()
_GRANULAR_TTL = 300.0


def _granular_cached(granularity, offset=0):
    """Keyed by (granularity, offset). Paged-back windows (offset > 0) end on
    immutable days, so they get a longer TTL than the live window."""
    now = time.time()
    key = (granularity, int(offset or 0))
    ttl = _GRANULAR_TTL if key[1] == 0 else _GRANULAR_TTL * 12
    with _GRANULAR_LOCK:
        entry = _GRANULAR_CACHE.get(key)
        if entry is not None and (now - entry["ts"]) < ttl:
            return entry["payload"]
    payload = _build_granular_chart_data(granularity, offset=key[1])
    with _GRANULAR_LOCK:
        _GRANULAR_CACHE[key] = {"payload": payload, "ts": time.time()}
    return payload


def _weekly_paged_cached(offset):
    """Paged-back /api/weekly windows share _GRANULAR_CACHE (so /api/refresh
    clears them too); offset 0 keeps its own _WEEKLY_CACHE slot."""
    key = ("weekly8", int(offset))
    now = time.time()
    with _GRANULAR_LOCK:
        entry = _GRANULAR_CACHE.get(key)
        if entry is not None and (now - entry["ts"]) < _GRANULAR_TTL * 12:
            return entry["payload"]
    payload = _build_weekly_data(offset=key[1])
    with _GRANULAR_LOCK:
        _GRANULAR_CACHE[key] = {"payload": payload, "ts": time.time()}
    return payload


def _parse_offset(raw):
    try:
        return max(0, min(int(raw or 0), 400))
    except (TypeError, ValueError):
        return 0


def _build_api_data():
    dates = last_n_days()

    # xlwings uses AppleScript and cannot run in a background thread.
    # Run it in the main thread first, then parallelize the rest.
    try:
        points_raw = load_points_data()
    except Exception:
        points_raw = {}

    try:
        cache_raw = load_cache_data()
    except Exception:
        cache_raw = {card["label"]: None for card in CACHE_CARDS}
    cache_raw.update(load_target_cache())

    loaders = {
        "toggl": load_toggl_data,
        "turns": load_turns_data,
        "tasks": load_tasks_data,
        "email": load_email_data,
        "imsg": load_imessage_stats,
        "ga4": load_ga4_data,
        "neon_edits": load_neon_manual_edits,
        "focus": load_focus_data,
    }
    raw = {}
    with ThreadPoolExecutor(max_workers=len(loaders)) as ex:
        futures = {name: ex.submit(fn) for name, fn in loaders.items()}
        for name, fut in futures.items():
            try:
                raw[name] = fut.result()
            except Exception:
                raw[name] = {} if name != "imsg" else None
    toggl_result = raw["toggl"]
    if isinstance(toggl_result, tuple):
        toggl_raw, toggl_entry_counts = toggl_result
    else:
        toggl_raw, toggl_entry_counts = toggl_result, {}
    turns_raw = raw["turns"]
    tasks_raw = raw["tasks"]
    email_raw = raw["email"]
    imsg_stats = raw["imsg"]
    ga4_raw = raw["ga4"]
    # capture before `raw` is shadowed by the ratio loop below
    neon_edits_raw = raw.get("neon_edits") or {}
    focus_raw = raw.get("focus") or {}

    # Build sorted label lists
    all_point_labels = [m["label"] for m in POINTS_COLS.values()]
    point_colors = {m["label"]: m["color"] for m in POINTS_COLS.values()}

    # Points order: i9 bottom, xk, m5, then others
    POINTS_PRIORITY = ["i9", "xk", "m5"]
    def points_sort_key(label):
        if label in POINTS_PRIORITY:
            return (0, POINTS_PRIORITY.index(label))
        return (1, all_point_labels.index(label))
    ordered_point_labels = sorted(all_point_labels, key=points_sort_key)

    # Collect all project codes that appear in toggl data
    # Time order: i9 bottom, xk87, m5x2, others by volume, 睡觉 top
    TIME_PRIORITY = ["i9", "xk87", "m5x2"]
    all_project_codes = {code for day_data in toggl_raw.values() for code in day_data}
    def time_sort_key(code):
        if code in TIME_PRIORITY:
            return (0, TIME_PRIORITY.index(code))
        if code == "睡觉":
            return (2, 0)
        return (1, -sum(v.get(code, 0) for v in toggl_raw.values()))
    all_projects = sorted(all_project_codes, key=time_sort_key)

    # Build chart datasets
    points_datasets = []
    for label in ordered_point_labels:
        values = [points_raw.get(d, {}).get(label, 0) for d in dates]
        if any(v > 0 for v in values):
            points_datasets.append({
                "label": label,
                "data": values,
                "backgroundColor": point_colors.get(label, "#9e9e9e"),
            })

    time_datasets = []
    for code in all_projects:
        values = [int(toggl_raw.get(d, {}).get(code, 0)) for d in dates]
        if any(v > 0 for v in values):
            time_datasets.append({
                "label": code,
                "data": values,
                "backgroundColor": PROJECT_COLORS.get(code, "#424242"),
            })

    turns_values = [turns_raw.get(d, 0) for d in dates]
    tasks_neon    = [tasks_raw.get(d, {}).get("neon", 0)    for d in dates]
    tasks_posthoc = [tasks_raw.get(d, {}).get("posthoc", 0) for d in dates]
    tasks_1n      = [tasks_raw.get(d, {}).get("one_n", 0)   for d in dates]
    tasks_neg1n   = [tasks_raw.get(d, {}).get("neg1n", 0)   for d in dates]
    tasks_other   = [tasks_raw.get(d, {}).get("other", 0)   for d in dates]
    tasks_values  = [tasks_raw.get(d, {}).get("total", 0)   for d in dates]
    time_entries_values = [sum(toggl_entry_counts.get(d, {}).values()) for d in dates]

    # Build stacked entry-count datasets (same project order as time chart)
    entry_projects = {code for day_data in toggl_entry_counts.values() for code in day_data}
    entry_projects_sorted = [p for p in all_projects if p in entry_projects]
    entries_datasets = []
    for code in entry_projects_sorted:
        values = [toggl_entry_counts.get(d, {}).get(code, 0) for d in dates]
        if any(v > 0 for v in values):
            entries_datasets.append({
                "label": code,
                "data": values,
                "backgroundColor": PROJECT_COLORS.get(code, "#424242"),
            })

    # shots/task = tasks completed / turns (None when either is 0)
    shots_per_task = []
    for t, tr in zip(tasks_values, turns_values):
        if t > 0 and tr > 0:
            shots_per_task.append(round(tr / t, 1))
        else:
            shots_per_task.append(None)

    # 分/min ratio datasets (7-day rolling, exclude days with <30 min tracked)
    RATIO_DOMAINS = [
        {"label": "xk",  "pts_col": "xk",  "time_codes": ["xk87", "xk88"], "color": "#fd6c1d"},
        {"label": "i9",  "pts_col": "i9",  "time_codes": ["i9"],            "color": "#2979ff"},
        {"label": "m5",  "pts_col": "m5",  "time_codes": ["m5x2"],          "color": "#d50032"},
    ]
    ratio_datasets = []
    for dom in RATIO_DOMAINS:
        raw = []
        for d in dates:
            pts = points_raw.get(d, {}).get(dom["pts_col"], 0)
            mins = sum(toggl_raw.get(d, {}).get(c, 0) for c in dom["time_codes"])
            raw.append((pts, mins))
        # 7-day rolling average ratio
        rolling = []
        for i in range(len(dates)):
            window = raw[max(0, i - 6): i + 1]
            total_pts = sum(p for p, _ in window)
            total_mins = sum(m for _, m in window)
            if total_mins >= 30:
                rolling.append(round(total_pts / total_mins, 2))
            else:
                rolling.append(None)
        ratio_datasets.append({
            "label": dom["label"],
            "data": rolling,
            "borderColor": dom["color"],
            "backgroundColor": "transparent",
            "borderWidth": 2,
            "pointRadius": 2,
            "tension": 0.3,
            "spanGaps": True,
        })

    # Email response time datasets — one line per account (response time) +
    # one bar per account (email count, secondary y-axis). Merge logic lives
    # in _build_email_by_account (shared with the weekly/monthly granular
    # builder via _bucket_email_by_account) so it's written exactly once.
    email_summary = email_raw.get("summary", {})
    email_by_account = _build_email_by_account(email_raw, dates)
    email_datasets = _build_email_datasets(email_by_account, dates)

    # Summary stats
    total_points = {label: sum(points_raw.get(d, {}).get(label, 0) for d in dates)
                    for label in all_point_labels}
    total_time = {code: sum(toggl_raw.get(d, {}).get(code, 0) for d in dates)
                  for code in all_projects}

    # GA4 pageviews per day
    ga4_daily = ga4_raw.get("daily", {})
    ga4_views = [ga4_daily.get(d, 0) for d in dates]

    cache_payload = [
        {
            "label":  card["label"],
            "value":  cache_raw.get(card["label"]),
            "color":  card["color"],
            "period": card.get("period", "2026"),
        }
        for card in CACHE_CARDS + TARGET_CACHE_CARDS
    ]

    return {
        "dates": [d[5:] for d in dates],  # MM-DD for display
        "window": _window_meta(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]), 0),
        "cache": cache_payload,
        "points": {"datasets": points_datasets},
        "time": {"datasets": time_datasets},
        "turns": turns_values,
        "tasks": tasks_values,
        "tasks_neon": tasks_neon,
        "tasks_posthoc": tasks_posthoc,
        "tasks_1n": tasks_1n,
        "tasks_neg1n": tasks_neg1n,
        "tasks_other": tasks_other,
        "time_entries": time_entries_values,
        "entries": {"datasets": entries_datasets},
        "shots_per_task": shots_per_task,
        "focus": {k: [focus_raw.get(d, {}).get(k, 0) for d in dates]
                  for k in ("longest", "deep", "work")},
        "deferrals": {"task": [tasks_raw.get(d, {}).get("deferred_task", 0) for d in dates],
                      "habit": [tasks_raw.get(d, {}).get("deferred_habit", 0) for d in dates]},
        "ratio": {"datasets": ratio_datasets},
        "email": {"datasets": email_datasets, "summary": email_summary, "imessage": imsg_stats},
        "ga4": {"views": ga4_views, "top_pages": ga4_raw.get("top_pages", [])},
        "neon_edits": neon_edits_raw,
        "summary": {
            "total_points": {k: int(v) for k, v in total_points.items() if v > 0},
            "total_mins": {k: int(v) for k, v in total_time.items() if v > 0},
            "total_turns": sum(turns_values),
            "total_tasks": sum(tasks_values),
            "total_views": sum(ga4_views),
        }
    }


# ── HTML templates ─────────────────────────────────────────────────────────────

_SHARED_STYLE = """
<meta charset="utf-8">
<link rel="icon" type="image/png" href="/favicon.png">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<script>
// Offline + mount-prefix shim, shared by every page (2026-11-12: JM "jm dash
// should work offline"). Two jobs:
//  1. PREFIX. The phone loads https://ix.tail9c51d5.ts.net/personal/ and
//     tailscale serve strips /personal before proxying to :5558, so the pages'
//     absolute '/api/...' URLs 404 at the tailnet root (verified 2026-11-12:
//     the iOS shell rendered with no data). PREFIX is the mount path ('' at
//     http://ix:5558/, '/personal' at /personal, /personal/ or /personal/slice);
//     cachedJSON prepends it and, on DOMContentLoaded, so do the page's own
//     root-relative links, iframe, images and icon.
//  2. cachedJSON(url). Fetch JSON and mirror the body into localStorage keyed
//     by URL; on a network error / non-2xx (or 10 s with a copy on hand) serve
//     the stored copy and show "offline · data from HH:MM" (oldest copy in
//     use). The iOS app (DashboardView.swift) saves the rendered page as a web
//     archive, which carries the HTML, Chart.js from the CDN and the cover
//     images but never fetch() bodies — this shim carries the data, so
//     Chart.js is NOT vendored (205 KB saved; the archive is the offline copy).
// The archive serialises the already-rendered DOM and its scripts run again on
// load, so pages clear each container before filling it and the rewrites here
// are idempotent. Chart missing (archive without the CDN script): a stub keeps
// the badges filling with blank canvases instead of a thrown render.
const PREFIX = (location.pathname.match(/^(.*?)\\/?(?:slice|more|1s|jmreads|f695|review)?\\/?$/) || ['', ''])[1];
if (typeof Chart === 'undefined') { window.Chart = function () {}; window.Chart.prototype.destroy = function () {}; }
const _stale = new Map();   // url -> epoch ms of the stored copy being shown
function _offlineBadge() {
  let el = document.getElementById('offlineBadge');
  if (!el && document.body) {
    el = document.createElement('div'); el.id = 'offlineBadge'; el.className = 'badge';
    el.style.cssText = 'position:fixed;top:8px;left:50%;transform:translateX(-50%);z-index:9;opacity:.9;';
    document.body.appendChild(el);
  }
  return el;
}
function _paintStale() {
  const el = _offlineBadge();
  if (!el) return;
  if (!_stale.size || window !== window.top) { el.style.display = 'none'; return; }   // embedded /slice: the parent shows it
  const t = new Date(Math.min(..._stale.values())), now = new Date();
  const hm = String(t.getHours()).padStart(2, '0') + ':' + String(t.getMinutes()).padStart(2, '0');
  const day = t.toDateString() === now.toDateString() ? '' : `${t.getMonth() + 1}/${t.getDate()} `;
  el.textContent = `offline · data from ${day}${hm}`;
  el.style.display = '';
}
function cachedJSON(url) {
  const key = 'jmdash:' + url;
  let stored = null;
  try { stored = JSON.parse(localStorage.getItem(key)); } catch (e) {}
  const ctl = stored && window.AbortController ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), 10000) : null;
  return fetch(PREFIX + url, ctl ? { signal: ctl.signal } : {})
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(d => {
      try { localStorage.setItem(key, JSON.stringify({ t: Date.now(), d })); } catch (e) {}
      _stale.delete(url); _paintStale();
      return d;
    })
    .catch(err => {
      if (!stored || !('d' in stored)) throw err;
      _stale.set(url, stored.t); _paintStale();
      return stored.d;
    })
    .finally(() => { if (timer) clearTimeout(timer); });
}
document.addEventListener('DOMContentLoaded', () => {
  _paintStale();
  if (!PREFIX) return;
  const fix = (el, attr) => {
    const v = el.getAttribute(attr);
    if (v && v[0] === '/' && v[1] !== '/' && v !== PREFIX && !v.startsWith(PREFIX + '/') && !v.startsWith(PREFIX + '?')) el.setAttribute(attr, PREFIX + v);
  };
  document.querySelectorAll('a[href^="/"], link[href^="/"]').forEach(el => fix(el, 'href'));
  document.querySelectorAll('iframe[src^="/"], img[src^="/"]').forEach(el => fix(el, 'src'));
});
</script>
<style>
:root {
  --bg: #111; --card: #1a1a1a; --text: #eee;
  --h1: #aaa; --h2: #666;
  --badge-bg: #222; --badge-text: #aaa;
  --tick: #555; --grid: #222;
  --nav: #333; --nav-text: #aaa;
}
@media (prefers-color-scheme: light) {
  :root {
    --bg: #f4f4f4; --card: #fff; --text: #111;
    --h1: #444; --h2: #888;
    --badge-bg: #eee; --badge-text: #555;
    --tick: #aaa; --grid: #e0e0e0;
    --nav: #ddd; --nav-text: #555;
  }
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: var(--bg); color: var(--text); font-family: 'SF Mono', monospace; padding: 24px; }
.topbar { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 24px; }
h1 { font-size: 18px; color: var(--h1); letter-spacing: 2px; }
h2 { font-size: 13px; color: var(--h2); margin-bottom: 12px; letter-spacing: 1px; text-transform: uppercase; }
/* Window pager: ‹ › on each chart card. All pagers drive one shared offset
   (the cards share an x-axis), › is disabled at the live window. */
.pager { float: right; display: inline-flex; gap: 2px; margin-top: -2px; }
.pager button { background: var(--card); color: var(--h2); border: 1px solid var(--nav); border-radius: 4px; width: 22px; height: 18px; line-height: 14px; font-size: 13px; padding: 0; cursor: pointer; font-family: inherit; }
.pager button:hover { color: var(--h1); }
.pager button:disabled { opacity: 0.3; cursor: default; }
#windowLabel { font-size: 12px; color: var(--h2); letter-spacing: 1px; font-variant-numeric: tabular-nums; }
.nav-link { font-size: 12px; color: var(--nav-text); background: var(--nav); border-radius: 4px; padding: 4px 12px; text-decoration: none; letter-spacing: 1px; }
.nav-link:hover { opacity: 0.8; }
.grid { display: grid; grid-template-columns: 1fr; gap: 32px; margin-bottom: 32px; }
.card { background: var(--card); border-radius: 8px; padding: 20px; }
.chart-wrap { height: 280px; position: relative; max-width: 100%; }
.chart-wrap.sm { height: 200px; }
.chart-wrap.xs { height: 180px; }
.card { overflow: hidden; }
.summary { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
.badge { background: var(--badge-bg); border-radius: 4px; padding: 4px 10px; font-size: 12px; }
.badge span { color: var(--badge-text); }
.cache-bars { display: flex; flex-direction: column; gap: 8px; }
.cache-row { display: grid; grid-template-columns: 80px 1fr 1fr 70px; align-items: center; gap: 8px; font-size: 12px; }
.cache-label { color: var(--badge-text); text-align: right; padding-right: 8px; line-height: 1.1; }
.cache-label .period { display: block; font-size: 9px; opacity: 0.6; letter-spacing: 0.5px; }
.cache-track-l, .cache-track-r { height: 14px; position: relative; }
.cache-track-l { background: linear-gradient(to left, var(--grid), transparent); }
.cache-track-r { background: linear-gradient(to right, var(--grid), transparent); }
.cache-bar { position: absolute; top: 0; bottom: 0; border-radius: 2px; }
.cache-bar.neg { right: 0; }
.cache-bar.pos { left: 0; }
.cache-value { font-variant-numeric: tabular-nums; }
.cache-value.neg { color: #ff5252; }
.cache-value.pos { color: #00e676; }
.cache-value.zero { color: var(--badge-text); }
/* 媒 reads card on / (2026-11-12: JM "jm dash should have a good hcmc (ie jm
   reads"); whole card → /jmreads. Standard card background since 2026-12-06;
   hcmc Deep Sea survives only as the challenge-bar fill. */
.reads-card { display: block; color: var(--text); text-decoration: none; }
.reads-card:hover h2 { color: var(--h1); }
.reads-card h2 .chal { float: right; text-transform: none; letter-spacing: 0; color: var(--text); font-variant-numeric: tabular-nums; }
.reads-bar { height: 4px; background: var(--grid); border-radius: 2px; overflow: hidden; margin-bottom: 14px; }
.reads-bar div { height: 100%; width: 0; background: #3d7cc9; border-radius: 2px; }
.reads-now { display: flex; flex-wrap: wrap; gap: 12px 28px; }
.reads-book { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1 1 220px; }
.reads-book img, .reads-book .nocover { width: 30px; height: 45px; object-fit: cover; border-radius: 2px; background: var(--grid); flex: none; }
.reads-book .t { font-size: 13px; line-height: 1.25; }
.reads-book .a { font-size: 11px; color: var(--h2); margin-top: 2px; }
.reads-last { margin-top: 14px; font-size: 12px; color: var(--h2); }
.reads-last b { color: var(--text); font-weight: 500; }
.reads-last .stars { color: #ffd166; letter-spacing: 1px; }
.reads-last .stars .off { opacity: .3; }
</style>
"""

_SHARED_JS_HEAD = """
const DARK = window.matchMedia('(prefers-color-scheme: dark)').matches;
const TICK = DARK ? '#555' : '#aaa';
const GRID = DARK ? '#222' : '#e0e0e0';

const CHART_DEFAULTS = {
  responsive: true, maintainAspectRatio: false,
  plugins: { legend: { display: false } },
  scales: {
    x: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
    y: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } }
  }
};
"""

HTML = """<!DOCTYPE html>
<html>
<head>
<title>jm dashboard</title>
""" + _SHARED_STYLE + """
</head>
<body>
<div class="topbar">
  <div style="display:flex;align-items:baseline;gap:12px;">
    <h1>JM DASH</h1>
    <select id="granularitySelect" style="background:var(--card);color:var(--h1);border:1px solid var(--nav);border-radius:4px;padding:3px 8px;font-size:12px;letter-spacing:1px;font-family:inherit;">
      <option value="block" selected>PER BLOCK</option>
      <option value="daily">DAILY</option>
      <option value="weekly">WEEKLY</option>
      <option value="monthly">MONTHLY</option>
    </select>
    <span class="pager" style="float:none;margin:0;"><button data-dir="-1" title="earlier window">‹</button><button data-dir="1" title="later window" disabled>›</button></span>
    <span id="windowLabel"></span>
  </div>
  <div style="display:flex;align-items:baseline;gap:16px;">
    <div id="ptsToday" style="font-size:14px;color:var(--h1);letter-spacing:1px;font-variant-numeric:tabular-nums;">分 <span id="ptsTodayVal" style="color:var(--text);font-weight:600;">…</span></div>
    <div style="font-size:14px;color:var(--h1);letter-spacing:1px;font-variant-numeric:tabular-nums;">Oct 2 '27: <span id="daysLeftVal" style="color:var(--text);font-weight:600;"></span><script>document.getElementById('daysLeftVal').textContent=Math.ceil((new Date('2027-10-02')-new Date())/864e5)+'d';</script></div>
    <span id="offlineBadge" class="badge" style="display:none"></span>
    <a class="nav-link" href="/jmreads">READS</a>
    <a class="nav-link" href="/review">REVIEW</a>
    <a class="nav-link" href="/slice">SLICE</a>
    <a class="nav-link" href="/more">MORE →</a>
  </div>
</div>
<div class="grid">
  <!-- Points/time by project or source (replaced Points and Manual Edits
       charts 2026-10-05). Same page as /slice, embedded; it reports its
       height so the frame never scrolls. -->
  <div class="card" style="grid-column: 1 / -1; padding: 0;">
    <iframe id="sliceFrame" src="/slice?embed=1" title="slice" scrolling="no"
            style="width:100%; height:900px; border:0; display:block; background:transparent;"></iframe>
  </div>
  <div class="card">
    <h2>2026 Cache</h2>
    <div id="cacheBars" class="cache-bars"></div>
  </div>
  <a class="card reads-card" id="readsCard" href="/jmreads">
    <h2>媒 · Reading<span class="chal" id="readsChallenge"></span></h2>
    <div class="reads-bar"><div id="readsBarFill"></div></div>
    <div class="reads-now" id="readsNow"></div>
    <div class="reads-last" id="readsLast"></div>
  </a>
  <div class="card">
    <h2><span id="timeLabel">Time / Day</span><span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap"><canvas id="timeChart"></canvas></div>
    <div class="summary" id="timeSummary"></div>
  </div>
  <div class="card" style="display:none">
    <h2><span id="pointsLabel">Points / Day</span><span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap"><canvas id="pointsChart"></canvas></div>
    <div class="summary" id="pointsSummary"></div>
  </div>
  <!-- System health (2026-12-06, JM: "I still want to see how well the
       system is working"): pipeline and coverage cards, below the day. -->
  <h2 class="health-h" style="margin:8px 0 -20px;color:var(--h1);">System health</h2>
  <div class="card">
    <h2><span id="tasksEntriesLabel">Tasks &amp; Entries / Day</span><span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap xs"><canvas id="tasksChart"></canvas></div>
    <div class="summary" id="tasksSummary"></div>
    <div class="chart-wrap xs"><canvas id="entriesChart"></canvas></div>
    <div class="summary" id="entriesSummary"></div>
  </div>
  <div class="card">
    <h2>Project Bocking — Comms Response Time<span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap sm"><canvas id="emailChart"></canvas></div>
    <div class="summary" id="emailSummary"></div>
  </div>
  <div class="card">
    <h2 title="tools/personal-dashboard/task_coverage.py over the last 7 days (data architecture scoreboard)">Task coverage · 7 days</h2>
    <div class="summary" id="coverageSummary" style="margin-top:0"><div class="badge"><span>coverage</span> …</div></div>
    <div class="note" id="coverageNote" style="font-size:11px;color:var(--h2);margin-top:10px"></div>
  </div>
</div>
<script>
window.addEventListener('message', e => {
  if (e.data && e.data.sliceReady && typeof postSliceWindow === 'function') postSliceWindow();
  if (e.data && e.data.sliceHeight) {
    document.getElementById('sliceFrame').style.height = e.data.sliceHeight + 'px';
  }
});
</script>

<script>
""" + _SHARED_JS_HEAD + """
// Live #points-today poller (0分 col D)
function pollPointsToday() {
  cachedJSON('/api/points-today').then(d => {
    const el = document.getElementById('ptsTodayVal');
    if (!el) return;
    el.textContent = (d && d.value != null) ? Math.round(d.value) : '—';
  }).catch(() => {});
}
pollPointsToday();
setInterval(pollPointsToday, 30000);

// System health · task coverage (task_coverage.measure, computed in the
// background server-side; "pending" until the first run lands).
function loadCoverage(tries) {
  cachedJSON('/api/coverage').then(c => {
    const el = document.getElementById('coverageSummary');
    if (!el) return;
    if (c.pending) {
      el.innerHTML = '<div class="badge"><span>coverage</span> measuring…</div>';
      if (tries < 12) setTimeout(() => loadCoverage(tries + 1), 10000);
      return;
    }
    const p = c.points || {}, m = c.minutes || {};
    const pct = v => Math.round(100 * (v || 0)) + '%';
    const traced = p['formula, cause traced'] || 0, inferred = p['formula, inferred'] || 0;
    el.innerHTML = [
      ['分 surface', pct(p['surface known'])], ['分 task', pct(p['task id on the write'])],
      ['formula traced', pct(traced)], ['formula inferred', pct(inferred)],
      ['min surface', pct(m['creator logged (surface)'])], ['min linked', pct(m['linked to a task'])],
    ].map(([k, v]) => `<div class="badge"><span>${k}</span> ${v}</div>`).join('');
    document.getElementById('coverageNote').textContent =
      `${c.start} – ${c.end} · ${Math.round(c.points_total)} 分, ${Math.round(c.minutes_total)} min` +
      ((c.short || []).length ? ' · below target: ' + c.short.join('; ') : '');
  }).catch(() => {});
}
loadCoverage(0);

// 媒 reads card: /api/reads (jmreads.py, cached 600 s server-side) through the
// offline helper. Up to three books on the go, the year's challenge, the last
// book finished. Containers are replaced, not appended (archive re-run).
cachedJSON('/api/reads').then(d => {
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const c = d.challenge || {};
  const diff = c.ahead || 0;
  document.getElementById('readsChallenge').textContent =
    `${c.read}/${c.goal} · ${diff >= 0 ? 'ahead +' + diff : 'behind −' + Math.abs(diff)}`;
  document.getElementById('readsBarFill').style.width = Math.max(0, Math.min(100, c.pct || 0)) + '%';
  const now = (d.reading || []).slice(0, 3);
  document.getElementById('readsNow').innerHTML = now.length ? now.map(b => `
    <div class="reads-book">${b.cover ? `<img src="${PREFIX}${esc(b.cover)}" alt="" onerror="this.style.visibility='hidden'">` : '<div class="nocover"></div>'}
      <div style="min-width:0"><div class="t">${esc(b.title)}</div><div class="a">${esc(b.author)}</div></div>
    </div>`).join('') : '<div class="reads-book"><div class="a">nothing on the go</div></div>';
  const last = (d.read || [])[0];
  const stars = n => n ? ` <span class="stars">${'★'.repeat(n)}<span class="off">${'★'.repeat(5 - n)}</span></span>` : '';
  const when = b => String(b.finished || b.date || '').replace(/-/g, '.');
  document.getElementById('readsLast').innerHTML = last
    ? `last finished · <b>${esc(last.title)}</b> · ${esc(when(last))}${stars(last.score)}`
    : 'nothing finished yet this year';
}).catch(() => {
  document.getElementById('readsLast').textContent = 'reads unavailable';
});

// Task/Entries/Time/Points charts — shared renderer for daily/weekly/monthly.
// Daily granularity reuses the /api/data payload already on the page (cached
// in dailyPayload); weekly/monthly fetch /api/chart-granular on demand.
let dailyPayload = null;
let _tasksChart = null, _entriesChart = null, _timeChart = null, _pointsChart = null, _emailChart = null;
const GRANULARITY_NOUN = { daily: 'Day', weekly: 'Week', monthly: 'Month', block: 'Block' };

function renderFourCharts(data, granularity) {
  const labels = data.dates;
  const isDaily = granularity === 'daily';
  const noun = GRANULARITY_NOUN[granularity] || 'Day';
  document.getElementById('tasksEntriesLabel').textContent = `Tasks & Entries / ${noun}`;
  document.getElementById('timeLabel').textContent = `Time / ${noun}`;
  document.getElementById('pointsLabel').textContent = `Points / ${noun}`;

  if (_pointsChart) _pointsChart.destroy();
  _pointsChart = new Chart(document.getElementById('pointsChart'), {
    type: 'bar',
    data: { labels, datasets: data.points.datasets },
    options: isDaily ? {
      ...CHART_DEFAULTS,
      scales: {
        ...CHART_DEFAULTS.scales,
        y: {
          ...CHART_DEFAULTS.scales.y,
          max: 2160,
          ticks: {
            ...CHART_DEFAULTS.scales.y.ticks,
            stepSize: 360,
            callback: v => [0,360,720,1080,1440,2160].includes(v) ? v : ''
          }
        }
      }
    } : CHART_DEFAULTS
  });

  if (_timeChart) _timeChart.destroy();
  const isBlock = granularity === 'block';
  _timeChart = new Chart(document.getElementById('timeChart'), {
    type: 'bar',
    data: { labels, datasets: data.time.datasets },
    options: isDaily
      ? { ...CHART_DEFAULTS, scales: { ...CHART_DEFAULTS.scales, y: { ...CHART_DEFAULTS.scales.y, max: 1450 } } }
      : isBlock
      ? { ...CHART_DEFAULTS, scales: { ...CHART_DEFAULTS.scales, y: {
          ...CHART_DEFAULTS.scales.y, max: 120,
          ticks: { ...CHART_DEFAULTS.scales.y.ticks, stepSize: 30, callback: v => [0,30,60,90,120].includes(v) ? v : '' }
        } } }
      : CHART_DEFAULTS
  });

  const stackedOpts = {
    responsive: true, maintainAspectRatio: false,
    plugins: { legend: { display: false } },
    scales: {
      x: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
      y: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } }
    }
  };

  if (_tasksChart) _tasksChart.destroy();
  const taskSeries = [
    { label: '0₦', data: data.tasks_neon,    bg: '#0a0a0a' },
    { label: 'posthoc', data: data.tasks_posthoc, bg: '#7c4dff' },
    { label: '1₦', data: data.tasks_1n,      bg: '#00e676' },
    { label: '-1₦', data: data.tasks_neg1n,  bg: '#e53935' },
    { label: 't779', data: data.tasks_other, bg: '#2979ff' },
  ];
  _tasksChart = new Chart(document.getElementById('tasksChart'), {
    type: 'bar',
    data: { labels, datasets: taskSeries.map(s => ({
      label: s.label, data: s.data,
      backgroundColor: s.bg, borderColor: s.bg, borderWidth: 0,
    }))},
    options: stackedOpts
  });
  const tkEl = document.getElementById('tasksSummary');
  tkEl.innerHTML = '';
  taskSeries.forEach(s => {
    const b = document.createElement('div');
    b.className = 'badge';
    b.innerHTML = `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${s.bg};margin-right:4px;vertical-align:middle;"></span>${s.label}`;
    tkEl.appendChild(b);
  });

  if (_entriesChart) _entriesChart.destroy();
  _entriesChart = new Chart(document.getElementById('entriesChart'), {
    type: 'bar',
    data: { labels, datasets: data.entries.datasets.map(ds => ({
      label: ds.label, data: ds.data,
      backgroundColor: ds.backgroundColor, borderColor: ds.backgroundColor, borderWidth: 0,
    }))},
    options: stackedOpts
  });
  const enEl = document.getElementById('entriesSummary');
  enEl.innerHTML = '';
  const enTotal = (data.time_entries || []).reduce((a,b) => a+b, 0);
  const enBuckets = (data.time_entries || []).filter(v => v > 0).length;
  enEl.innerHTML = `<span class="badge">${enTotal} entries / ${enBuckets > 0 ? Math.round(enTotal/enBuckets) : 0} avg</span>`;

  // Points/time summary badges — summed from datasets directly, so this works
  // identically regardless of granularity (daily payload's separate
  // `summary.total_points/total_mins` field is daily-only and not reused here).
  const ptEl = document.getElementById('pointsSummary');
  ptEl.innerHTML = '';
  (data.points.datasets || [])
    .map(ds => [ds.label, (ds.data || []).reduce((a,b) => a+(b||0), 0), ds.backgroundColor])
    .sort((a,b) => b[1]-a[1])
    .forEach(([k,v,color]) => {
      const b = document.createElement('div');
      b.className = 'badge';
      const dot = color ? `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};margin-right:4px;vertical-align:middle;"></span>` : '';
      b.innerHTML = `${dot}${k} <span>${Math.round(v)}</span>`;
      ptEl.appendChild(b);
    });
  const tmEl = document.getElementById('timeSummary');
  tmEl.innerHTML = '';
  (data.time.datasets || [])
    .map(ds => [ds.label, (ds.data || []).reduce((a,b) => a+(b||0), 0), ds.backgroundColor])
    .sort((a,b) => b[1]-a[1])
    .forEach(([k,v,color]) => {
      const b = document.createElement('div');
      b.className = 'badge';
      const dot = color ? `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};margin-right:4px;vertical-align:middle;"></span>` : '';
      b.innerHTML = `${dot}${k} <span>${Math.round(v)}m</span>`;
      tmEl.appendChild(b);
    });
}

// Window paging: one shared offset (in whole windows of the current
// granularity) drives every chart card's ‹ › pager — the cards share an
// x-axis, so they page together. offset 0 = the live window. Daily at
// offset 0 keeps using the /api/data payload; every other (granularity,
// offset) pair fetches /api/chart-granular, which serves daily too.
const _granularCache = {};
let windowOffset = 0;
let _sliceWin = null;
function postSliceWindow() {
  const f = document.getElementById('sliceFrame');
  if (_sliceWin && f && f.contentWindow) f.contentWindow.postMessage({sliceWindow: _sliceWin}, '*');
}
document.getElementById('sliceFrame').addEventListener('load', postSliceWindow);
function renderWindow(d, g) {
  if (d.window) { _sliceWin = {granularity: g, start: d.window.start, end: d.window.end}; postSliceWindow(); }
  renderFourCharts(d, g);
  renderEmailChart(d);
  // Neon Manual Edits card removed 2026-12-06 (JM: "I don't even know what that means").
  const w = d.window || {};
  document.getElementById('windowLabel').textContent = w.label ? w.label + (windowOffset ? `  (−${windowOffset})` : '') : '';
  document.querySelectorAll('.pager button[data-dir="1"]').forEach(b => { b.disabled = windowOffset === 0; });
}
function loadGranularity(g) {
  const off = windowOffset;
  if (g === 'daily' && off === 0) {
    if (dailyPayload) renderWindow(dailyPayload, 'daily');
    return;
  }
  const key = `${g}:${off}`;
  if (_granularCache[key]) { renderWindow(_granularCache[key], g); return; }
  cachedJSON(`/api/chart-granular?granularity=${g}&offset=${off}`).then(d => {
    _granularCache[key] = d;
    if (windowOffset === off && document.getElementById('granularitySelect').value === g) renderWindow(d, g);
  });
}
function shiftWindow(dir) {
  windowOffset = Math.max(0, windowOffset - dir);  // ‹ (dir −1) goes further back
  loadGranularity(document.getElementById('granularitySelect').value);
}
document.getElementById('granularitySelect').addEventListener('change', (e) => { windowOffset = 0; loadGranularity(e.target.value); });
document.querySelectorAll('.pager button').forEach(b => b.addEventListener('click', () => shiftWindow(parseInt(b.dataset.dir, 10))));
document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
  if (e.key === 'ArrowLeft') shiftWindow(-1);
  if (e.key === 'ArrowRight') shiftWindow(1);
});

cachedJSON('/api/data').then(data => {
  dailyPayload = data;
  const labels = data.dates;

  // Cache bars (2026 cumulative + or - 分 by area; the year lives in the card title)
  // Bar width is normalized to ±200; values beyond that pin to full width
  // while the numeric label still shows the true value.
  const cache = data.cache || [];
  const maxAbs = 200;
  const cbEl = document.getElementById('cacheBars');
  cbEl.innerHTML = '';   // the offline web archive re-runs this on an already-filled DOM
  cache.forEach(c => {
    const row = document.createElement('div');
    row.className = 'cache-row';
    const v = c.value;
    const cls = v == null ? 'zero' : (v < 0 ? 'neg' : (v > 0 ? 'pos' : 'zero'));
    const display = v == null ? '—' : (v > 0 ? '+' : '') + Math.round(v);
    const pct = v == null ? 0 : Math.min(100, Math.abs(v) / maxAbs * 100);
    const negBar = (v != null && v < 0)
      ? `<div class="cache-bar neg" style="width:${pct}%;background:${c.color}"></div>` : '';
    const posBar = (v != null && v > 0)
      ? `<div class="cache-bar pos" style="width:${pct}%;background:${c.color}"></div>` : '';
    row.innerHTML = `
      <div class="cache-label">${c.label}</div>
      <div class="cache-track-l">${negBar}</div>
      <div class="cache-track-r">${posBar}</div>
      <div class="cache-value ${cls}">${display}</div>
    `;
    cbEl.appendChild(row);
  });

  loadGranularity(document.getElementById('granularitySelect').value);
});

// Email chart (Project Bocking): blended response-time line (purple) +
// per-account count bars (stacked). At block granularity data.email is
// built from real per-event recv_hour/recv_time timestamps (see
// _build_email_by_account_blocked in dashboard.py) rather than being
// daily-aggregate only — it's still absent if none of those sources had any
// reply in the trailing window, in which case fall back to a note instead
// of a misleading empty chart.
function renderEmailChart(data) {
  const canvas = document.getElementById('emailChart');
  const emEl = document.getElementById('emailSummary');
  if (_emailChart) { _emailChart.destroy(); _emailChart = null; }
  emEl.innerHTML = '';

  if (!data.email) {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    emEl.innerHTML = '<div class="badge">no comms data for this window</div>';
    return;
  }

  _emailChart = new Chart(canvas, {
    type: 'bar',
    data: { labels: data.dates, datasets: data.email.datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y:  { type: 'logarithmic', position: 'right', min: 10, max: 1440,
              ticks: { color: TICK, font: { size: 10 }, callback: v => [10,30,60,120,300,720,1440].includes(v) ? v+'m' : '' },
              afterBuildTicks: axis => { axis.ticks = [10,30,60,120,300,720,1440].map(v => ({value:v})); },
              grid: { color: GRID }, title: { display: true, text: 'min', color: TICK, font: { size: 10 } } },
        y2: { position: 'left', min: 0, stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { display: false }, title: { display: true, text: 'msgs', color: TICK, font: { size: 10 } } },
      }
    }
  });

  // Email legend (same style as Points/Day)
  const emLegend = [
    ['avg response', '#aa00ff', 'line'],
    ['avg response - daytime', '#ff4081', 'line'],
    ['outlook', '#00b8d4', 'bar'],
    ['teams', '#1249b4', 'bar'],
    ['m5x2 gmail', '#d50032', 'bar'],
    ['slack', '#9b0023', 'bar'],
    ['imessage', '#34c759', 'bar'],
    ['jbm gmail', '#1b5e20', 'bar'],
  ];
  emLegend.forEach(([label, color, type]) => {
    const b = document.createElement('div');
    b.className = 'badge';
    const shape = type === 'line'
      ? `<span style="display:inline-block;width:12px;height:2px;background:${color};margin-right:4px;vertical-align:middle;"></span>`
      : `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};margin-right:4px;vertical-align:middle;"></span>`;
    b.innerHTML = `${shape}${label}`;
    emEl.appendChild(b);
  });
}
</script>

<div style="text-align:center; margin:24px 0 12px; font-size:13px; color:var(--h2);">
  <a href="/1s" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ 1s weekly</a>
  &nbsp;·&nbsp;
  <a href="/2s" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ 2s monthly</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5555" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ jm-ai-dash</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5556" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ AI Dashboard (m5x2)</a>
  &nbsp;·&nbsp;
  <a href="/f695" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ JM Weekly reports</a>
  &nbsp;·&nbsp;
  <a href="/jmreads" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ jmreads</a>
  &nbsp;·&nbsp;
  <a href="https://m5x2.github.io/appfolio-dashboards-site/" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ m5x2 AppFolio dash</a>
</div>

</body>
</html>"""


SLICE_HTML = """<!DOCTYPE html>
<html>
<head>
<title>jm slice</title>
""" + _SHARED_STYLE + """
<style>
.controls { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; margin-bottom: 16px; font-size: 12px; }
.seg { display: inline-flex; border: 1px solid var(--nav); border-radius: 4px; overflow: hidden; }
.seg button { background: var(--card); color: var(--h2); border: 0; padding: 4px 10px; font: inherit; letter-spacing: 1px; cursor: pointer; }
.seg button.on { background: var(--nav); color: var(--text); }
.ctl-label { color: var(--h2); letter-spacing: 1px; margin-right: 6px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; font-size: 12px; }
.chip { border: 1px solid var(--nav); border-radius: 12px; padding: 2px 10px; cursor: pointer; color: var(--h2); user-select: none; }
.chip.on { color: var(--text); border-color: var(--h1); }
.chip i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
.note { font-size: 11px; color: var(--h2); margin-top: 10px; }
</style>
</head>
<body>
{% if not embed %}
<div class="topbar">
  <h1>JM DASH · SLICE</h1>
  <a class="nav-link" href="/">← DASH</a>
</div>
{% else %}
<style>body { margin: 0; padding: 0; background: transparent; } body > .card { margin: 0; } .standalone-only { display: none; }</style>
<script>
// Embedded in the main dash: report height so the parent sizes the iframe.
new ResizeObserver(() => parent.postMessage({sliceHeight: document.documentElement.scrollHeight}, '*'))
  .observe(document.body);
</script>
{% endif %}
<div class="card">
  <div class="controls">
    <span><span class="ctl-label">METRIC</span><span class="seg" data-key="metric"><button data-v="points" class="on">POINTS</button><button data-v="time">TIME</button></span></span>
    <span><span class="ctl-label">GROUP</span><span class="seg" data-key="group_by"><button data-v="project" class="on">PROJECT</button><button data-v="source">SOURCE</button><button data-v="tool">TOOL</button></span></span>
    <span class="standalone-only"><span class="ctl-label">GRAIN</span><span class="seg" data-key="grain"><button data-v="block">BLOCK</button><button data-v="day" class="on">DAY</button><button data-v="week">WEEK</button><button data-v="month">MONTH</button></span></span>
    <span class="standalone-only"><span class="ctl-label">DAYS</span><span class="seg" data-key="days"><button data-v="7">7</button><button data-v="14" class="on">14</button><button data-v="30">30</button><button data-v="90">90</button></span></span>
  </div>
  <div><span class="ctl-label">PROJECT</span><div class="chips" id="projectChips"></div></div>
  <div><span class="ctl-label">SOURCE</span><div class="chips" id="sourceChips"></div></div>
  <h2 style="margin-top:12px">Sum <span id="sumUnit"></span></h2>
  <div class="chart-wrap" style="height:320px"><canvas id="sliceChart"></canvas></div>
  <div class="summary" id="sliceSummary"></div>
  <div id="sliceDetail" style="display:none;margin-top:12px;font-size:12px;"></div>
  <h2 style="margin-top:24px">Count · events</h2>
  <div class="chart-wrap sm"><canvas id="countChart"></canvas></div>
  <div class="summary" id="countSummary"></div>
  <div class="note">Count = real events: ledger point writes with a nonzero change, or Toggl entries. The synthetic "unknown" remainder (and older Toggl days from the daily cache) count as 0 events.</div>
  <div class="note" id="sliceNote"></div>
</div>
<script>
""" + _SHARED_JS_HEAD + """
const state = {metric: 'points', group_by: 'project', grain: 'day', days: '14', project: new Set(), source: new Set()};
let chart = null, countChart = null, lastSlice = null;
const LS = 'jmSlice';
// Click-through (2026-12-06): a bar segment opens the events behind it
// (/api/slice/detail reads the facts table: ts, task, via, surface, value).
const escH = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function showDetail(bucket, key) {
  const d = lastSlice, box = document.getElementById('sliceDetail');
  if (!d) return;
  const q = new URLSearchParams({metric: d.metric, grain: d.grain, group_by: d.group_by, bucket, key,
    start: d.start, end: d.end, project: [...state.project].join(','), source: [...state.source].join(',')});
  box.style.display = 'block';
  box.innerHTML = `<div class="note">${escH(bucket)} · ${escH(key)} …</div>`;
  cachedJSON('/api/slice/detail?' + q).then(r => {
    const rows = r.rows.map(x => `<tr><td style="color:var(--h2);white-space:nowrap">${escH((x.ts || x.day).replace('T', ' ').slice(5, 16))}</td>
      <td>${escH(x.name || (x.cause ? 'formula credit' : '—'))}</td><td>${escH(x.via || '')}</td><td>${escH(x.surface || '')}</td>
      <td style="text-align:right">${x.value == null ? '' : Math.round(x.value * 10) / 10}</td></tr>`).join('');
    box.innerHTML = `<h2>${escH(bucket)} · ${escH(key)} · ${r.n} events · ${Math.round(r.total)} ${r.unit}
      <span style="float:right;cursor:pointer" onclick="this.closest('#sliceDetail').style.display='none'">✕</span></h2>` +
      (r.rows.length ? `<table style="width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums">
      <tr style="color:var(--h2)"><td>when</td><td>task / entry</td><td>via</td><td>surface</td><td style="text-align:right">value</td></tr>${rows}</table>`
      : '<div class="note">no events (a synthetic remainder or a daily-cache day has none to list)</div>');
  }).catch(e => { box.innerHTML = `<div class="note">${escH(e.message)}</div>`; });
}
try { const s = JSON.parse(localStorage.getItem(LS) || '{}');
  for (const k of ['metric','group_by','grain','days']) if (s[k]) state[k] = s[k];
  for (const k of ['project','source']) if (s[k]) state[k] = new Set(s[k]);
} catch (e) {}
function save() { try { localStorage.setItem(LS, JSON.stringify({...state, project: [...state.project], source: [...state.source]})); } catch (e) {} }

document.querySelectorAll('.seg').forEach(seg => {
  const key = seg.dataset.key;
  seg.querySelectorAll('button').forEach(b => {
    b.classList.toggle('on', b.dataset.v === state[key]);
    b.onclick = () => {
      state[key] = b.dataset.v;
      if (key === 'metric') { state.project.clear(); state.source.clear(); }
      seg.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
      save(); load();
    };
  });
});

function chips(el, key, values, colors) {
  el.innerHTML = '';
  values.forEach(v => {
    const c = document.createElement('span');
    c.className = 'chip' + (state[key].has(v) ? ' on' : '');
    c.innerHTML = `<i style="background:${colors[v] || '#888'}"></i>${v}`;
    c.onclick = () => { state[key].has(v) ? state[key].delete(v) : state[key].add(v); save(); load(); };
    el.appendChild(c);
  });
}

// Embedded: the main dash posts {sliceWindow: {granularity, start, end}} on
// every selector/pager change, so this chart shares the other cards' grain
// and span. Standalone /slice keeps its own GRAIN/DAYS controls.
const EMBED = window !== window.top;
const GRAIN_OF = {block: 'block', daily: 'day', weekly: 'week', monthly: 'month'};
let parentWin = null;
window.addEventListener('message', e => {
  const w = e.data && e.data.sliceWindow;
  if (!w || !GRAIN_OF[w.granularity]) return;
  parentWin = {grain: GRAIN_OF[w.granularity], start: w.start, end: w.end};
  load();
});
if (EMBED) parent.postMessage({sliceReady: true}, '*');   // ask for the window (load-event race)
async function load() {
  if (EMBED && !parentWin) return;
  const span = parentWin ? {grain: parentWin.grain, start: parentWin.start, end: parentWin.end}
                         : {grain: state.grain, days: state.days};
  const q = new URLSearchParams({metric: state.metric, group_by: state.group_by, ...span,
    project: [...state.project].join(','), source: [...state.source].join(',')});
  const d = await cachedJSON('/api/slice?' + q);
  chips(document.getElementById('projectChips'), 'project', d.dims.project, d.colors);
  chips(document.getElementById('sourceChips'), 'source', d.dims.source, d.colors);
  document.getElementById('sumUnit').textContent = '· ' + d.unit;
  const draw = (old, canvasId, summaryId, q, unit) => {
    const names = Object.keys(q.series);
    const datasets = names.map(n => ({label: n, data: q.series[n], backgroundColor: d.colors[n] || '#888', borderWidth: 0}));
    if (old) old.destroy();
    const c = new Chart(document.getElementById(canvasId), {type: 'bar', data: {labels: q.labels, datasets},
      options: {...CHART_DEFAULTS, plugins: {legend: {display: true, labels: {color: TICK, boxWidth: 10, font: {size: 10}}}},
        onClick: (ev, els) => { if (els.length) showDetail(q.labels[els[0].index], datasets[els[0].datasetIndex].label); }}});
    const total = names.reduce((a, n) => a + q.totals[n], 0);
    document.getElementById(summaryId).innerHTML =
      `<div class="badge"><span>total</span> ${Math.round(total)} ${unit}</div>` +
      names.map(n => `<div class="badge"><span>${n}</span> ${Math.round(q.totals[n])}</div>`).join('');
    return c;
  };
  lastSlice = d;
  chart = draw(chart, 'sliceChart', 'sliceSummary', d, d.unit);
  countChart = draw(countChart, 'countChart', 'countSummary', d.count, 'events');
  const notes = [];
  if (d.grain === 'block' && d.dropped) notes.push(`${Math.round(d.dropped)} ${d.unit} with no time of day (unattributed remainder, older Toggl days) left out of the block view.`);
  if (d.dims.source.includes('unknown')) notes.push('unknown = no source-log row to match (before Oct 2026, or a writer that logs nothing, e.g. /did run inside Claude).');
  if (d.dims.source.includes('auto')) notes.push('auto = daemons, plus formula credits no write explains.');
  document.getElementById('sliceNote').textContent = notes.join(' ');
}
load();
</script>
</body>
</html>
"""


MORE_HTML = """<!DOCTYPE html>
<html>
<head>
<title>jm dashboard · more</title>
""" + _SHARED_STYLE + """
</head>
<body>
<div class="topbar">
  <h1>JM · MORE</h1>
  <a class="nav-link" href="/">← MAIN</a>
</div>
<div class="grid">
  <div class="card">
    <h2>分 / min (7-day rolling) — xk · i9 · m5</h2>
    <div class="chart-wrap sm"><canvas id="ratioChart"></canvas></div>
  </div>
  <div class="card">
    <h2>Work blocks (i9 + m5x2): longest run · minutes in runs of 25m+ · all work minutes</h2>
    <div class="chart-wrap sm"><canvas id="focusChart"></canvas></div>
  </div>
  <div class="card">
    <h2>Deferrals / Day: tasks · habits and skips</h2>
    <div class="chart-wrap xs"><canvas id="deferChart"></canvas></div>
  </div>
  <div class="card">
    <h2>AI Turns / Day</h2>
    <div class="chart-wrap xs"><canvas id="turnsChart"></canvas></div>
  </div>
  <div class="card">
    <h2>Shots / Task (turns ÷ tasks, 7-day rolling)</h2>
    <div class="chart-wrap xs"><canvas id="shotsChart"></canvas></div>
  </div>
  <div class="card">
    <h2>o315 Blog — Pageviews / Day</h2>
    <div class="chart-wrap xs"><canvas id="ga4Chart"></canvas></div>
    <div class="summary" id="ga4Summary"></div>
  </div>
</div>

<div style="text-align:center; margin:24px 0 12px; font-size:13px; color:var(--muted);">
  <a href="/1s" style="color:var(--muted); text-decoration:none; border-bottom:1px dotted var(--muted);">→ 1s weekly</a>
  &nbsp;·&nbsp;
  <a href="/jmreads" style="color:var(--muted); text-decoration:none; border-bottom:1px dotted var(--muted);">→ jmreads</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5555" style="color:var(--muted); text-decoration:none; border-bottom:1px dotted var(--muted);">→ jm-ai-dash</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5556" style="color:var(--muted); text-decoration:none; border-bottom:1px dotted var(--muted);">→ AI Dashboard (m5x2)</a>
</div>

<script>
""" + _SHARED_JS_HEAD + """
cachedJSON('/api/data').then(data => {
  const labels = data.dates;

  // Ratio chart (line)
  new Chart(document.getElementById('ratioChart'), {
    type: 'line',
    data: { labels, datasets: data.ratio.datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: true, labels: { color: TICK, font: { size: 11 } } } },
      scales: {
        x: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } }
      }
    }
  });

  // Work blocks: bars for all work and deep minutes, line for the longest run
  const fo = data.focus || { longest: [], deep: [], work: [] };
  new Chart(document.getElementById('focusChart'), {
    data: { labels, datasets: [
      { type: 'line', label: 'longest run (min)', data: fo.longest, borderColor: '#ffd600',
        backgroundColor: 'transparent', borderWidth: 2, pointRadius: 2, tension: 0.3 },
      { type: 'bar', label: 'in runs of 25m+', data: fo.deep, backgroundColor: '#2979ff' },
      { type: 'bar', label: 'all work', data: fo.work, backgroundColor: '#2979ff33' },
    ]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: true, labels: { color: TICK, font: { size: 11 } } } },
      scales: {
        x: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID }, beginAtZero: true }
      }
    }
  });

  // Deferrals per day (stacked bar)
  const de = data.deferrals || { task: [], habit: [] };
  new Chart(document.getElementById('deferChart'), {
    type: 'bar',
    data: { labels, datasets: [
      { label: 'tasks', data: de.task, backgroundColor: '#d50032' },
      { label: 'habits and skips', data: de.habit, backgroundColor: '#7c4dff88' },
    ]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: true, labels: { color: TICK, font: { size: 11 } } } },
      scales: {
        x: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { stacked: true, ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID }, beginAtZero: true }
      }
    }
  });

  // Turns chart (bar)
  new Chart(document.getElementById('turnsChart'), {
    type: 'bar',
    data: { labels, datasets: [{
      label: 'turns',
      data: data.turns,
      backgroundColor: '#2979ff44',
      borderColor: '#2979ff',
      borderWidth: 1,
    }]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } }
      }
    }
  });

  // Shots/task chart (7-day rolling)
  const rolling7 = data.turns.map((_, i) => {
    const t7 = data.tasks.slice(Math.max(0, i - 6), i + 1).reduce((a, b) => a + b, 0);
    const tr7 = data.turns.slice(Math.max(0, i - 6), i + 1).reduce((a, b) => a + b, 0);
    return t7 > 0 ? Math.round(tr7 / t7 * 10) / 10 : null;
  });
  new Chart(document.getElementById('shotsChart'), {
    type: 'line',
    data: { labels, datasets: [{
      label: 'turns/task',
      data: rolling7,
      borderColor: '#aa00ff',
      backgroundColor: 'transparent',
      borderWidth: 2,
      pointRadius: 2,
      tension: 0.3,
      spanGaps: true,
    }]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } }
      }
    }
  });

  // GA4 pageviews chart
  const ga4 = data.ga4 || { views: [], top_pages: [] };
  new Chart(document.getElementById('ga4Chart'), {
    type: 'bar',
    data: { labels, datasets: [{
      label: 'pageviews',
      data: ga4.views,
      backgroundColor: '#00e67644',
      borderColor: '#00e676',
      borderWidth: 1,
    }]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID } },
        y: { ticks: { color: TICK, font: { size: 10 } }, grid: { color: GRID }, beginAtZero: true }
      }
    }
  });
  // Top pages badges
  const ga4El = document.getElementById('ga4Summary');
  const totalViews = data.summary.total_views || 0;
  if (totalViews > 0) {
    const tb = document.createElement('div');
    tb.className = 'badge';
    tb.innerHTML = `total <span>${totalViews}</span>`;
    ga4El.appendChild(tb);
  }
  (ga4.top_pages || []).slice(0, 5).forEach(p => {
    const b = document.createElement('div');
    b.className = 'badge';
    const short = p.path.length > 30 ? p.path.slice(0, 27) + '...' : p.path;
    b.innerHTML = `${short} <span>${p.views}</span>`;
    ga4El.appendChild(b);
  });
});
</script>
</body>
</html>"""


QUAL_HTML = """<!DOCTYPE html>
<html>
<head>
<title>2s · monthly</title>
""" + _SHARED_STYLE + """
<style>
.qwrap { overflow-x: auto; }
table.q { border-collapse: collapse; font-size: 13px; }
table.q th, table.q td { text-align: left; vertical-align: top; padding: 6px 10px; border-bottom: 1px solid #2a2a2a; }
table.q th { color: var(--h2); font-weight: normal; position: sticky; top: 0; background: var(--card); }
table.q td { color: var(--text); min-width: 140px; max-width: 280px; white-space: pre-wrap; }
table.q td.p, table.q th.p { position: sticky; left: 0; background: var(--card); min-width: 70px; color: var(--h1); }
table.q td.n { min-width: 50px; font-variant-numeric: tabular-nums; color: var(--h1); }
#qfilter { background: var(--card); color: var(--text); border: 1px solid #333; border-radius: 4px; padding: 4px 8px; font-family: inherit; width: 260px; }
</style>
</head>
<body>
<div class="topbar">
  <h1>2s MONTHLY</h1>
  <div style="display:flex;align-items:baseline;gap:16px;">
    <input id="qfilter" placeholder="filter months or words">
    <a class="nav-link" href="/1s">1s</a>
    <a class="nav-link" href="/">← DASH</a>
  </div>
</div>
<div class="card qwrap"><table class="q" id="qt"></table></div>
<div class="summary" id="qnote" style="margin:12px 0;color:var(--h2);font-size:12px;"></div>
<script>
let QDATA = null;
function esc(s) { return (s || '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }
function img(path, label, h) {
  const name = (path || '').replace(/^z_asts\//, '');
  if (!name) return '';
  const u = '/2s/img/' + encodeURIComponent(name);
  return '<a href="' + u + '" target="_blank" title="' + esc(label) + '"><img src="' + u + '" loading="lazy" style="max-height:' + h + 'px;max-width:220px;border-radius:4px;margin:2px;"></a>';
}
function render() {
  const f = document.getElementById('qfilter').value.toLowerCase();
  const cols = QDATA.questions.filter(q => q.active || q.type !== 'image');
  const charts = QDATA.questions.filter(q => !q.active && q.type === 'image');
  let h = '<tr><th class="p">month</th><th>分/d</th>' + cols.map(q => '<th>' + esc(q.label) + '</th>').join('')
        + (charts.length ? '<th>charts</th>' : '') + '</tr>';
  for (const m of QDATA.months) {
    const text = cols.filter(q => q.type !== 'image').map(q => m.answers[q.key] || '');
    if (f && !(m.period + ' ' + text.join(' ')).toLowerCase().includes(f)) continue;
    h += '<tr><td class="p">' + m.period + '</td><td class="n">' + (m.per_day == null ? '' : m.per_day.toLocaleString()) + '</td>'
       + cols.map(q => '<td>' + (q.type === 'image' ? img(m.answers[q.key], q.label, 140) : esc(m.answers[q.key] || '')) + '</td>').join('')
       + (charts.length ? '<td style="max-width:none;white-space:nowrap;">' + charts.map(q => img(m.answers[q.key], q.label, 70)).join('') + '</td>' : '')
       + '</tr>';
  }
  document.getElementById('qt').innerHTML = h;
}
fetch('/api/2s').then(r => r.json()).then(d => {
  QDATA = d;
  document.getElementById('qnote').textContent = d.months.length + ' months · answers from the journal (g245/answers), entered with tools/2s/2s-qual.py · 分/d only where the points cache covers the whole label-month';
  render();
});
document.getElementById('qfilter').addEventListener('input', render);
</script>
</body>
</html>
"""


WEEKLY_HTML = """<!DOCTYPE html>
<html>
<head>
<title>1s · weekly</title>
""" + _SHARED_STYLE + """
</head>
<body>
<div class="topbar">
  <h1>1s WEEKLY</h1>
  <div style="display:flex;align-items:baseline;gap:16px;">
    <div id="cumHead" style="font-size:14px;color:var(--h1);letter-spacing:1px;font-variant-numeric:tabular-nums;">…</div>
    <a class="nav-link" href="/">← DASH</a>
  </div>
</div>
<div class="grid">
  <div class="card">
    <h2>Points / Week <span id="weekWindowLabel" style="text-transform:none;letter-spacing:0;color:var(--text);"></span><span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap"><canvas id="pointsWeekChart"></canvas></div>
    <div class="summary" id="pointsWeekSummary"></div>
  </div>
  <div class="card">
    <h2>Time / Week (h)<span class="pager"><button data-dir="-1">‹</button><button data-dir="1" disabled>›</button></span></h2>
    <div class="chart-wrap"><canvas id="timeWeekChart"></canvas></div>
    <div class="summary" id="timeWeekSummary"></div>
  </div>
  <div class="card" style="grid-column:1/-1;">
    <h2>Cumulative Points · This Week vs Last (Su–Sa)</h2>
    <div class="chart-wrap"><canvas id="cumChart"></canvas></div>
    <div class="summary" id="cumSummary"></div>
  </div>
</div>

<div style="text-align:center; margin:24px 0 12px; font-size:13px; color:var(--h2);">
  <a href="/" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">← jm dash</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5555" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ jm-ai-dash</a>
  &nbsp;·&nbsp;
  <a href="http://ix:5556" style="color:var(--h2); text-decoration:none; border-bottom:1px dotted var(--h2);">→ AI Dashboard (m5x2)</a>
</div>

<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<script>
""" + _SHARED_JS_HEAD + """
function stackedOpts(unit) {
  const o = JSON.parse(JSON.stringify(CHART_DEFAULTS));
  o.plugins.tooltip = { mode: 'index', intersect: false };
  return o;
}

// The two weekly bar charts page back 8 weeks at a time via the shared ‹ ›
// pagers (offset in whole windows); the cumulative panel below always shows
// the current week, so it is drawn once from the offset-0 payload.
let _pointsWeekChart = null, _timeWeekChart = null, weekOffset = 0;
const _weeklyCache = {};
function renderWeekCharts(d) {
  if (_pointsWeekChart) _pointsWeekChart.destroy();
  _pointsWeekChart = new Chart(document.getElementById('pointsWeekChart'), {
    type: 'bar',
    data: { labels: d.weeks, datasets: d.points_week.datasets },
    options: stackedOpts('pts')
  });
  document.getElementById('pointsWeekSummary').textContent =
    d.points_week.datasets.map(s => s.label).join(' · ');

  if (_timeWeekChart) _timeWeekChart.destroy();
  _timeWeekChart = new Chart(document.getElementById('timeWeekChart'), {
    type: 'bar',
    data: { labels: d.weeks, datasets: d.time_week.datasets },
    options: stackedOpts('h')
  });
  document.getElementById('timeWeekSummary').textContent =
    d.time_week.datasets.map(s => s.label).join(' · ');

  const w = d.window || {};
  document.getElementById('weekWindowLabel').textContent = w.label ? `· ${w.label}` : '';
  document.querySelectorAll('.pager button[data-dir="1"]').forEach(b => { b.disabled = weekOffset === 0; });
}
function loadWeekWindow() {
  const off = weekOffset;
  if (_weeklyCache[off]) { renderWeekCharts(_weeklyCache[off]); return; }
  cachedJSON(`/api/weekly?offset=${off}`).then(d => {
    _weeklyCache[off] = d;
    if (weekOffset === off) renderWeekCharts(d);
  });
}
document.querySelectorAll('.pager button').forEach(b => b.addEventListener('click', () => {
  weekOffset = Math.max(0, weekOffset - parseInt(b.dataset.dir, 10));
  loadWeekWindow();
}));
document.addEventListener('keydown', (e) => {
  if (e.key === 'ArrowLeft') { weekOffset += 1; loadWeekWindow(); }
  if (e.key === 'ArrowRight' && weekOffset > 0) { weekOffset -= 1; loadWeekWindow(); }
});

cachedJSON('/api/weekly').then(d => {
  _weeklyCache[0] = d;
  renderWeekCharts(d);

  // Cumulative this vs last
  const c = d.cumulative;
  new Chart(document.getElementById('cumChart'), {
    type: 'bar',
    data: { labels: c.labels, datasets: c.datasets },
    options: stackedOpts('pts')
  });
  const delta = c.this_total - c.last_to_date;
  const sign = delta >= 0 ? '+' : '';
  const word = delta >= 0 ? 'ahead' : 'behind';
  document.getElementById('cumHead').innerHTML =
    `<span style="color:var(--text);font-weight:600;">${c.this_total}</span> pts ` +
    `<span style="color:${delta>=0?'#00e676':'#fd6c1d'};">${sign}${delta} ${word}</span>`;
  document.getElementById('cumSummary').textContent =
    `This week ${c.this_total} · last week to-date ${c.last_to_date} · last week full ${c.last_full}. ` +
    `Faded bars = last week's cumulative shadow.`;
});
</script>
</body>
</html>"""


@app.route("/auth/ga4")
def auth_ga4():
    """Run GA4 OAuth flow. Visit this URL in a browser to authenticate."""
    if not GA4_AVAILABLE:
        return "GA4 libraries not installed. Run: pip install google-analytics-data google-auth-oauthlib", 500
    if not GA4_OAUTH_KEYS.exists():
        return f"OAuth client keys not found at {GA4_OAUTH_KEYS}", 500
    flow = InstalledAppFlow.from_client_secrets_file(str(GA4_OAUTH_KEYS), GA4_SCOPES)
    creds = flow.run_local_server(port=0)
    GA4_TOKENS.write_text(creds.to_json())
    return "GA4 OAuth complete. Tokens saved. Pageviews should now load on the dashboard."


# ── /slice: one points/time chart, filter + group by project or source ────────

_SLICE_CACHE = {}
_SLICE_TTL = 120  # seconds
_TOGGL_LIVE_DAYS = 85  # v9 /me/time_entries reaches back ~90 days


def _slice_rows(days):
    """events.py rows for the trailing `days` days (both metrics), cached."""
    hit = _SLICE_CACHE.get(days)
    if hit and time.time() - hit[0] < _SLICE_TTL:
        return hit[1]
    end = date.today()
    start = end - timedelta(days=days - 1)
    day_list = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    col_project = {_points_col_letter(i): c["label"] for i, c in POINTS_COLS.items()}
    col_project.setdefault("Z", "n156")

    ledger = events.load_ledger(start, end, NEON_LEDGER_DIR)
    surfaces = events.SurfaceIndex(events.jmsource_rows())
    formula = events.FormulaWrites(ledger, surfaces)
    # Formula credits as events (lib/neon/effects); None off Ix → inference only.
    effects = events.load_effects(start - timedelta(days=40), end, surfaces, refresh=True)
    pts = [r for r in events.points_events(ledger, col_project, surfaces, formula, effects)
           if day_list[0] <= r["day"] <= day_list[-1]]
    labels = [c["label"] for c in POINTS_COLS.values()]
    pts += events.unattributed_points(pts, load_points_all(), labels, day_list,
                                      formula, col_project, effects)

    live_days = min(days, _TOGGL_LIVE_DAYS)
    entries = _fetch_toggl_entries(live_days, end=end)
    tm = events.time_events(
        entries, events.jmsource_index("time"), events.time_cutover(),
        lambda pid: PROJECT_ID_TO_CODE.get(pid, "no project") if pid else "no project",
        _tz())
    live_floor = (end - timedelta(days=live_days - 1)).isoformat()
    tm = [r for r in tm if live_floor <= r["day"] <= day_list[-1]]
    older = [d for d in day_list if d < live_floor]
    if older:
        daily, _ = load_toggl_daily_cache()
        tm += events.time_events_from_daily_cache(daily, older)

    rows = pts + tm
    _SLICE_CACHE[days] = (time.time(), rows)
    return rows


def _slice_colors():
    colors = {c["label"]: c["color"] for c in POINTS_COLS.values()}
    colors.update(PROJECT_COLORS)
    colors.update({events.S_STRAYLIGHT: "#00e676", events.S_IX: "#00b0ff",
                   events.S_COPILOT: "#aa00ff", events.S_IOS: "#ff9100",
                   events.S_AUTO: "#9e9e9e", events.S_UNKNOWN: "#424242",
                   "formula": "#9e9e9e", "unattributed": "#616161"})
    return colors


@app.route("/api/slice")
def api_slice():
    metric = request.args.get("metric", "points")
    grain = request.args.get("grain", "day")
    group_by = request.args.get("group_by", "project")
    try:
        days = max(1, min(int(request.args.get("days", 14)), 366))
    except ValueError:
        days = 14
    if metric not in ("points", "time") or grain not in ("day", "week", "month", "block") \
            or group_by not in ("project", "source", "tool"):
        return jsonify({"error": "bad metric, grain, or group_by"}), 400
    # start/end (ISO) = the main dash's current window, posted into the
    # embedded frame so the slice uses the same grain AND span as every other
    # card (2026-12-06, JM: "they should all be aligned"). Rows still load
    # trailing-from-today, so `days` reaches back to `start`.
    end = date.today()
    try:
        win_start = date.fromisoformat(request.args["start"])
        win_end = min(date.fromisoformat(request.args.get("end") or end.isoformat()), end)
    except (KeyError, ValueError):
        win_start = win_end = None
    if win_start and win_start <= win_end:
        days = max(1, min((end - win_start).days + 1, 400))
        start, end = end - timedelta(days=days - 1), win_end
    else:
        if grain == "block":
            days = min(days, 7)
        start = end - timedelta(days=days - 1)
    filters = {k: [v for v in request.args.get(k, "").split(",") if v]
               for k in ("project", "source")}
    rows = _slice_rows(days)
    out = events.query(rows, metric, start, end, grain, filters, group_by)
    out["count"] = events.query(rows, metric, start, end, grain, filters, group_by,
                                measure="count")
    out.update(metric=metric, grain=grain, group_by=group_by, days=days,
               start=start.isoformat(), end=end.isoformat(),
               dims=events.dimension_values(rows, metric), colors=_slice_colors(),
               unit="分" if metric == "points" else "min")
    return jsonify(out)


@app.route("/slice")
def slice_page():
    return render_template_string(SLICE_HTML, embed=request.args.get("embed") == "1")


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/weekly")
def api_weekly():
    offset = _parse_offset(request.args.get("offset"))
    if offset:
        return jsonify(_weekly_paged_cached(offset))
    return jsonify(_weekly_cached())


@app.route("/1s")
def weekly_page():
    return render_template_string(WEEKLY_HTML)


_POINT_DOMAINS = ["-1₦", "0₲", "i9", "m5", "个", "媒", "思", "hcb", "xk", "社"]


def _qual_months():
    """/2s: the monthly survey answers (lib/answers.py journal, JM 2026-12-06)
    beside each label-month's 分/d from the points cache, newest first. The
    journal is read directly; the SQLite index is caught up as a side effect
    for SQL consumers, and its failure never blanks the page."""
    import answers
    from neon import weeks as _weeks
    try:
        answers.catch_up()
    except Exception as e:  # noqa: BLE001
        print(f"[2s] answers index catch_up failed: {e}", file=sys.stderr)
    data = answers.latest("2s")
    try:
        cache = json.loads(_POINTS_CACHE_PATH.read_text()) if _POINTS_CACHE_PATH.exists() else {}
    except (OSError, ValueError):
        cache = {}
    months = []
    for period in sorted(data, reverse=True):
        y, m = int(period[:4]), int(period[5:7])
        per_day = None
        try:
            days = [(s + timedelta(days=i)).isoformat() for s in _weeks.label_month_sundays(y, m) for i in range(7)]
            have = [cache[d] for d in days if d in cache]
            if len(have) == len(days):
                per_day = round(sum(sum((row.get(k) or 0) for k in _POINT_DOMAINS) for row in have) / len(days))
        except Exception:  # noqa: BLE001
            per_day = None
        months.append({"period": period, "per_day": per_day, "answers": data[period]})
    answered = {q for m in data.values() for q in m}
    # Active questions get a column each; retired ones only if answered, and
    # retired images (the old pasted charts) share one "charts" column.
    qs = [{"key": k, "label": lbl, "type": t, "active": bool(active)}
          for k, lbl, t, active in answers.questions("2s") if active or k in answered]
    return {"questions": qs, "months": months}


@app.route("/2s/img/<name>")
def qual_img(name):
    """Only the 2s survey's own content-hashed pictures (immutable, so cached
    for a year). The converter rejects '/', the regex everything else."""
    import answers
    from flask import abort, send_from_directory
    if not answers.IMAGE_RE.match(name):
        abort(404)
    resp = send_from_directory(str(answers.VAULT / answers.ASSETS), name)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@app.route("/api/2s")
def api_2s():
    return jsonify(_qual_months())


@app.route("/2s")
def qual_page():
    return render_template_string(QUAL_HTML)


@app.route("/more")
def more():
    return render_template_string(MORE_HTML)


@app.route("/f695")
def f695():
    """Serve the m5x2 weekly-reports (f695) accountability grid — a static
    page rebuilt daily by cron on ix (see m5x2-weekly-reports/build.py)."""
    p = Path.home() / "i446-monorepo/tools/m5x2-weekly-reports/index.html"
    if not p.exists():
        return "f695 weekly-reports grid not found (cron builds it daily on ix)", 404
    return p.read_text()


def _f695_grades():
    """m5x2-weekly-reports/grades.py: JM's A-F review grades, stored in the f695 doc."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "f695_grades", Path.home() / "i446-monorepo/tools/m5x2-weekly-reports/grades.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@app.route("/f695/grades")
def f695_grades():
    g = _f695_grades()
    return jsonify(g.read_grades(g.DOC.read_text(encoding="utf-8")))


@app.route("/f695/grade", methods=["POST"])
def f695_grade():
    """Body: the picker's data-* fields + grade ("" clears). m5x2 → thread
    (+ who/topic/subject/date to link it first if needed); i9 → week, person."""
    d = request.get_json(force=True) or {}
    g = _f695_grades()
    link = None
    if d.get("kind") == "m5x2" and d.get("who"):
        link = {k: d.get(k, "") for k in ("thread", "who", "topic", "subject", "date")}
        link["sender"] = ""
    try:
        g.save(d.get("kind", ""), d.get("grade", ""), thread=d.get("thread", ""),
               week=d.get("week", ""), person=d.get("person", ""), link=link)
    except (KeyError, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/jmreads")
def jmreads_page():
    """Goodreads-style reading page: currently reading, the year's reading
    challenge, and a feed of JM's book updates (see jmreads.py)."""
    return jmreads.page(_SHARED_STYLE)


@app.route("/jmreads/cover/<key>")
def jmreads_cover(key):
    """Serve a book cover cached on disk by jmreads.fill_covers."""
    from flask import send_file, abort
    path = jmreads.cover_path(key)
    if not path:
        abort(404)
    head = path.read_bytes()[:4]
    mime = "image/png" if head.startswith(b"\x89PN") else "image/gif" if head.startswith(b"GIF") \
        else "image/webp" if head.startswith(b"RIF") else "image/jpeg"
    resp = send_file(path, mimetype=mime)
    resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


@app.route("/jmreads/review/<book_id>", methods=["POST"])
def jmreads_review(book_id):
    """'Write review' button: seed a heading (iw01 → the book's review file)
    in z_ibx/new-notes.md; `where` is the obsidian:// link that opens it."""
    ok, msg = jmreads.request_review(book_id)
    return jsonify({"ok": ok, "where": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)


@app.route("/jmreads/draft/<book_id>", methods=["POST"])
def jmreads_draft(book_id):
    """'Draft' button: append jotted thoughts to the book's review file as a
    dated blockquote (kept out of the feed; /bookreview picks it up later)."""
    text = (request.get_json(silent=True) or {}).get("text", "")
    ok, msg = jmreads.save_draft(book_id, text)
    return jsonify({"ok": ok, "error": None if ok else msg}), (200 if ok else 400)


@app.route("/jmreads/view/<book_id>")
def jmreads_view(book_id):
    """'View' button: the book's review text, read-only."""
    ok, res = jmreads.view_review(book_id)
    return jsonify({"ok": True, **res} if ok else {"ok": False, "error": res}), (200 if ok else 404)


@app.route("/jmreads/delete/<book_id>", methods=["POST"])
def jmreads_delete(book_id):
    """'Delete' button: remove the book's review file from the vault."""
    ok, msg = jmreads.delete_record(book_id)
    return jsonify({"ok": ok, "error": None if ok else msg}), (200 if ok else 400)


@app.route("/jmreads/vote", methods=["POST"])
def jmreads_vote():
    """Desktop thumbs on a brief item (2026-12-07). Same ledger and item keys
    as the phone (vault-mobile /brief/feedback); tomorrow's Techmeme brief
    reads them to pick its stories.

    A thumbs-up also asks for the item's AI report (2027-01-02, JM: "what
    should I know / learn based on this story?"). story_report.request only
    marks it pending and starts a detached writer, after the vote is in the
    ledger; whatever it does, the vote's own reply is unchanged. `report` is
    "pending", "done", or None when none is on the way."""
    import jmreads_stories
    j = request.get_json(silent=True) or {}
    story, key = str(j.get("story") or ""), str(j.get("key") or "")
    code, err = jmreads_stories.jm_votes.record(story, key, j.get("vote"), "desktop")
    report = None
    if code == 200:
        if j.get("vote") == 1:
            try:
                state = jmreads_stories.story_report.request(story, key)
                report = state if state in ("pending", "done") else None
            except Exception:
                report = None
        jmreads.invalidate()
    return jsonify({"ok": code == 200, "error": err or None, "report": report}), code


@app.route("/jmreads/report")
def jmreads_report():
    """The AI report on one brief item: {status: pending|done|failed|none,
    text}. The page polls this after a thumbs-up until the writer is done;
    a finished report drops the /api/reads cache so a reload carries it."""
    import jmreads_stories
    rep = jmreads_stories.story_report.get(request.args.get("story", ""), request.args.get("key", ""))
    if rep and rep["status"] in ("done", "failed"):
        jmreads.invalidate()
    resp = jsonify(rep or {"status": "none", "text": ""})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/jmreads/anki/<cmd>", methods=["POST"])
def jmreads_anki(cmd):
    """Anki review session on /jmreads (2026-12-17): session hands out ten due
    cards, answer grades one, finish syncs to AnkiWeb. POST only: every one of
    them writes (session syncs and records what it handed out)."""
    j = request.get_json(silent=True) or {}
    if cmd == "session":
        ok, out = jmreads.anki("session", "10")
    elif cmd == "answer":
        cid, grade, ms = str(j.get("id") or ""), j.get("grade"), j.get("ms")
        if not cid.isdigit() or isinstance(grade, bool) or grade not in (1, 2, 3, 4):
            return jsonify({"ok": False, "why": "need id and grade 1-4"}), 400
        ms = int(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0 else 0
        ok, out = jmreads.anki("answer", cid, str(grade), str(ms))
    elif cmd == "finish":
        ok, out = jmreads.anki("finish")
    else:
        return jsonify({"error": "unknown command"}), 404
    return jsonify(out), (200 if ok else 502)


@app.route("/api/reads")
def api_reads():
    return jsonify(jmreads.data(force=request.args.get("fresh") == "1"))


# ── Cache warmer (2026-10-25, "precache it so it loads basically instantly") ──
# Every payload the page fetches on load is rebuilt here before its TTL runs
# out, so a page load always hits a warm cache instead of waiting 1-3 s for a
# cold build: today's points every 60s, the rest (main data, the default
# per-block chart, the weekly table) every 120s, under their 300s TTLs.
# ── /review + one event view (facts) ──────────────────────────────────────────
# Retrospective page (2026-12-06, JM: "What did I do, what did I accomplish?").
# Every section reads the `facts` table (facts.py) the loader below fills from
# the slice rows, Todoist completions and the task <-> entry links.

import facts as facts_db  # noqa: E402
import review  # noqa: E402
import review_html  # noqa: E402

# Outside the repo: the tree is Syncthing-mirrored and autopushed, and this
# cache runs to megabytes over a quarter.
_COMPLETIONS_CACHE_PATH = Path.home() / ".cache" / "jm-dash" / "completions-cache.json"
_COMPLETIONS_LOCK = threading.Lock()
_COMPLETIONS_TAIL = 2  # today + yesterday are refetched; older days are history


def _fetch_completions_day(day, token):
    """One local day's Todoist completions, every page (next_cursor), as
    [{id, task_id, content, project, completed_at, day}], or None on failure."""
    tz = _tz()
    since = datetime.combine(day, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    until = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    base = (f"https://api.todoist.com/api/v1/tasks/completed?since={since:%Y-%m-%dT%H:%M:%SZ}"
            f"&until={until:%Y-%m-%dT%H:%M:%SZ}&limit=200")
    url, out = base, []
    for _ in range(20):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except Exception:
            return None
        projects = data.get("projects") or {}
        for it in data.get("items", []):
            try:
                loc = datetime.fromisoformat(it["completed_at"].replace("Z", "+00:00")).astimezone(tz)
            except (KeyError, ValueError, AttributeError):
                continue
            out.append({"id": it.get("id"), "task_id": it.get("task_id") or it.get("id"),
                        "content": it.get("content", ""),
                        "project": (projects.get(it.get("project_id")) or {}).get("name", ""),
                        "completed_at": loc.isoformat(timespec="seconds"),
                        "day": loc.date().isoformat()})
        nxt = data.get("next_cursor")
        if not nxt:
            break
        url = f"{base}&cursor={nxt}"
    return out


def load_completions(start, end):
    """Completions on the local days [start, end] (dates), read-only against
    Todoist, cached on disk per day; the last _COMPLETIONS_TAIL days are
    always refetched."""
    today = date.today()
    days = [start + timedelta(days=i) for i in range((min(end, today) - start).days + 1)]
    with _COMPLETIONS_LOCK:
        try:
            cache = json.loads(_COMPLETIONS_CACHE_PATH.read_text())
        except Exception:
            cache = {}
        tail = today - timedelta(days=_COMPLETIONS_TAIL - 1)
        todo = [d for d in days if d >= tail or d.isoformat() not in cache]
        if todo:
            try:
                token = (Path.home() / ".config/todoist/token").read_text().strip()
            except OSError:
                token = ""
            if token:
                with ThreadPoolExecutor(max_workers=8) as ex:
                    for d, items in zip(todo, ex.map(lambda d: _fetch_completions_day(d, token), todo)):
                        if items is not None:
                            cache[d.isoformat()] = items
                try:
                    _COMPLETIONS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    _COMPLETIONS_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False))
                except Exception:
                    pass
    return [it for d in days for it in cache.get(d.isoformat(), [])]


def _entry_task_links():
    """{Toggl entry id: Todoist task id}: lib/task_entries (newest link
    wins), else the entry-credits link rows. {} when neither is readable."""
    out = {}
    events_dir = Path.home() / "vault" / "z_meta" / "events"
    for p in sorted(events_dir.glob("entry-credits.*.jsonl")):
        try:
            lines = p.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") == "link" and r.get("id") and r.get("credit"):
                out[str(r["id"])] = str(r["credit"]).split("@")[0]
    try:
        import task_entries  # lib/task_entries.py (data architecture item 1)
        for r in task_entries.load():
            if r.get("entry") and r.get("task"):
                out[str(r["entry"])] = str(r["task"])
    except Exception:
        pass
    return out


def _ledger_task_names(start, end):
    """{task id: name} from the Neon write log's `src` ("did <name>")."""
    out = {}
    for e in events.load_ledger(start, end, NEON_LEDGER_DIR):
        tid = events._task_of(e)
        src = str(e.get("src") or "")
        if tid and src:
            out[tid] = re.sub(r"^(did|did-fast|janus|dtd)\s+", "", src).strip()
    return out


def _name_causes(rows):
    """Name formula credits after the write that caused them: the neon.db
    `events` row whose hash is the credit's cause (read-only; e.g. "push
    (0n!X)"). Rows whose cause is unknown keep no name."""
    want = sorted({f["cause"] for f in rows})
    if not want:
        return
    try:
        import sqlite3
        c = sqlite3.connect(f"file:{facts_db._db_path()}?mode=ro", uri=True, timeout=2)
        try:
            found = {}
            for i in range(0, len(want), 500):
                chunk = want[i:i + 500]
                q = f"SELECT hash, src, sheet, col FROM events WHERE hash IN ({','.join('?' * len(chunk))})"
                for h, src, sheet, col in c.execute(q, chunk):
                    name = re.sub(r"^did\s+", "", src or "?")
                    found[h] = f"{name} ({sheet}!{col})"
        finally:
            c.close()
    except Exception:
        return
    for f in rows:
        f["name"] = found.get(f["cause"])


def _facts_loader(lo, hi):
    """Fact dicts for the local days [lo, hi] (ISO strings): the same points
    and time rows the slice chart sums (_slice_rows: live Toggl for the last
    _TOGGL_LIVE_DAYS days, the daily cache beyond), plus Todoist completions,
    joined to task names and task <-> entry links."""
    lo_d, hi_d = date.fromisoformat(lo), date.fromisoformat(hi)
    end = date.today()
    days = max(1, (end - lo_d).days + 1)
    had = days in _SLICE_CACHE
    rows = _slice_rows(days)
    if not had and days > 120:
        _SLICE_CACHE.pop(days, None)   # one-off deep window: don't pin it
    comps = load_completions(lo_d, hi_d)
    names = {str(c["task_id"]): c["content"] for c in comps}
    try:
        names.update({k: v for k, v in _ledger_task_names(lo_d, hi_d).items() if k not in names})
    except Exception:
        pass
    out = []
    for r in rows:
        if r["metric"] != "points" or not (lo <= r["day"] <= hi):
            continue
        out.append({"day": r["day"], "kind": "points", "ts": r["ts"], "task": r.get("task"),
                    "name": names.get(r.get("task") or ""), "project": r["project"],
                    "surface": r["source"], "via": r.get("via") or None, "minutes": None,
                    "fen": r["value"], "ref": None, "cause": r.get("cause"), "count": r.get("count", 1)})
    _name_causes([f for f in out if f["cause"] and not f["name"]])
    # Time: one entry at a time through events.time_events so each fact keeps
    # its entry id and description (the slice rows drop both).
    live_days = min(days, _TOGGL_LIVE_DAYS)
    live_floor = (end - timedelta(days=live_days - 1)).isoformat()
    links = _entry_task_links()
    idx, cut = events.jmsource_index("time"), events.time_cutover()
    proj = lambda pid: PROJECT_ID_TO_CODE.get(pid, "no project") if pid else "no project"  # noqa: E731
    tz = _tz()
    if hi >= live_floor:
        for e in _fetch_toggl_entries(live_days, end=end):
            for r in events.time_events([e], idx, cut, proj, tz):
                if max(lo, live_floor) <= r["day"] <= hi:
                    eid = str(e.get("id"))
                    out.append({"day": r["day"], "kind": "time", "ts": r["ts"], "task": links.get(eid),
                                "name": e.get("description") or "", "project": r["project"],
                                "surface": r["source"], "via": r.get("via") or None,
                                "minutes": r["value"], "fen": None, "ref": eid, "cause": None, "count": 1})
    older = [d for d in review.days_between(lo, hi) if d < live_floor]
    if older:
        daily, _ = load_toggl_daily_cache()
        for r in events.time_events_from_daily_cache(daily, older):
            out.append({"day": r["day"], "kind": "time", "ts": None, "task": None, "name": None,
                        "project": r["project"], "surface": r["source"], "via": None,
                        "minutes": r["value"], "fen": None, "ref": None, "cause": None, "count": 0})
    for c in comps:
        out.append({"day": c["day"], "kind": "completion", "ts": c["completed_at"],
                    "task": str(c["task_id"]), "name": c["content"], "project": c.get("project"),
                    "surface": None, "via": None, "minutes": None, "fen": None,
                    "ref": c.get("id"), "cause": None, "count": 1})
    return out


def load_facts(start, end, kinds=None):
    """Facts dated [start, end] (ISO), through the neon.db cache."""
    today = date.today().isoformat()
    if start > today:
        return []
    rows, _info = facts_db.ensure(start, min(end, today), _facts_loader, today=today, kinds=kinds)
    return rows


def _review_balances(w):
    """[{label, delta}] for each 2026 Cache row computable from daily values,
    plus notes for the ones that are not."""
    start, last = w["start"], w["last"]
    today = date.today().isoformat()
    y0 = date(date.fromisoformat(start).year, 1, 1)
    year = [y0 + timedelta(days=i) for i in range((date.fromisoformat(last) - y0).days + 1)]
    cards = review.ZERO_N_BALANCES + [c for c in TARGET_CACHE_CARDS if "sheet" in c]
    out, notes = [], []
    rows = _neon_book_reads().date_rows("0n", year, sorted({c["col"] for c in cards})) or {}
    if not rows:
        notes.append("Neon book unavailable: 0n balances skipped.")
    for c in cards:
        if rows:
            d = review.balance_delta({k: v.get(c["col"]) for k, v in rows.items()}, c, start, last, today)
            out.append({"label": c["label"], "delta": d})
    pts = load_points_all()
    for c in TARGET_CACHE_CARDS:
        if "points" in c:
            vals = {d.isoformat(): (pts.get(d.isoformat()) or {}).get(c["points"]) for d in year}
            out.append({"label": c["label"], "delta": review.balance_delta(vals, c, start, last, today)})
    colors = {c["label"]: c.get("color") for c in CACHE_CARDS + TARGET_CACHE_CARDS}
    for r in out:
        r["color"] = colors.get(r["label"])
    notes.append("hcb:io (hcbi X388) skipped: it sums four hcbi formula blocks with no daily series to diff.")
    return out, notes


def _review_slipped(w, goal_rows):
    out = {"deferred": review.repeat_deferrals(review.read_defer_rows(), w["start"], w["end"])}
    days = review.days_between(w["start"], w["last"])
    nbr = _neon_book_reads()
    try:
        names, _ = nbr.row("0n", 1, review.HABIT_COLS)
        worth, _ = nbr.row("0n", 2, review.HABIT_COLS)
        first = date.fromisoformat(w["start"]) - timedelta(days=review.ACTIVE_LOOKBACK)
        span = [first + timedelta(days=i) for i in range((date.fromisoformat(w["last"]) - first).days + 1)]
        rows = nbr.date_rows("0n", span, review.HABIT_COLS) or {}
        out["habits"] = review.missed_habits(rows, names or {}, worth or {}, days, date.today().isoformat())
    except Exception as e:  # noqa: BLE001
        out["habits"], out["habits_error"] = [], f"{type(e).__name__}: {e}"
    out["idle_goals"] = [g for g in goal_rows if not g["tasks"] and not review.is_points_goal(g["text"])
                         and not (g.get("verdict") or "").startswith("✅")]
    return out


def _review_words(w):
    days = review.days_between(w["start"], w["last"])
    try:
        rows = _neon_book_reads().date_rows("0s897", [date.fromisoformat(d) for d in days],
                                            ["E", "G", "H", "I"]) or {}
    except Exception:
        rows = {}
    return {"zero_s": review.zero_s(rows),
            "journal": review.journal_entries(w["start"], w["end"]),
            "meetings": review.meetings(w["start"], w["end"]),
            "reviews": review.review_docs(w["start"], w["end"])}


def _build_review(period, offset, start=None, end=None):
    today = date.today()
    w = review.window(period, offset, today, start, end)
    out = {"window": w, "notes": []}
    cur = load_facts(w["start"], w["end"])
    prev = load_facts(w["prev_start"], w["prev_end"], kinds=("points", "time"))
    comps = [{"task_id": f["task"], "id": f["ref"], "content": f["name"], "project": f["project"],
              "day": f["day"]} for f in cur if f["kind"] == "completion"]
    try:
        goals = review.goals_for(w["start"], w["end"])
    except Exception as e:  # noqa: BLE001
        goals = []
        out["notes"].append(f"goals unreadable: {e}")
    out["accomplished"] = review.accomplished(comps, cur, goals)
    out["goals"] = review.goal_status(goals, out["accomplished"])
    out["time"] = review.time_delta(cur, prev, w)
    out["returns"] = review.returns(cur, prev, w)
    for key, fn in (("balances", lambda: _review_balances(w)),
                    ("slipped", lambda: _review_slipped(w, out["goals"])),
                    ("words", lambda: _review_words(w))):
        try:
            v = fn()
        except Exception as e:  # noqa: BLE001 (one section failing must not blank the page)
            v = None
            out["notes"].append(f"{key}: {type(e).__name__}: {e}")
        if key == "balances" and v is not None:
            out["balances"], notes = v
            out["notes"] += notes
        else:
            out[key] = v
    out["fen"] = round(sum(f["fen"] or 0 for f in cur if f["kind"] == "points"))
    out["minutes"] = round(sum(f["minutes"] or 0 for f in cur if f["kind"] == "time"))
    out["colors"] = _slice_colors()
    return out


_REVIEW_CACHE: dict = {}
_REVIEW_TTL = 120.0


@app.route("/api/review")
def api_review():
    period = request.args.get("period", "week")
    if period not in review.PERIODS:
        return jsonify({"error": f"period must be one of {', '.join(review.PERIODS)}"}), 400
    offset = _parse_offset(request.args.get("offset"))
    try:
        start = date.fromisoformat(request.args["start"]) if request.args.get("start") else None
        end = date.fromisoformat(request.args["end"]) if request.args.get("end") else None
    except ValueError:
        return jsonify({"error": "start/end must be YYYY-MM-DD"}), 400
    key = (period, offset, start, end)
    hit = _REVIEW_CACHE.get(key)
    if hit and time.time() - hit[0] < _REVIEW_TTL and request.args.get("fresh") != "1":
        return jsonify(hit[1])
    payload = _build_review(period, offset, start, end)
    _REVIEW_CACHE[key] = (time.time(), payload)
    return jsonify(payload)


@app.route("/review")
def review_page():
    return review_html.page(_SHARED_STYLE, _SHARED_JS_HEAD)


def _bucket_span(grain, bucket):
    """[first, last] ISO days a slice bucket covers."""
    d0 = date.fromisoformat(bucket[:10])
    if grain == "week":
        return d0.isoformat(), (d0 + timedelta(days=6)).isoformat()
    if grain == "month":
        return d0.isoformat(), (_add_month(d0) - timedelta(days=1)).isoformat()
    return d0.isoformat(), d0.isoformat()


@app.route("/api/slice/detail")
def api_slice_detail():
    """The events behind one bar segment (or one /review row): facts for the
    metric, bucket and group value, with task names. `task=` lists one
    task's facts instead."""
    metric = request.args.get("metric", "points")
    grain = request.args.get("grain", "day")
    group_by = request.args.get("group_by", "project")
    bucket = request.args.get("bucket", "")
    if metric not in ("points", "time", "completion") or grain not in ("day", "week", "month", "block") \
            or group_by not in ("project", "source", "tool"):
        return jsonify({"error": "bad metric, grain, or group_by"}), 400
    try:
        lo, hi = _bucket_span(grain, bucket) if bucket else (None, None)
        s, e = request.args.get("start"), request.args.get("end")
        if s:
            date.fromisoformat(s)
            lo = max(lo, s) if lo else s
        if e:
            date.fromisoformat(e)
            hi = min(hi, e) if hi else e
    except ValueError:
        return jsonify({"error": "bad bucket/start/end"}), 400
    if not lo or not hi:
        return jsonify({"error": "need bucket or start+end"}), 400
    task = request.args.get("task")
    rows = load_facts(lo, hi)
    if task:
        rows = [f for f in rows if f.get("task") == task]
    elif metric == "completion":
        rows = [f for f in rows if f["kind"] == "completion"]
    else:
        filters = {k: [v for v in request.args.get(k, "").split(",") if v] for k in ("project", "source")}
        rows = review.detail(rows, metric, grain, bucket, group_by, request.args.get("key"),
                             filters, events.bucket_of)
    out = [{"day": f["day"], "ts": f.get("ts"), "kind": f["kind"],
            "name": review.clean_name(f.get("name") or "") or None, "task": f.get("task"),
            "via": f.get("via"), "surface": f.get("surface"), "project": f.get("project"),
            "value": round(f["fen"] if f["kind"] == "points" else (f["minutes"] or 0), 1)
            if f["kind"] != "completion" else None,
            "cause": f.get("cause"), "ref": f.get("ref")} for f in rows]
    total = round(sum(r["value"] or 0 for r in out if r["kind"] == metric), 1)
    return jsonify({"rows": out[:500], "n": len(out), "total": total, "start": lo, "end": hi,
                    "unit": "分" if metric == "points" else ("min" if metric == "time" else "")})


# System health: task_coverage.measure() reads 7 days of slice rows plus a
# Toggl fetch; seconds of work, so it runs in the background and is served
# from memory for _COVERAGE_TTL.
_COVERAGE = {"ts": 0.0, "payload": None, "running": False}
_COVERAGE_TTL = 1800.0
_COVERAGE_LOCK = threading.Lock()


def _coverage_refresh():
    try:
        sys.modules.setdefault("dashboard", sys.modules[__name__])  # task_coverage imports us by name
        import task_coverage
        payload = task_coverage.measure()
        _COVERAGE.update(ts=time.time(), payload=payload)
    except Exception as e:  # noqa: BLE001
        print(f"coverage: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    finally:
        _COVERAGE["running"] = False


@app.route("/api/coverage")
def api_coverage():
    with _COVERAGE_LOCK:
        stale = time.time() - _COVERAGE["ts"] > _COVERAGE_TTL
        if stale and not _COVERAGE["running"]:
            _COVERAGE["running"] = True
            threading.Thread(target=_coverage_refresh, name="coverage", daemon=True).start()
    if _COVERAGE["payload"] is None:
        return jsonify({"pending": True})
    return jsonify({**_COVERAGE["payload"], "age_s": round(time.time() - _COVERAGE["ts"])})


WARM_POINTS_EVERY = 60.0
WARM_DATA_EVERY = 120.0


def _warm_once(data: bool = True) -> None:
    try:
        _POINTS_TODAY_CACHE["payload"], _POINTS_TODAY_CACHE["ts"] = _build_points_today(), time.time()
    except Exception as e:  # noqa: BLE001 (a warmer failure must never take the server down)
        print(f"[warm] points-today: {e}", flush=True)
    if not data:
        return
    for name, build, store in (
        ("data", _build_api_data, lambda v: _API_DATA_CACHE.update(payload=v, ts=time.time())),
        ("weekly", _build_weekly_data, lambda v: _WEEKLY_CACHE.update(payload=v, ts=time.time())),
        ("block chart", lambda: _build_granular_chart_data("block", offset=0),
         lambda v: _GRANULAR_CACHE.__setitem__(("block", 0), {"payload": v, "ts": time.time()})),
    ):
        try:
            store(build())
        except Exception as e:  # noqa: BLE001
            print(f"[warm] {name}: {e}", flush=True)


def _warm_loop() -> None:
    last_data = 0.0
    while True:
        due = time.time() - last_data >= WARM_DATA_EVERY
        _warm_once(data=due)
        if due:
            last_data = time.time()
        time.sleep(WARM_POINTS_EVERY)


def start_warmer() -> threading.Thread:
    t = threading.Thread(target=_warm_loop, name="cache-warmer", daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    start_warmer()
    app.run(host="0.0.0.0", port=5558, debug=False)
