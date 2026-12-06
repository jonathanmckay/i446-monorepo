"""What each Neon write did to 0分: formula credits as their own events
(i446 data architecture item 2, 2026-12-06).

0分's domain point cells (P..Z) are formulas over 0n, hcbi and 1n+
(`='0n'!BK306 + 0+10+5`). A habit mark written to 0n moves 0分 by
recalculation and leaves no 0分 row in the write log. This module replays
the log on the book (`neon.book` seed + `neon.calc`) and records, for every
write W, the change it caused to each 0分 point cell: value after W minus
value before W, everything else as it stood at that moment in replay order.

  effects       one row per (write, 0分 cell) with a non-zero delta: the
                write's line hash (= neon.db events.hash), ts, sheet/col/row,
                via/task/host/ssh_from/tty/claude/source, the 0分 cell, its
                row's day and the delta. `direct` = 1 when the cell is the one
                W wrote (a 0分 append's own delta), 0 for a formula effect.
  effects_done  every write already judged, with its effect count, so a run
                only evaluates writes it has not seen (incremental,
                idempotent: rows are keyed by hash + cell).

Both tables live in neon.db beside `events` (owner: neon.ledger). This
module creates and writes only its own two tables, in one short transaction
per run, so the excel-http daemon's double-write never waits on it.

History before the seed: the seed is the latest Excel save, so the state at
`START` is the seed with every journaled content change since `START`
reverted (cell := the entry's `before`), newest first. Replay then applies
each entry's `after` in log order. Only content-changing entries count
(write, append, reconcile, excel-edit, ack); baseline and snapshot are
observations.

Which 0分 cells a write can move: a tracing Book records every cell read
while evaluating each 0分 point cell (transitively, through the memo), and
the reverse map answers "who reads this cell". The cells a write moved are
re-traced after it, so an IF that switched branch updates the map.

Read-only towards Excel, the daemon, the ledger JSONL and the seed.
Python 3.9-clean (runs on Ix).
"""
from __future__ import annotations

import datetime as _dt
import sqlite3
import time
from pathlib import Path
from typing import Iterable, List, Optional

from neon import book, calc, ledger

POINTS = "0分"
POINT_COLS = "PQRSTUVWXYZ"
START = "2026-10-01"
CONTENT_KINDS = ("write", "append", "reconcile", "excel-edit", "ack")
# Trace 0分 rows from this long before the replay start (effects on older
# rows are possible, e.g. a row-2 weight edit, but not worth tracing).
ROW_MARGIN_DAYS = 7
EPS = 1e-9

SCHEMA = """
CREATE TABLE IF NOT EXISTS effects (
    hash      TEXT NOT NULL,
    ts        TEXT NOT NULL,
    sheet     TEXT NOT NULL,
    col       TEXT NOT NULL,
    row       INTEGER,
    kind      TEXT,
    via       TEXT,
    source    TEXT,
    task      TEXT,
    idem      TEXT,
    host      TEXT,
    ssh_from  TEXT,
    tty       INTEGER,
    claude    INTEGER,
    cell_col  TEXT NOT NULL,
    cell_row  INTEGER NOT NULL,
    day       TEXT,
    delta     REAL NOT NULL,
    direct    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (hash, cell_col, cell_row)
);
CREATE INDEX IF NOT EXISTS effects_day ON effects(day);
CREATE TABLE IF NOT EXISTS effects_done (
    hash  TEXT PRIMARY KEY,
    ts    TEXT NOT NULL,
    n     INTEGER NOT NULL
);
"""

_FIELDS = ("hash", "ts", "sheet", "col", "row", "kind", "via", "source", "task", "idem", "host",
           "ssh_from", "tty", "claude", "cell_col", "cell_row", "day", "delta", "direct")


# ── the log ──────────────────────────────────────────────────────────────────

