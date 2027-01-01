"""excel-http writes judged against the Neon book (Neon off Excel, write
backend stage 1, 2026-12-12).

NEON_WRITE_BACKEND=shadow: Excel stays primary and every reply is exactly
what it was. For each write request (/append /write /batch /batch_write) the
daemon, inside EXCEL_LOCK:

  1. begin()   loads the book (lib/neon/book.load(): seed + every journaled
               write, ~30 ms) BEFORE the handler touches Excel, so it holds
               what the journal says the cells hold;
  2. runs the handler unchanged, collecting the ledger entries it journals
               (server.journal's thread-local capture);
  3. judge()   applies each journaled write to that book with lib/neon/bookops
               and compares what Excel echoed: formula and value before, value
               and formula after, and the row the date or week label resolved
               to. Excel's result is then adopted, so one miss never cascades
               into the next item of a batch.

This is tools/neon-ledger/backend_shadow.py's judgement, done live: the same
point in the write order as Excel, the request's own JSON values (a batch
value 1 vs "1" is not journaled), and the requests the journal never sees
(a write Excel failed or timed out on, a date Excel could not find).

Causes, per judged write:
  clean    all four echoes and the row agree
  backend  same starting cell, different result formula: a bookops/calc bug
  format   same number in another text form (12th decimal); not a blocker
  value    formula agrees, value does not: a dependency differs (see drift)
  lookup   the date/week label resolved to another row in the book
  drift    the cell held something else before the write than the journal
           says: typed into Excel, a raw AppleScript write, or a hand edit
           /observe journaled between begin() and the handler
  reapply  drift on a queue retry (_reapply/recovered): the first attempt
           landed in Excel unjournaled; a queue artifact, not a book fault
  blind    Excel read back "" for a write that landed: nothing to compare
  error    the shadow itself raised (logged, never reaches the request)
  nobook   no book seed on this host

Per request (not judged, counted): excel_fail (Excel timed out or errored:
a write the book would have taken), dup (an idem duplicate or a replayed
item already applied: no entry), rejected (the handler refused it; when the
reason is a date Excel did not find but the book does, that is a `lookup`).

State: counts by day in ~/.cache/neon-rules/write-shadow-counts.json, one
line per distinct difference in ~/.cache/neon-rules/write-shadow.jsonl.
Python 3.9-clean (runs on Ix).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import threading
import time
from typing import Optional

from neon import book, bookops, calc, replay

LOG = os.environ.get("NEON_WRITE_SHADOW_LOG") or os.path.expanduser("~/.cache/neon-rules/write-shadow.jsonl")
COUNTS = (os.environ.get("NEON_WRITE_SHADOW_COUNTS")
          or os.path.expanduser("~/.cache/neon-rules/write-shadow-counts.json"))
PATHS = ("/append", "/write", "/batch", "/batch_write")
NUM_TOL = 1e-9
FLUSH_S = 60
SEEN_MAX = 5000
DAYS_KEPT = 30


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def same_value(a, b) -> str:
    """"exact" | "format" (same number, other text) | "" (different)."""
    a, b = ("" if a is None else str(a)), ("" if b is None else str(b))
    if a == b:
        return "exact"
    x, y = _num(a), _num(b)
    if x is not None and y is not None and abs(x - y) <= NUM_TOL * max(1.0, abs(y)):
        return "format"
    return ""


def content_of(after):
    """A journaled `after` (Excel's read-back of the whole cell) as content."""
    s = "" if after is None else str(after)
    if s.strip() == "":
        return None
    if s.startswith("=") and len(s) > 1:
        return s
    return bookops.infer(s)


def _items(path: str, body: dict) -> list:
    """[(col, raw value, mode)] in request order, from the request itself:
    the journal keeps str(value) only, and /batch_write's 1 and "1" land
    differently in Excel."""
    if path in ("/append", "/write"):
        return [(str(body.get("col") or "").upper(), body.get("value", ""), None)]
    if path == "/batch":
        return [(str(i.get("col") or "").upper(), i.get("value"), None)
                for i in body.get("appends") or [] if isinstance(i, dict)]
    if path == "/batch_write":
        return [(str(w.get("col") or "").upper(), w.get("value", ""), w.get("mode") or "set")
                for w in body.get("writes") or [] if isinstance(w, dict)]
    return []


def _request_value(path: str, raw, mode):
    """What the handler hands Excel: /write and /append stringify; /batch
    keeps the JSON value for /batch_write's set (a number lands as a number)."""
    if path == "/batch_write" and mode in (None, "set"):
        return raw
    if path == "/batch_write" and mode == "add":
        return raw
    return "" if raw is None else str(raw)


def judge_entry(b: calc.Book, path: str, e: dict, raw=None, mode=None, reapply: bool = False) -> dict:
    """Apply one journaled write to `b` and compare with Excel's echo, then
    adopt Excel's result. → {"cause": None | str, ...detail}."""
    sheet, col, row = e["sheet"], str(e["col"]).upper(), int(e["row"])
    if sheet not in b._extent:
        return {"cause": "nosheet"}
    kind = e.get("kind")
    mode = e.get("mode") or mode
    if kind == "append":
        mode = None
    value = _request_value(path, raw if raw is not None else e.get("value"), mode)
    out: dict = {"cause": None}
    target = e.get("week") or e.get("date")
    if target and sheet in bookops.DATE_COL:
        found = bookops.find_row(b, sheet, target, ref=e.get("ts"))
        if found != row:
            out = {"cause": "lookup", "what": "%r: book row %s, excel row %s" % (target, found, row)}
    xb, xa = e.get("before") or "", e.get("after") or ""
    try:
        if xa == "" and str(value or "") != "" and kind in ("write", "append"):
            bookops.apply(b, sheet, col, row, kind, value, mode)
            return {"cause": "blind"}
        before, before_value, after_value, after = bookops.apply(
            b, sheet, col, row, kind, value, None if mode == "set" else mode)
    except Exception as ex:  # noqa: BLE001 — a request the model cannot fold is a finding
        r = {"cause": "backend", "what": ("%s: %s" % (type(ex).__name__, ex))[:160]}
        _adopt(b, sheet, col, row, xa)
        return r
    try:
        if not replay.same(before, xb):
            if reapply or e.get("recovered"):
                # A queue retry whose first attempt reached Excel unjournaled
                # (a set is re-applied without a gap check): Excel already
                # holds the new content, the journal does not. Queue artifact.
                return {"cause": "reapply", "book_before": before[:80], "excel_before": xb[:80]}
            return {"cause": "drift", "what": "cell differed before the write",
                    "book_before": before[:80], "excel_before": xb[:80]}
        if not replay.same(after, xa):
            return {"cause": "backend", "what": "result formula", "before": xb[:60], "value": str(value)[:40],
                    "mode": mode, "book": after[:80], "excel": xa[:80]}
        if out["cause"]:
            return out
        for name, mine, theirs in (("before_value", before_value, e.get("before_value")),
                                   ("after_value", after_value, e.get("after_value"))):
            if theirs is None:
                continue
            s = same_value(mine, theirs)
            if s == "format":
                out = {"cause": "format", "what": name, "book": mine[:40], "excel": str(theirs)[:40]}
            elif s == "":
                return {"cause": "value", "what": name, "book": mine[:40], "excel": str(theirs)[:40],
                        "formula": xa[:60]}
        return out
    finally:
        _adopt(b, sheet, col, row, xa)


def _adopt(b: calc.Book, sheet: str, col: str, row: int, after) -> None:
    try:
        b.set(sheet, calc.col_index(col), row, content_of(after))
    except Exception:  # noqa: BLE001
        pass


def judge(b: Optional[calc.Book], path: str, body: dict, result: dict, entries: list) -> list:
    """Every finding for one request: [{"cause", ...}] with one element per
    judged write (cause None = clean) plus request-level outcomes
    ("dup", "rejected", "excel_fail", "lookup")."""
    if b is None:
        return [{"cause": "nobook"}]
    writes = [e for e in entries if isinstance(e, dict) and e.get("kind") in ("write", "append")
              and "chain" in e and e.get("sheet") and e.get("col") and e.get("row")]
    items = _items(path, body)
    out = []
    for n, e in enumerate(writes):
        k = e.get("item") if e.get("intent") else None
        if k is None:
            k = n
        raw, mode = (items[k][1], items[k][2]) if 0 <= int(k) < len(items) else (None, None)
        if raw is not None and items[k][0] != str(e["col"]).upper():
            raw, mode = None, None                 # positional guess was wrong: use the journal's
        out.append(judge_entry(b, path, e, raw, mode, reapply=bool(body.get("_reapply"))))
    if not isinstance(result, dict):
        return out
    subs = result.get("results") if isinstance(result.get("results"), list) else [result]
    dups = sum(1 for r in subs if isinstance(r, dict) and (r.get("dup") or r.get("skipped")))
    if result.get("skipped") and not subs:
        dups = 1
    out += [{"cause": "dup"}] * dups
    if not result.get("ok") and not writes:
        err = str(result.get("error") or "")
        if err.startswith("date_not_found"):
            sheet, target = body.get("sheet"), body.get("date")
            found = bookops.find_row(b, sheet, target) if sheet in bookops.DATE_COL and target else None
            out.append({"cause": "lookup", "what": "%r: book row %s, excel none" % (target, found)}
                       if found else {"cause": "rejected", "what": err[:80]})
        elif result.get("queued"):
            out.append({"cause": "excel_fail", "what": err[:80]})
        else:
            out.append({"cause": "rejected", "what": err[:80]})
    return out


# Request-level outcomes: counted, never part of `judged`.
NOT_JUDGED = ("dup", "rejected", "excel_fail", "nobook")


class Shadow:
    """Counts and logs for shadow mode. One instance per daemon. Every
    public method swallows its own exceptions: the shadow must never reach
    the request path."""

    def __init__(self, log: str = LOG, counts: str = COUNTS, load=book.load):
        self.log, self.counts_path, self.load = log, counts, load
        self.lock = threading.Lock()
        self.counts: dict = {}
        self.seen: set = set()
        self.flushed: Optional[float] = None
        try:
            with open(counts) as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.counts = d
        except (OSError, ValueError):
            pass

    def begin(self):
        """The book as the journal has it, before the handler runs:
        (book | None, error text | None, ms)."""
        t0 = time.monotonic()
        try:
            return self.load(), None, int((time.monotonic() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            return None, ("%s: %s" % (type(e).__name__, e))[:160], int((time.monotonic() - t0) * 1000)

    def judge(self, path: str, body: dict, result, entries: list, ctx) -> list:
        try:
            if path not in PATHS:
                return []
            b, err, ms = ctx if isinstance(ctx, tuple) else (None, "no context", 0)
            t0 = time.monotonic()
            if err:
                found = [{"cause": "error", "what": err}]
            else:
                try:
                    found = judge(b, path, body, result if isinstance(result, dict) else {}, entries or [])
                except Exception as e:  # noqa: BLE001
                    found = [{"cause": "error", "what": ("%s: %s" % (type(e).__name__, e))[:160]}]
            ms += int((time.monotonic() - t0) * 1000)
            self._count(path, body, found, ms)
            return found
        except Exception:  # noqa: BLE001
            return []

    def failed(self, path: str, body: dict, exc: BaseException) -> None:
        """The handler raised (osascript timeout, Excel not answering)."""
        try:
            if path in PATHS:
                self._count(path, body, [{"cause": "excel_fail", "what": type(exc).__name__}], 0)
        except Exception:  # noqa: BLE001
            pass

    def _count(self, path: str, body: dict, found: list, ms: int) -> None:
        day = _dt.date.today().isoformat()
        with self.lock:
            c = self.counts.setdefault(day, {})
            c["requests"] = c.get("requests", 0) + 1
            c["ms_max"] = max(c.get("ms_max", 0), ms)
            for f in found:
                cause = f.get("cause") or "clean"
                if cause not in NOT_JUDGED:
                    c["judged"] = c.get("judged", 0) + 1
                c[cause] = c.get(cause, 0) + 1
                if f.get("cause") and cause not in ("dup",):
                    self._record(path, body, f)
            if self.flushed is None or time.monotonic() - self.flushed > FLUSH_S:
                self._flush()

    def _record(self, path: str, body: dict, diff: dict) -> None:
        where = "%s@%s" % (body.get("col") or ",".join(i[0] for i in _items(path, body))[:40],
                           body.get("row") or body.get("date") or "")
        key = (path, body.get("sheet"), where, json.dumps(diff, ensure_ascii=False, sort_keys=True))
        if key in self.seen:
            return
        if len(self.seen) >= SEEN_MAX:
            self.seen.clear()
        self.seen.add(key)
        try:
            os.makedirs(os.path.dirname(self.log), exist_ok=True)
            with open(self.log, "a") as f:
                f.write(json.dumps({"ts": _dt.datetime.now().isoformat(timespec="seconds"), "path": path,
                                    "sheet": body.get("sheet"), "where": where, "src": body.get("src"),
                                    **diff}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _flush(self) -> None:
        self.flushed = time.monotonic()
        for d in sorted(self.counts)[:-DAYS_KEPT]:
            del self.counts[d]
        try:
            os.makedirs(os.path.dirname(self.counts_path), exist_ok=True)
            part = self.counts_path + ".part"
            with open(part, "w") as f:
                json.dump(self.counts, f, ensure_ascii=False)
            os.replace(part, self.counts_path)
        except OSError:
            pass

    def state(self) -> dict:
        with self.lock:
            return {"mode": "shadow", "today": dict(self.counts.get(_dt.date.today().isoformat()) or {})}
