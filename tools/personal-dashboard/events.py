"""JM Dash data layer: points and time as one long-format event table.

Every row is {metric, ts, day, project, source, via, value}:
  metric   "points" (Neon 0分 point columns) or "time" (Toggl minutes)
  ts       local ISO timestamp, or None when only the day is known
  day      YYYY-MM-DD
  project  0分 column label (i9, m5, 个, ...) for points; Toggl code for time
  source   the surface JM worked through (SURFACES below), derived at read
           time from lib/jmsource's per-host log, so history re-derives
  via      the specific tool (did-fast, janus, formula, ...), or "" when unknown

query() then filters, groups by project or source, and buckets by
day / week / month / 2-hour block, so one chart can slice either metric by
either dimension. Pure functions over plain inputs, so the attribution rules
are testable without Excel, Toggl, or the ledger on disk.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))

LEDGER_DIR = os.path.expanduser("~/vault/g245/neon-ledger")
POINTS_SHEET = "0分"
UNATTRIBUTED_VIA = "unattributed"

BRANCHES = [("卯", 4), ("辰", 6), ("巳", 8), ("午", 10), ("未", 12),
            ("申", 14), ("酉", 16), ("戌", 18), ("亥", 20)]

# ── Surfaces (2026-12-06, JM: "CLI (Straylight), CLI (Ix), Copilot
# (Straylight), and iOS for now") ───────────────────────────────────────────
S_STRAYLIGHT = "CLI (Straylight)"
S_IX = "CLI (Ix)"
S_COPILOT = "Copilot (Straylight)"
S_IOS = "iOS"
S_AUTO = "auto"        # daemons, and formula credits no human write explains
S_UNKNOWN = "unknown"  # nothing to match: before the log, or an untagged writer
SURFACES = (S_STRAYLIGHT, S_IX, S_COPILOT, S_IOS, S_AUTO, S_UNKNOWN)

AUTO_VIAS = {"build-order-daemon", "push_auto", "hcbio_c", "plan", "plan2", "snapshot"}
IOS_VIAS = {"janus-mobile", "dtd-web", "wakeup", "wakeup_server"}
# Until dtd.py tagged its children dtd-web and push_auto tagged its did-fast
# run (2026-12-06), both logged as bare did-fast on Ix with no ssh and no tty.
# Before that moment the hour separates them: push_auto fires 04:15-06:59,
# the phone the rest of the day. After it, an untagged one is a daemon.
VIA_TAG_CUTOVER = "2026-12-06T07:30:00"
_PHONE_VIAS = {"did-fast", "quick-close", "defer-fast"}
_MATCH_WINDOW_S = 300  # did-fast logs at start, then writes; batches run long
_CLAUDE_WINDOW_S = 900  # a skill's writes trail the prompt that started it


def _naive_local(r: dict) -> str | None:
    """A source-log row's time on this host's wall clock, naive ISO: the
    same clock excel-http stamps ledger rows with. Derived from the UTC `ts`,
    not `local` (which follows /travel's active zone)."""
    ts = r.get("ts")
    if ts:
        try:
            return datetime.fromisoformat(ts).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        except ValueError:
            pass
    loc = r.get("local") or ""
    return loc[:19] or None


def surface_of(r: dict) -> str:
    """A jmsource log row → surface."""
    via, src = r.get("via") or "", r.get("source") or ""
    if via in AUTO_VIAS:
        return S_AUTO
    if via in IOS_VIAS or src in ("1p-app", "ios"):
        return S_IOS
    if src == "copilot" or r.get("copilot"):
        return S_COPILOT
    host = (r.get("host") or "").lower()
    if host == "ix":
        if r.get("claude") or r.get("ssh_from") or r.get("tty") or via not in _PHONE_VIAS:
            return S_IX
        t = _naive_local(r) or ""
        if t and t < VIA_TAG_CUTOVER:
            return S_AUTO if "04" <= t[11:13] <= "06" else S_IOS
        return S_AUTO
    if host.startswith(("straylight", "stb01f0205")):
        return S_STRAYLIGHT
    return S_UNKNOWN


class SurfaceIndex:
    """Source-log rows by via, for matching ledger writes (which carry via
    but no host) to the surface that made them."""

    def __init__(self, log_rows: list[dict]):
        by_via = defaultdict(list)
        for r in log_rows:
            if r.get("ok", True) is False:
                continue
            t = _naive_local(r)
            if t:
                by_via[r.get("via") or ""].append((t, surface_of(r)))
        self._rows = {v: sorted(l) for v, l in by_via.items()}
        self._keys = {v: [t for t, _ in l] for v, l in self._rows.items()}

    def match(self, via: str, ts: str | None, window: float = _MATCH_WINDOW_S) -> str | None:
        """Surface of the latest `via` log row at or shortly before `ts`."""
        keys = self._keys.get(via)
        if not keys or not ts:
            return None
        i = bisect.bisect_right(keys, ts[:19]) - 1
        if i < 0:
            return None
        t, surface = self._rows[via][i]
        try:
            gap = (datetime.fromisoformat(ts[:19]) - datetime.fromisoformat(t)).total_seconds()
        except ValueError:
            return None
        return surface if gap <= window else None


def _task_of(e: dict) -> str | None:
    """Todoist task id of a ledger write: its own `task` field (2026-12-06+),
    else the one did-fast's idem key embeds ("0fen:<tid>@M/D:col")."""
    if e.get("task"):
        return str(e["task"])
    k = str(e.get("idem") or "")
    m = re.match(r"[^:]+:([^@:]+)@", k)
    return m.group(1) if m else None


def _write_surface(e: dict, index: SurfaceIndex | None) -> tuple[str, str]:
    """A ledger write → (surface, via). Since 2026-12-06 writes journal their
    own host/ssh_from/tty/claude (lib/jmsource.write_context): read those
    directly; older writes are matched against the source log."""
    via = e.get("via") or (str(e.get("src") or "").split(" ")[0])
    if e.get("host"):
        return surface_of({**e, "via": via}), via
    if via in AUTO_VIAS:
        return S_AUTO, via
    if via in IOS_VIAS or e.get("source") in ("1p-app", "ios"):
        return S_IOS, via
    m = None
    if index:
        # Own log row first; else the Claude session that ran it. did-fast
        # and the /0n, /1n backfills skip jmsource under CLAUDECODE, but the
        # session logs every prompt with its host.
        m = index.match(via, e.get("ts")) or index.match("claude", e.get("ts"), _CLAUDE_WINDOW_S)
    return (m or S_UNKNOWN), via


class FormulaWrites:
    """Writes to the sheets 0分's formula cells read (0n, hcbi, 1n+, ...).
    A did-fast habit mark lands in 0n and moves a 0分 cell by recalculation,
    with no 0分 ledger row: these are what explain that movement."""

    def __init__(self, entries: list[dict], index: SurfaceIndex | None):
        self._rows = []
        self.col_sheets: dict[str, set] = {}  # 0分 col → sheets its formula reads
        for e in entries:
            if e.get("sheet") == POINTS_SHEET:
                refs = _formula_sheets(e.get("after") or e.get("before"))
                if refs:
                    self.col_sheets[e.get("col")] = refs
                continue
            if e.get("kind") not in ("write", "append"):
                continue
            surface, _ = _write_surface(e, index)
            self._rows.append((e.get("ts") or "", _entry_day(e, {}), e.get("sheet"), surface))
        self._rows.sort()
        self._keys = [t for t, _, _, _ in self._rows]

    def shares(self, day: str, after: str | None = None, until: str | None = None,
               sheets: set | None = None) -> dict[str, float]:
        """{surface: share} over writes for `day` in (after, until], limited
        to `sheets` when given; {} if none."""
        lo = bisect.bisect_right(self._keys, after) if after else 0
        hi = bisect.bisect_right(self._keys, until) if until else len(self._keys)
        c = Counter(s for _, d, sh, s in self._rows[lo:hi]
                    if d == day and (not sheets or sh in sheets))
        n = sum(c.values())
        return {s: k / n for s, k in c.items()} if n else {}


_SHEET_REF = re.compile(r"'([^']+)'!|\b([A-Za-z_]\w*)!")


def _formula_sheets(f) -> set:
    """Sheet names a formula references: ='0n'!BK306 + hcbi!X3 → {0n, hcbi}."""
    if not isinstance(f, str) or not f.startswith("="):
        return set()
    return {a or b for a, b in _SHEET_REF.findall(f)}


def _split(value: float, shares: dict[str, float], fallback: str) -> list[tuple[str, float]]:
    if not shares:
        return [(fallback, value)]
    return [(s, value * w) for s, w in sorted(shares.items())]


class Effects:
    """Formula credits as events (lib/neon/effects, 2026-12-06): for each
    Neon write, the change it caused to each 0分 point cell, from the book's
    replay. A 0分 gap is handed to the writes that caused it; only the part
    no effect explains falls back to the FormulaWrites split. Each effect is
    used once (`take` in points_events, then `rest` in unattributed_points).
    Direct effects (a 0分 write's own delta) and drift (edits the log never
    saw) are not used: the first are already ledger rows, the second have no
    write to blame."""

    def __init__(self, effects: list[dict], index: SurfaceIndex | None = None):
        self.index = index
        self._rows = [f for f in effects if not f.get("direct") and f.get("kind") != "drift"]
        self._cell = defaultdict(list)
        self._day = defaultdict(list)
        for i, f in enumerate(self._rows):
            self._cell[(f["cell_col"], int(f["cell_row"]))].append((f["ts"], i))
            self._day[f["day"]].append(i)
        for v in self._cell.values():
            v.sort()
        self._used: set[int] = set()

    def __len__(self):
        return len(self._rows)

    def take(self, col: str, row: int, after: str | None, until: str | None) -> list[dict]:
        """Unused effects on 0分 (col, row) with ts in (after, until]."""
        out = []
        for t, i in self._cell.get((col, row), ()):
            if (after and t <= after) or (until and t > until) or i in self._used:
                continue
            self._used.add(i)
            out.append(self._rows[i])
        return out

    def rest(self, day: str, cols: set) -> list[dict]:
        """Unused effects on `day`'s 0分 row in `cols`."""
        out = []
        for i in self._day.get(day, ()):
            if i not in self._used and self._rows[i]["cell_col"] in cols:
                self._used.add(i)
                out.append(self._rows[i])
        return out

    def row(self, f: dict, day: str, project: str, count: int = 1) -> dict:
        surface, _ = _write_surface(f, self.index)
        return _row("points", f["ts"], day, project, surface, "formula", f["delta"],
                    count=count, task=_task_of(f), cause=f.get("hash"))


def load_effects(first_day: date, last_day: date, index: SurfaceIndex | None = None,
                 refresh: bool = False) -> Effects | None:
    """Effects for 0分 rows dated [first_day, last_day], or None when there is
    no store on this host (the caller falls back to FormulaWrites alone).
    `refresh` first judges any writes journaled since the last build."""
    try:
        from neon import effects as neon_effects
        if refresh:
            neon_effects.build()
        if not neon_effects.status().get("ok"):
            return None
        return Effects(neon_effects.load_effects(first_day, last_day), index)
    except Exception:
        return None


_NUM_APPEND = re.compile(r"^\s*([+-])\s*(\d+(?:\.\d+)?)\s*$")


def _f(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s == "":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None


def _row(metric, ts, day, project, source, via, value, count=1, task=None, cause=None):
    """`count` is 1 for a real event, 0 for synthetic remainder rows.
    `task` is the Todoist task id the event hangs off, when journaled.
    `cause` is the ledger line hash of the write a formula credit came
    from (an effect), None when inferred."""
    return {"metric": metric, "ts": ts, "day": day, "project": project,
            "source": source, "via": via, "value": value, "count": count, "task": task,
            "cause": cause}


def source_label(r: dict) -> str:
    """Source as shown and filtered (one of SURFACES)."""
    return r["source"]


_DIM = {"project": lambda r: r["project"], "source": source_label,
        "tool": lambda r: r.get("via") or "?"}


# ── Points: Neon write ledger ─────────────────────────────────────────────────

def load_ledger(first_day: date, last_day: date, ledger_dir: str = LEDGER_DIR) -> list[dict]:
    """Ledger entries for the months covering [first_day - 1 month, last_day],
    in file (= time) order. The extra leading month seeds each cell's previous
    value so the first in-window delta is right."""
    months = []
    cur = date(first_day.year, first_day.month, 1) - timedelta(days=1)
    cur = date(cur.year, cur.month, 1)
    while cur <= last_day:
        months.append(cur.strftime("%Y-%m"))
        cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    out = []
    for m in months:
        try:
            with open(os.path.join(ledger_dir, m + ".jsonl"), encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue  # torn tail from a live append
        except FileNotFoundError:
            continue
    return out


def _entry_day(e: dict, row_days: dict) -> str:
    """The 0分 row's own date (the day the points count toward), not the
    write time: a 00:30 write to yesterday's row is yesterday's points."""
    ts = e.get("ts") or ""
    year = int(ts[:4]) if ts[:4].isdigit() else date.today().year
    d = e.get("date")
    if d and re.fullmatch(r"\d{1,2}/\d{1,2}", str(d)):
        m, dd = (int(x) for x in str(d).split("/"))
        try:
            return date(year, m, dd).isoformat()
        except ValueError:
            pass
    if e.get("row") in row_days:
        return row_days[e["row"]]
    return ts[:10]


def points_events(entries: list[dict], col_project: dict[str, str],
                  index: SurfaceIndex | None = None,
                  formula: FormulaWrites | None = None,
                  effects: Effects | None = None) -> list[dict]:
    """Ledger entries → points rows, one per attributable delta.

    A cell is (sheet, col, row): ritual -1n writes are row-addressed (date
    null) and did-fast writes date-addressed, but both carry the row.

      baseline        no points; just sets the cell's starting value
      ack             no points; re-baselines after a blessed manual edit
      structural      no points (row/column moves), skipped
      excel-edit      Excel's own audit of a manual edit (excel-http 1.5):
                      after_value - before_value. A late report (after
                      null, observed_after set) still counts, but doesn't
                      become the cell's latest value.
      reconcile /     a change the pipeline never wrote over:
        excel-edit      after - before
      write / append  pipeline delta after - before → the write's surface
                      (SurfaceIndex match on via, else unknown).
                      With before_value, a gap between it and the cell's
                      previous value is an outside change: nearly always a
                      formula recalculating after an 0n/hcbi write (the
                      domain cells are formulas over those sheets; 2026-12-06
                      audit: every "excel" gap was one). Gaps and reconciles
                      go to the writes whose `effects` on the cell fall in the
                      window since its last known value (their surface and
                      task); what effects do not explain splits across the
                      surfaces of the FormulaWrites in that window, else auto.
                      Without before_value (pre-2026-10-05 entries): delta
                      from the previous value, or the appended literal, or
                      the whole value for a first write.
    """
    row_days = {}
    for e in entries:
        if e.get("sheet") == POINTS_SHEET and e.get("date") and e.get("row"):
            row_days.setdefault(e["row"], _entry_day(e, {}))

    if formula is None:
        formula = FormulaWrites(entries, index)
    prev: dict[tuple, float] = {}
    prev_ts: dict[tuple, str] = {}
    rows = []

    def outside(ts, day, project, cell, value):
        if effects is not None and isinstance(cell[1], int):
            for f in effects.take(cell[0], cell[1], prev_ts.get(cell), ts):
                rows.append(effects.row(f, day, project))
                value -= f["delta"]
            if abs(value) <= 1e-6:
                return
        sheets = formula.col_sheets.get(cell[0])
        for s, v in _split(value, formula.shares(day, prev_ts.get(cell), ts, sheets), S_AUTO):
            rows.append(_row("points", ts, day, project, s, "formula", v))

    for e in entries:
        if e.get("sheet") != POINTS_SHEET:
            continue
        project = col_project.get(e.get("col"))
        if project is None:
            continue
        cell = (e.get("col"), e.get("row") or e.get("date"))
        kind = e.get("kind")
        if kind == "structural":
            continue
        after = _f(e.get("after_value"))
        if after is None and kind == "excel-edit":
            after = _f(e.get("observed_after"))
        if after is None:
            continue
        ts = e.get("ts")
        day = _entry_day(e, row_days)
        before_known = prev.get(cell)

        if kind in ("baseline", "ack"):
            prev[cell], prev_ts[cell] = after, ts
            continue
        if kind in ("reconcile", "excel-edit"):
            base = _f(e.get("before_value"))
            if base is None:
                base = before_known or 0.0
            if after - base:
                outside(ts, day, project, cell, after - base)
            late = kind == "excel-edit" and e.get("after") is None and e.get("observed_after") is not None
            if not late:
                prev[cell], prev_ts[cell] = after, ts
            continue
        if kind not in ("write", "append"):
            continue

        src, via = _write_surface(e, index)
        bv = _f(e.get("before_value")) if "before_value" in e else None
        if bv is not None:
            if before_known is not None and abs(bv - before_known) > 1e-9:
                outside(ts, day, project, cell, bv - before_known)
            delta = after - bv
        elif before_known is not None:
            delta = after - before_known
        else:
            m = _NUM_APPEND.match(str(e.get("value") or "")) if kind == "append" else None
            delta = (float(m.group(2)) * (-1 if m.group(1) == "-" else 1)) if m else after
        if delta:
            rows.append(_row("points", ts, day, project, src, via, delta, task=_task_of(e)))
        prev[cell], prev_ts[cell] = after, ts
    return rows


def unattributed_points(rows: list[dict], cache: dict, labels: list[str],
                        days: list[str], formula: FormulaWrites | None = None,
                        col_project: dict[str, str] | None = None,
                        effects: Effects | None = None) -> list[dict]:
    """Cache total minus ledger-attributed points, per day and project, as
    source `unknown`. Formula-driven credits (0n habit refs, hcbi refs) move
    a cell's value without any ledger write, so without this remainder the
    sliced chart wouldn't add up to the existing Points chart. The remainder
    splits across the surfaces of that day's FormulaWrites (the writes that
    moved those formulas); a day with none is auto, or unknown with no
    FormulaWrites given at all. With `effects`, the day's effects that no
    0分 write's gap used (e.g. habit marks after the last 0分 write) become
    rows of their own first, and only the rest of the remainder splits."""
    have = defaultdict(float)
    for r in rows:
        have[(r["day"], r["project"])] += r["value"]
    out = []
    for d in days:
        day_data = cache.get(d) or {}
        for lab in labels:
            total = day_data.get(lab)
            if not isinstance(total, (int, float)):
                continue
            gap = round(float(total) - have[(d, lab)], 6)
            if effects is not None:
                cols = {c for c, p in (col_project or {}).items() if p == lab}
                for f in effects.rest(d, cols):
                    out.append(effects.row(f, d, lab))
                    gap = round(gap - f["delta"], 6)
            if not gap:
                continue
            if formula is None:
                parts = [(S_UNKNOWN, gap)]
            else:
                sheets = set().union(*[formula.col_sheets.get(c, set())
                                       for c, p in (col_project or {}).items() if p == lab])
                parts = _split(gap, formula.shares(d, sheets=sheets or None), S_AUTO)
            for s, v in parts:
                out.append(_row("points", None, d, lab, s, UNATTRIBUTED_VIA, v, count=0))
    return out


# ── Time: Toggl ───────────────────────────────────────────────────────────────

def time_events(entries: list[dict], id_source: dict[str, dict], cutover: str | None,
                project_of, tz) -> list[dict]:
    """Toggl entries → time rows (minutes). Source: the surface of the
    jmsource log row for the entry id (creator wins), else unknown.
    `cutover` is accepted for callers but no longer used: absence from the
    log is unknown, never a guessed third-party app."""
    rows = []
    for e in entries:
        dur = e.get("duration") or 0
        if dur <= 0 or not e.get("start"):
            continue
        try:
            start = datetime.fromisoformat(str(e["start"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        local = start.astimezone(tz)
        logged = id_source.get(str(e.get("id")))
        if logged:
            source, via = surface_of(logged), logged.get("via") or ""
        else:
            source, via = S_UNKNOWN, ""
        rows.append(_row("time", local.isoformat(timespec="seconds"), local.date().isoformat(),
                         project_of(e.get("project_id")), source, via, dur / 60.0))
    return rows


def time_events_from_daily_cache(daily: dict, days: list[str]) -> list[dict]:
    """Older days from the Reports-v3 daily cache: minutes per project, no
    entry ids, so source is unknown and there is no time of day."""
    rows = []
    for d in days:
        for proj, minutes in (daily.get(d) or {}).items():
            if minutes:
                rows.append(_row("time", None, d, proj, "unknown", "", float(minutes), count=0))
    return rows


def jmsource_index(metric: str) -> dict[str, dict]:
    """{ext_id: row} from lib/jmsource's log; first write wins."""
    try:
        import jmsource
        rows = jmsource.load()
    except Exception:
        return {}
    out = {}
    for r in rows:
        if r.get("metric") == metric and r.get("ok", True):
            out.setdefault(str(r.get("ext_id")), r)
    return out


def jmsource_rows() -> list[dict]:
    """Every jmsource log row (all hosts, all months); [] on any failure."""
    try:
        import jmsource
        return jmsource.load()
    except Exception:
        return []


def time_cutover() -> str | None:
    try:
        import jmsource
        return (jmsource.CUTOVER or {}).get("time")
    except Exception:
        return None


# ── Query ─────────────────────────────────────────────────────────────────────

def _week_start(d: date) -> date:
    return d - timedelta(days=(d.weekday() + 1) % 7)  # Sunday-start, like /1s


def _block_label(ts: str | None) -> str | None:
    if not ts:
        return None
    t = datetime.fromisoformat(ts)
    for name, h in BRANCHES:
        if h <= t.hour < h + 2:
            return f"{t.date().isoformat()} {name}"
    return None  # 22:00-04:00 sleep gap


def buckets(start: date, end: date, grain: str) -> list[str]:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    if grain == "day":
        return [d.isoformat() for d in days]
    if grain == "week":
        return sorted({_week_start(d).isoformat() for d in days})
    if grain == "month":
        return sorted({d.replace(day=1).isoformat() for d in days})
    if grain == "block":
        return [f"{d.isoformat()} {name}" for d in days for name, _ in BRANCHES]
    raise ValueError(f"unknown grain {grain!r}")


def bucket_of(row: dict, grain: str) -> str | None:
    d = date.fromisoformat(row["day"])
    if grain == "day":
        return row["day"]
    if grain == "week":
        return _week_start(d).isoformat()
    if grain == "month":
        return d.replace(day=1).isoformat()
    if grain == "block":
        return _block_label(row["ts"])
    raise ValueError(f"unknown grain {grain!r}")


def query(rows: list[dict], metric: str, start: date, end: date, grain: str = "day",
          filters: dict | None = None, group_by: str = "project",
          measure: str = "sum") -> dict:
    """Filter `rows` to one metric, the [start, end] day range, and any
    {project|source|tool: [...]} filters (source matches source_label);
    group by project, source, or tool; bucket by grain; measure "sum" (Σ
    value) or "count" (events; synthetic remainder rows count 0).
    → {labels, series: {name: [values]}, totals: {name: v},
    dropped: measure excluded at block grain because it has no time of day}."""
    if group_by not in _DIM:
        raise ValueError(f"unknown group_by {group_by!r}")
    if measure not in ("sum", "count"):
        raise ValueError(f"unknown measure {measure!r}")
    field = "value" if measure == "sum" else "count"
    filters = {k: set(v) for k, v in (filters or {}).items() if v}
    labels = buckets(start, end, grain)
    pos = {b: i for i, b in enumerate(labels)}
    lo, hi = start.isoformat(), end.isoformat()
    series: dict[str, list[float]] = {}
    dropped = 0.0
    for r in rows:
        if r["metric"] != metric or not (lo <= r["day"] <= hi):
            continue
        if any(_DIM[k](r) not in allowed for k, allowed in filters.items()):
            continue
        v = r.get(field, 1) if field == "count" else r["value"]
        b = bucket_of(r, grain)
        if b is None or b not in pos:
            dropped += v
            continue
        key = _DIM[group_by](r)
        if field == "count" and v == 0 and key not in series:
            continue  # a group made only of synthetic rows has no events
        s = series.setdefault(key, [0.0] * len(labels))
        s[pos[b]] += v
    series = {k: [round(x, 2) for x in v] for k, v in series.items()}
    totals = {k: round(sum(v), 2) for k, v in series.items()}
    order = sorted(series, key=lambda k: -abs(totals[k]))
    return {"labels": labels, "series": {k: series[k] for k in order},
            "totals": {k: totals[k] for k in order}, "dropped": round(dropped, 2)}


def dimension_values(rows: list[dict], metric: str) -> dict[str, list[str]]:
    """Observed dimension values plus supported sources for filter menus."""
    out = {k: set() for k in _DIM}
    out["source"].update(SURFACES)
    for r in rows:
        if r["metric"] == metric:
            for k, fn in _DIM.items():
                out[k].add(fn(r))
    return {k: sorted(v) for k, v in out.items()}