def load_entries(since: str = START, ledger_dir: Optional[Path] = None,
                 until: Optional[_dt.date] = None) -> List[dict]:
    """Content-changing JSONL entries with ts >= `since` (an ISO date or
    timestamp), oldest first (stable within a second), each with `_hash`."""
    d = Path(ledger_dir or ledger.JSONL_DIR)
    first = _dt.date.fromisoformat(since[:10]).replace(day=1)
    last = until or _dt.date.today()
    out = []
    m = first
    while m <= last:
        for e in ledger.iter_jsonl(d / ("%04d-%02d.jsonl" % (m.year, m.month))):
            if not isinstance(e, dict) or e.get("kind") not in CONTENT_KINDS:
                continue
            if (e.get("ts") or "") < since or e.get("row") is None or not e.get("sheet") or not e.get("col"):
                continue
            e["_hash"] = ledger.line_hash(e)
            out.append(e)
        m = (m.replace(day=28) + _dt.timedelta(days=4)).replace(day=1)
    out.sort(key=lambda e: e["ts"])
    return out


def content(v):
    """A journaled `before`/`after` as book cell content (None = blank)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v)
    t = s.strip()
    if t == "":
        return None
    if t.startswith("=") and len(t) > 1:
        return t
    try:
        return float(t)
    except ValueError:
        return s


def same(a, b) -> bool:
    """Two cell contents equal up to whitespace (the journal has
    whitespace-only artifacts) and number formatting."""
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= EPS
    return "".join(str(a).split()) == "".join(str(b).split())


def _key(e: dict):
    return (e["sheet"], calc.col_index(e["col"]), int(e["row"]))


# ── tracing book ─────────────────────────────────────────────────────────────

class TraceBook(calc.Book):
    """A Book that remembers, for every formula it evaluated, the set of
    cells the evaluation read (transitively)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._tr: list = []
        self._deps: dict = {}

    def value(self, sheet: str, col: int, row: int):
        key = (sheet, col, row)
        tr = self._tr
        if key in self._memo:
            if tr:
                top = tr[-1]
                top.add(key)
                d = self._deps.get(key)
                if d:
                    top |= d
            return self._memo[key]
        tr.append(set())
        try:
            v = calc.Book.value(self, sheet, col, row)
        finally:
            d = tr.pop()
        if d:
            self._deps[key] = d
        else:
            self._deps.pop(key, None)
        if tr:
            top = tr[-1]
            top.add(key)
            top |= d
        return v

    def traced(self, key) -> tuple:
        """(value, every cell key it read, itself included)."""
        self._tr.append(set())
        try:
            v = self.value(*key)
        finally:
            d = self._tr.pop()
        d.add(key)
        return v, d

    def put(self, key, c) -> None:
        self.set(key[0], key[1], key[2], c)


def _num(v) -> Optional[float]:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    if v is None:
        return 0.0
    return None


def _day(b: calc.Book, row: int) -> Optional[str]:
    v = b.value(POINTS, calc.col_index("B"), row)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return (_dt.date(1899, 12, 30) + _dt.timedelta(days=int(v))).isoformat()
    return None


class _Index:
    """Reverse dependency map: cell key → 0分 point cells that read it."""

    def __init__(self, b: TraceBook, cells: Iterable[tuple]):
        self.b = b
        self.rev: dict = {}
        self.deps: dict = {}
        for pc in cells:
            self.retrace(pc)

    def retrace(self, pc) -> Optional[float]:
        v, d = self.b.traced(pc)
        old = self.deps.get(pc, ())
        for k in old:
            if k not in d:
                s = self.rev.get(k)
                if s:
                    s.discard(pc)
        for k in d:
            if k not in old:
                self.rev.setdefault(k, set()).add(pc)
        self.deps[pc] = d
        return _num(v)


# ── build ────────────────────────────────────────────────────────────────────

def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    c = ledger.connect(path)
    c.executescript(SCHEMA)
    return c


