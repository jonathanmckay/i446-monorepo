"""health store: raw Apple Health data on Ix, for Claude sessions to query.

SQLite at ~/health/health.db, deliberately OUTSIDE ~/vault (the vault is
git-autopushed; a health export is hundreds of MB of personal data). Nothing
here writes Neon, janus or the vault (JM 2026-12-20: "I want you to have
access to the raw data so I can ask. No changes into janus yet.").

Two sources, kept in separate tables because they cannot be deduplicated
against each other (source names, timestamp precision and rounding differ):

- samples / workouts / activity_summary: from a Health export.zip
  (ingest_export.py). Raw, complete up to the export date, re-ingest is
  idempotent.
- daily_push: per-day totals POSTed by an iPhone Shortcut
  (neg1n_status /api/health). Fresh, coarse, last write wins.

Days are America/Los_Angeles and stored as local_date at ingest, so SQL can
group by day without doing DST arithmetic.

The DB path is always a parameter; nothing is opened at import.
"""
from __future__ import annotations

import bisect
import sqlite3
import time
from pathlib import Path

DB_PATH = Path.home() / "health" / "health.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    type TEXT NOT NULL,            -- HK identifier minus the HK...Identifier prefix, e.g. StepCount
    start_utc INTEGER NOT NULL,    -- epoch seconds
    end_utc INTEGER NOT NULL,
    local_date TEXT NOT NULL,      -- YYYY-MM-DD of start, America/Los_Angeles
    value REAL,                    -- NULL for category samples
    value_raw TEXT NOT NULL,       -- the export's value string, verbatim
    unit TEXT,
    source TEXT NOT NULL,
    is_watch INTEGER NOT NULL DEFAULT 0,
    UNIQUE (type, start_utc, end_utc, source, value_raw)
);
CREATE INDEX IF NOT EXISTS samples_day ON samples (local_date, type);
CREATE TABLE IF NOT EXISTS workouts (
    type TEXT NOT NULL,            -- e.g. Hiking, Walking, HighIntensityIntervalTraining
    start_utc INTEGER NOT NULL,
    end_utc INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    duration_s REAL,
    distance_m REAL,
    energy_kcal REAL,
    elevation_m REAL,
    avg_hr REAL,
    max_hr REAL,
    source TEXT NOT NULL,
    route_file TEXT,
    UNIQUE (type, start_utc, source)
);
CREATE INDEX IF NOT EXISTS workouts_day ON workouts (local_date);
CREATE TABLE IF NOT EXISTS activity_summary (  -- Apple's own ring totals: the cross-check
    local_date TEXT PRIMARY KEY,
    active_kcal REAL,
    exercise_min REAL,
    stand_hours REAL
);
CREATE TABLE IF NOT EXISTS daily_push (
    local_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    received_utc INTEGER NOT NULL,
    PRIMARY KEY (local_date, metric)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# Types that add up over a day. Everything else (heart rate, VO2max, weight)
# is a reading, reported as min / avg / max / count.
CUMULATIVE = ("StepCount", "DistanceWalkingRunning", "FlightsClimbed",
              "ActiveEnergyBurned", "BasalEnergyBurned", "AppleExerciseTime")
TO_METERS = {"m": 1.0, "km": 1000.0, "mi": 1609.344, "ft": 0.3048, "yd": 0.9144, "cm": 0.01}
TO_KCAL = {"kcal": 1.0, "Cal": 1.0, "kJ": 0.239006}


def connect(path: Path | str | None = None, readonly: bool = False) -> sqlite3.Connection:
    p = Path(path) if path else DB_PATH
    if readonly:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=30)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(p), timeout=30)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
    con.execute("PRAGMA busy_timeout=30000")
    con.row_factory = sqlite3.Row
    return con


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_meta(con: sqlite3.Connection, key: str) -> str | None:
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def _overlaps(starts: list[int], ends: list[int], s: int, e: int) -> bool:
    """True when [s, e) overlaps any accepted interval. starts/ends are the
    accepted intervals, disjoint and sorted."""
    i = bisect.bisect_right(starts, s)
    if i > 0 and ends[i - 1] > s:
        return True
    return i < len(starts) and starts[i] < e


def _accept(starts: list[int], ends: list[int], s: int, e: int) -> None:
    i = bisect.bisect_right(starts, s)
    starts.insert(i, s)
    ends.insert(i, max(e, s + 1))


def dedup_total(rows) -> tuple[float, dict[str, float]]:
    """Sum one day's samples of one cumulative type without counting the same
    movement twice (the iPhone and the Watch both record steps).

    rows: (start_utc, end_utc, value, source, is_watch). The watch outranks
    everything; other sources rank by how much they recorded. A lower-ranked
    sample counts only where it overlaps nothing already counted. Apple's own
    merge splits partial overlaps, so this can land slightly under Health's
    figure. Returns (total, {source: amount counted})."""
    by_src: dict[str, list] = {}
    for s, e, v, src, w in rows:
        if v is None:
            continue
        by_src.setdefault(src, []).append((s, e, v, w))
    order = sorted(by_src, key=lambda k: (-max(r[3] for r in by_src[k]),
                                          -sum(r[2] for r in by_src[k])))
    starts: list[int] = []
    ends: list[int] = []
    counted: dict[str, float] = {}
    for rank, src in enumerate(order):
        mine = sorted(by_src[src])
        if rank == 0:
            for s, e, v, _ in mine:
                counted[src] = counted.get(src, 0.0) + v
            for s, e, _, _ in mine:          # a source never double counts itself
                if not _overlaps(starts, ends, s, e):
                    _accept(starts, ends, s, e)
            continue
        fresh = []
        for s, e, v, _ in mine:
            if not _overlaps(starts, ends, s, e):
                counted[src] = counted.get(src, 0.0) + v
                fresh.append((s, e))
        for s, e in fresh:
            if not _overlaps(starts, ends, s, e):
                _accept(starts, ends, s, e)
    return sum(counted.values()), counted


