"""One event view (vault i447/i446/i446-data-architecture.md, item 6): a
read-side `facts` table in neon.db joining the dashboard's event rows
(events.py points + time), Todoist completions and the task <-> entry links,
one row per fact:

    day, kind (points|time|completion), ts, task, name, project,
    surface, via, minutes, fen, ref, cause, count

`fen` is only ever set on points facts and `minutes` on time facts, so 分 and
time are summed from one kind each and a /did with a [N] never counts twice.

Rebuilt per day, incrementally: a day is rebuilt when it was never built, or
its build is older than RECENT_TTL (days within RECENT_DAYS of today: late
/did, Toggl fixes) or OLD_TTL (older days). The loader runs first; the write
is one short transaction afterwards. neon.db is shared with excel-http's
`events` and lib/neon/effects' tables: this module touches only `facts` and
`facts_days`, and a locked database is skipped (the caller serves the rows it
just loaded), never waited on past TIMEOUT.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import date, timedelta
from pathlib import Path

DB_PATH = Path(os.environ.get("NEON_DB") or Path.home() / ".local/share/neon/neon.db")
TIMEOUT = 2.0
RECENT_DAYS = 7
RECENT_TTL = 120.0
OLD_TTL = 24 * 3600.0

COLS = ("day", "kind", "ts", "task", "name", "project", "surface", "via",
        "minutes", "fen", "ref", "cause", "count")
SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
  day TEXT NOT NULL, kind TEXT NOT NULL, ts TEXT, task TEXT, name TEXT,
  project TEXT, surface TEXT, via TEXT, minutes REAL, fen REAL, ref TEXT,
  cause TEXT, count INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS facts_day ON facts(day, kind);
CREATE INDEX IF NOT EXISTS facts_task ON facts(task);
CREATE TABLE IF NOT EXISTS facts_days (day TEXT PRIMARY KEY, built_at REAL NOT NULL);
"""
_lock = threading.Lock()


def _db_path(path=None) -> Path:
    return Path(path or os.environ.get("NEON_DB") or DB_PATH)


def connect(path=None) -> sqlite3.Connection:
    p = _db_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=TIMEOUT)
    c.executescript(SCHEMA)
    return c


def _days(start: str, end: str) -> list[str]:
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


def stale_days(c: sqlite3.Connection, start: str, end: str, today: str, now: float) -> list[str]:
    built = dict(c.execute("SELECT day, built_at FROM facts_days WHERE day BETWEEN ? AND ?",
                           (start, end)).fetchall())
    recent = (date.fromisoformat(today) - timedelta(days=RECENT_DAYS)).isoformat()
    out = []
    for d in _days(start, min(end, today)):
        ttl = RECENT_TTL if d >= recent else OLD_TTL
        if d not in built or now - built[d] > ttl:
            out.append(d)
    return out


def _row(f: dict) -> tuple:
    return tuple(f.get(k) if k != "count" else int(f.get("count", 1) or 0) for k in COLS)


def write(c: sqlite3.Connection, days: list[str], facts: list[dict], now: float) -> None:
    """Replace `days` with `facts` (those dated on one of them) in one
    transaction."""
    keep = set(days)
    rows = [_row(f) for f in facts if f.get("day") in keep]
    with c:
        c.executemany("DELETE FROM facts WHERE day = ?", [(d,) for d in days])
        c.executemany(f"INSERT INTO facts ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})", rows)
        c.executemany("INSERT OR REPLACE INTO facts_days (day, built_at) VALUES (?, ?)",
                      [(d, now) for d in days])


def read(c: sqlite3.Connection, start: str, end: str, kinds=None) -> list[dict]:
    q = f"SELECT {','.join(COLS)} FROM facts WHERE day BETWEEN ? AND ?"
    args: list = [start, end]
    if kinds:
        q += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    out = []
    for r in c.execute(q + " ORDER BY day, ts", args):
        f = dict(zip(COLS, r))
        f["source"] = f["surface"]   # events.py's name for the same field
        out.append(f)
    return out


def ensure(start: str, end: str, loader, today: str | None = None, path=None,
           kinds=None) -> tuple[list[dict], dict]:
    """Facts dated [start, end], rebuilding stale days with loader(lo, hi)
    (→ fact dicts covering at least those days). → (facts, info). On any
    database failure the loaded rows are served directly, uncached."""
    today = today or date.today().isoformat()
    now = time.time()
    info = {"rebuilt": 0, "cached": True}
    with _lock:
        try:
            c = connect(path)
        except sqlite3.Error as e:
            info.update(cached=False, error=str(e))
            rows = [dict(f, source=f.get("surface")) for f in loader(start, min(end, today))]
            return [f for f in rows if start <= f["day"] <= end
                    and (not kinds or f["kind"] in kinds)], info
        try:
            stale = stale_days(c, start, end, today, now)
            if stale:
                fresh = loader(stale[0], stale[-1])
                info["rebuilt"] = len(stale)
                try:
                    write(c, stale, fresh, now)
                except sqlite3.OperationalError as e:   # locked: serve without caching
                    info.update(cached=False, error=str(e))
                    old = [f for f in read(c, start, end, kinds) if f["day"] not in set(stale)]
                    new = [dict(f, source=f.get("surface")) for f in fresh
                           if f.get("day") in set(stale) and (not kinds or f["kind"] in kinds)]
                    return sorted(old + new, key=lambda f: (f["day"], f.get("ts") or "")), info
            return read(c, start, end, kinds), info
        finally:
            c.close()