def state_at(seed: dict, entries: List[dict]) -> TraceBook:
    """The book just before entries[0]: the seed with every entry journaled
    at or before the seed's save reverted, newest first."""
    saved = _dt.datetime.fromtimestamp(seed["meta"]["src_mtime"]).isoformat(timespec="seconds")
    b = TraceBook(dict(seed["cells"]), today=_dt.date.today(), arrays=seed["arrays"])
    b.dates = seed.get("dates")
    for e in reversed(entries):
        if e["ts"] > saved or e["sheet"] not in b._extent:
            continue
        if e.get("before") is None and e.get("kind") in ("ack", "reconcile", "excel-edit"):
            continue                             # before unknown, not blank
        k = _key(e)
        c = content(e.get("before"))
        if c is None:
            b.cells.pop(k, None)
        else:
            b.cells[k] = c
    b._index()
    b._memo.clear()
    return b


def _point_cells(b: calc.Book, since: str) -> list:
    e = b._extent.get(POINTS)
    if not e:
        return []
    floor = (_dt.date.fromisoformat(since[:10]) - _dt.timedelta(days=ROW_MARGIN_DAYS)).isoformat()
    cols = [calc.col_index(c) for c in POINT_COLS]
    out = []
    for row in range(2, e[1] + 1):
        d = _day(b, row)
        if d and d >= floor:
            out.extend((POINTS, c, row) for c in cols)
    return out


def _record(e: dict, pc, day, delta, direct, kind=None) -> tuple:
    """One effects row. kind "drift": the move from re-anchoring the cell to
    the write's own `before` (an unjournaled edit), keyed apart from W."""
    via = e.get("via") or str(e.get("src") or "").split(" ")[0]
    if kind == "drift":
        r = {"hash": e["_hash"] + "~drift", "ts": e["ts"], "sheet": e["sheet"], "col": e["col"],
             "row": int(e["row"]), "kind": "drift", "via": "excel", "source": None, "task": None,
             "idem": None, "host": None, "ssh_from": None, "tty": None, "claude": None,
             "cell_col": calc.col_letter(pc[1]), "cell_row": pc[2], "day": day,
             "delta": round(delta, 9), "direct": int(direct)}
        return tuple(r[f] for f in _FIELDS)
    r = {"hash": e["_hash"], "ts": e["ts"], "sheet": e["sheet"], "col": e["col"], "row": int(e["row"]),
         "kind": e.get("kind"), "via": via, "source": e.get("source"), "task": e.get("task"),
         "idem": e.get("idem"), "host": e.get("host"), "ssh_from": e.get("ssh_from"),
         "tty": None if e.get("tty") is None else int(bool(e.get("tty"))),
         "claude": None if e.get("claude") is None else int(bool(e.get("claude"))),
         "cell_col": calc.col_letter(pc[1]), "cell_row": pc[2], "day": day,
         "delta": round(delta, 9), "direct": int(direct)}
    return tuple(r[f] for f in _FIELDS)