def _scale(kind: str, unit: str | None) -> float:
    if kind == "DistanceWalkingRunning":
        return TO_METERS.get(unit or "", 1.0)
    if kind in ("ActiveEnergyBurned", "BasalEnergyBurned"):
        return TO_KCAL.get(unit or "", 1.0)
    return 1.0


def day(con: sqlite3.Connection, local_date: str) -> dict:
    """Everything known about one day."""
    out: dict = {"date": local_date, "totals": {}, "readings": {}, "workouts": [],
                 "apple_summary": None, "pushed": {}}
    for kind in CUMULATIVE:
        rows = con.execute("SELECT start_utc, end_utc, value, source, is_watch, unit FROM samples "
                           "WHERE local_date=? AND type=?", (local_date, kind)).fetchall()
        if not rows:
            continue
        total, counted = dedup_total([(r[0], r[1], r[2] * _scale(kind, r[5]) if r[2] is not None else None,
                                       r[3], r[4]) for r in rows])
        out["totals"][kind] = {"total": round(total, 1), "by_source": {k: round(v, 1) for k, v in counted.items()},
                               "unit": {"DistanceWalkingRunning": "m", "ActiveEnergyBurned": "kcal",
                                        "BasalEnergyBurned": "kcal"}.get(kind, rows[0][5])}
    for r in con.execute("SELECT type, COUNT(*), MIN(value), AVG(value), MAX(value), MAX(unit) FROM samples "
                         "WHERE local_date=? AND value IS NOT NULL AND type NOT IN (%s) GROUP BY type"
                         % ",".join("?" * len(CUMULATIVE)), (local_date, *CUMULATIVE)):
        out["readings"][r[0]] = {"n": r[1], "min": r[2], "avg": round(r[3], 2), "max": r[4], "unit": r[5]}
    for r in con.execute("SELECT * FROM workouts WHERE local_date=? ORDER BY start_utc", (local_date,)):
        out["workouts"].append({k: r[k] for k in r.keys()})
    r = con.execute("SELECT * FROM activity_summary WHERE local_date=?", (local_date,)).fetchone()
    if r:
        out["apple_summary"] = {k: r[k] for k in r.keys() if k != "local_date"}
    for r in con.execute("SELECT metric, value, received_utc FROM daily_push WHERE local_date=?", (local_date,)):
        out["pushed"][r[0]] = {"value": r[1], "received_utc": r[2]}
    return out


# Shortcut body key -> (stored metric, factor). Distance arrives in whatever
# unit the phone uses, so the key names it.
PUSH_KEYS = {"steps": ("steps", 1.0), "flights": ("flights", 1.0), "active_kcal": ("active_kcal", 1.0),
             "exercise_min": ("exercise_min", 1.0), "distance_m": ("distance_m", 1.0),
             "distance_km": ("distance_m", 1000.0), "distance_mi": ("distance_m", 1609.344)}


def _num(v) -> float | None:
    """A Shortcut sends numbers as text, sometimes '11,234' or '5.2 mi'."""
    import re
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"\s*(\d[\d,]*(?:\.\d+)?)", str(v))
    return float(m.group(1).replace(",", "")) if m else None


def apply_push(con: sqlite3.Connection, days: list[dict], now: int | None = None) -> dict:
    """Per-day totals from the iPhone Shortcut. Unknown keys are ignored, bad
    values skipped; last write wins per (date, metric). Returns what was
    stored, so the Shortcut's result shows whether the numbers arrived."""
    import re
    now = int(time.time()) if now is None else now
    stored: dict[str, dict[str, float]] = {}
    for d in days:
        date = str(d.get("date", "")).strip()[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            continue
        for key, (metric, factor) in PUSH_KEYS.items():
            v = _num(d.get(key)) if key in d else None
            if v is None or not (0 <= v * factor < 1e7):
                continue
            v = round(v * factor, 2)
            con.execute("INSERT INTO daily_push(local_date, metric, value, received_utc) VALUES(?,?,?,?) "
                        "ON CONFLICT(local_date, metric) DO UPDATE SET value=excluded.value, "
                        "received_utc=excluded.received_utc", (date, metric, v, now))
            stored.setdefault(date, {})[metric] = v
    set_meta(con, "last_push_utc", str(now))
    con.commit()
    return {"wrote": sum(len(v) for v in stored.values()), "stored": stored}


def status(con: sqlite3.Connection) -> dict:
    s = con.execute("SELECT COUNT(*), MIN(local_date), MAX(local_date) FROM samples").fetchone()
    w = con.execute("SELECT COUNT(*), MAX(local_date) FROM workouts").fetchone()
    p = con.execute("SELECT COUNT(DISTINCT local_date), MAX(local_date) FROM daily_push").fetchone()
    return {"samples": s[0], "first_day": s[1], "last_day": s[2], "workouts": w[0],
            "last_workout_day": w[1], "pushed_days": p[0], "last_pushed_day": p[1],
            "last_export_ingest": get_meta(con, "last_export_ingest"),
            "export_date": get_meta(con, "export_date")}