def build(since: Optional[str] = None, rebuild: bool = False, db_path: Optional[Path] = None,
          seed_path: Optional[Path] = None, ledger_dir: Optional[Path] = None,
          dry_run: bool = False, log=None) -> dict:
    """Judge every write since `since` not yet in effects_done. Returns stats."""
    t0 = time.time()
    since = since or START
    seed = book.read_seed(Path(seed_path) if seed_path else book.SEED)
    if seed is None:
        return {"ok": False, "error": "no seed"}
    conn = connect(db_path)
    try:
        if rebuild:
            done = set()
        else:
            done = {h for (h,) in conn.execute("SELECT hash FROM effects_done WHERE ts >= ?", (since,))}
        entries = load_entries(since, ledger_dir)
        todo = [e for e in entries if e["_hash"] not in done]
        stats = {"ok": True, "since": since, "entries": len(entries), "new": len(todo), "effects": 0,
                 "seed_saved": seed["meta"].get("saved")}
        if not todo:
            stats["seconds"] = round(time.time() - t0, 2)
            return stats
        b = state_at(seed, entries)
        first_new = next(i for i, e in enumerate(entries) if e["_hash"] not in done)
        for e in entries[:first_new]:               # already judged: content only
            if e["sheet"] in b._extent:
                b.put(_key(e), content(e.get("after")))
        idx = _Index(b, _point_cells(b, since))
        t1 = time.time()
        days: dict = {}
        rows, done_rows = [], []
        point_cols = {calc.col_index(c) for c in POINT_COLS}
        drift = 0

        def judge(e, k, c, out, kind=None):
            """Put content `c` in cell `k`; append the 0分 moves to `out`."""
            hit = set(idx.rev.get(k, ()))
            if e["sheet"] == POINTS and k[1] in point_cols and k in idx.deps:
                hit.add(k)
            before = {pc: _num(b.value(*pc)) for pc in hit}
            b.put(k, c)
            n = 0
            for pc in sorted(hit):
                a = idx.retrace(pc)
                v0 = before[pc]
                if a is None or v0 is None or abs(a - v0) <= EPS:
                    continue
                d = days.get(pc[2])
                if d is None:
                    d = days[pc[2]] = _day(b, pc[2])
                out.append(_record(e, pc, d, a - v0, pc == k, kind))
                n += 1
            return n

        for e in entries[first_new:]:
            if e["sheet"] not in b._extent:
                if e["_hash"] not in done:
                    done_rows.append((e["_hash"], e["ts"], 0))
                continue
            k = _key(e)
            wday = e["ts"][:10]
            if str(b.today) != wday:                 # TODAY() as of the write
                b.today = _dt.date.fromisoformat(wday)
                b._memo.clear()
                b._arr_memo.clear()
            # Re-anchor: the write's own `before` is what Excel held. A
            # mismatch is an edit the log never saw; its 0分 moves are kept
            # apart (kind "drift") so the write is not blamed for them.
            if e.get("kind") in ("write", "append") and e.get("before") is not None:
                bc = content(e.get("before"))
                if not same(bc, b.cells.get(k)):
                    drift += 1
                    judge(e, k, bc, rows, "drift")
            n = judge(e, k, content(e.get("after")), rows)
            if e["_hash"] not in done:
                done_rows.append((e["_hash"], e["ts"], n))
        stats.update(effects=len(rows), drift=drift, eval_seconds=round(time.time() - t1, 2),
                     traced=len(idx.deps))
        if not dry_run:
            with conn:
                if rebuild:
                    conn.execute("DELETE FROM effects WHERE ts >= ?", (since,))
                    conn.execute("DELETE FROM effects_done WHERE ts >= ?", (since,))
                conn.executemany("INSERT OR REPLACE INTO effects (%s) VALUES (%s)"
                                 % (",".join(_FIELDS), ",".join("?" * len(_FIELDS))), rows)
                conn.executemany("INSERT OR REPLACE INTO effects_done (hash, ts, n) VALUES (?,?,?)", done_rows)
        stats["seconds"] = round(time.time() - t0, 2)
        stats["rows"] = rows if dry_run else None
        return stats
    finally:
        conn.close()


# ── read ─────────────────────────────────────────────────────────────────────

def load_effects(first_day, last_day, db_path: Optional[Path] = None, direct: bool = True) -> list:
    """Effect rows whose 0分 row's day is in [first_day, last_day] (dates or
    ISO strings), oldest write first, as dicts. [] when there is no store."""
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return []
    lo, hi = str(first_day)[:10], str(last_day)[:10]
    try:
        c = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=2.0)
    except sqlite3.Error:
        return []
    try:
        cur = c.execute("SELECT %s FROM effects WHERE day >= ? AND day <= ? %s ORDER BY ts, hash"
                        % (",".join(_FIELDS), "" if direct else "AND direct = 0"), (lo, hi))
        return [dict(zip(_FIELDS, r)) for r in cur]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def status(db_path: Optional[Path] = None) -> dict:
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return {"ok": False}
    c = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=2.0)
    try:
        n, through = c.execute("SELECT COUNT(*), MAX(ts) FROM effects_done").fetchone()
        m = c.execute("SELECT COUNT(*) FROM effects").fetchone()[0]
        return {"ok": True, "writes": n, "effects": m, "through": through}
    except sqlite3.Error:
        return {"ok": False}
    finally:
        c.close()
