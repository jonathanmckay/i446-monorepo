"""Neon day view from the ledger alone (Neon off Excel, step 4a — 2026-11-11).

What a reader (dtd /api/summary, janus mobile) shows *alongside* Excel until
the shadow-apply log proves the intraday derivation: Σ and the P..Y point
columns from `rules.derive_day(strict=True)`, per-block 分 from the lock
snapshots the build-order daemon wrote (never from event timestamps — the
ledger's event attribution undercounts P sets and late credits), and the
live block as the residual D − Σlocks, exactly how Excel's G:O formulas
measure it.

Only `derived` is read. `status`/`observed`/`delta` are meaningless intraday:
Excel is observed at 03:50 and 23:55, so mid-day every flow column reports
"mismatch" against a stale 0 (rubber-duck, 2026-11-11).

Never raises. Returns None when the ledger DB does not exist on this host
(the DB lives on Ix only; `ledger.connect()` would otherwise create an empty
one) or the derivation fails, so callers degrade to Excel.

Python 3.9-clean (runs on Ix).
"""
from __future__ import annotations

import datetime as _dt
import os
from typing import Optional

from neon import blocks as _blocks
from neon import ledger, rules

READ_SOURCE_ENV = "NEON_READ_SOURCE"          # "excel" (default) | "ledger"
BLOCK_ORDER = ["卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"]


def read_source() -> str:
    v = (os.environ.get(READ_SOURCE_ENV) or "excel").strip().lower()
    return "ledger" if v == "ledger" else "excel"


def db_present() -> bool:
    return ledger.DB_PATH.exists()


def pending_writes() -> int:
    """Writes excel-http has recorded but not yet applied to Excel (write
    queue, step 4b). While this is > 0 Excel is behind, the daemon refuses
    cell reads, and the ledger's own totals lag by the same writes (they are
    journaled when applied). Readers show it as ⏳n so a frozen number is
    explained. 0 when the queue is off, the daemon is unreachable, or under
    pytest without a faked transport. Never raises."""
    try:
        from neon import excel
        return excel.queue_pending()
    except Exception:  # noqa: BLE001
        return 0


def _round(v: Optional[float]) -> Optional[float]:
    return None if v is None else round(float(v), 3)


def day_view(date_iso: str, conn=None, now: Optional[_dt.datetime] = None,
             with_pending: bool = True) -> Optional[dict]:
    """{"date", "total", "cols": {col: 分}, "blocks": {glyph: 分}, "live_block",
    "unknown": [...], "pending": [...], "through": ts|None, "source": "ledger"}.

    blocks: every locked column at its lock value; the current block (today
    only) at max(0, total − Σlocks); future blocks absent.
    unknown: inputs the ledger never observed (derivation is partial).
    pending: columns with no derivation yet (P before its first ritual set).
    pending_writes (also in the dict): pending_writes() for today, else 0.
    with_pending=False skips that daemon /health call (up to 25 s when the
    daemon is slow): for readers with a short timeout of their own.
    """
    if conn is None and not db_present():
        return None
    # Tests never read the live ledger (same contract as neon.excel's
    # transport guard): without an injected conn, pytest gets None unless
    # NEON_TEST_DB_OK=1.
    if conn is None and os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("NEON_TEST_DB_OK"):
        return None
    own = conn is None
    try:
        c = conn or ledger.connect()
    except Exception:  # noqa: BLE001 — a reader must never fail on the ledger
        return None
    try:
        try:
            day = rules.derive_day(date_iso, c, strict=True)
        except Exception:  # noqa: BLE001
            return None
        cols, unknown, pending = {}, [], []
        for col in rules.POINT_COLS:
            r = day["cols"].get(col) or {}
            d = r.get("derived")
            if d is None:
                pending.append(col)
            else:
                cols[col] = _round(d)
            unknown += r.get("unknown") or []
        total = day["cols"].get("D", {}).get("derived")
        if total is None:
            total = sum(cols.values()) if cols else None
        total = _round(total)

        locks = {}
        for col, glyph in rules.BLOCK_COLS.items():
            b = day["blocks"].get(glyph) or {}
            if b.get("lock") is not None:
                locks[glyph] = _round(b["lock"])
        out_blocks = dict(locks)
        live = None
        today = (now or _dt.datetime.now()).date().isoformat()
        if date_iso == today and total is not None:
            _, live = _blocks.current_block(now)
            if live in BLOCK_ORDER and live not in locks:
                resid = max(0.0, total - sum(locks.values()))
                out_blocks[live] = 0.0 if resid < 0.01 else _round(resid)   # float dust → 0
            elif live not in BLOCK_ORDER:
                live = None

        row = c.execute("SELECT MAX(ts) FROM events WHERE date=?", (date_iso,)).fetchone()
        through = row[0] if row else None
        # No 03:50 baseline for this date yet: the ledger does not know the
        # row's opening state, so there is no ledger value. Returning 0 here
        # made every reader log a disagreement at midnight (2026-11-12..14:
        # Excel -46 = W -50 + T 4 from the row's formulas, ledger 0) that
        # vanished at 03:50. None → pick() shows Excel and log_reader_diff()
        # stays quiet. Keyed on the baseline, not on "any event" (2026-11-19):
        # a 0n set at 00:15 every night made the first version a no-op.
        if through is None or not ledger.has_baseline(date_iso, c):
            return None
        return {"date": date_iso, "total": total, "cols": cols, "blocks": out_blocks,
                "live_block": live, "unknown": sorted(set(unknown)), "pending": pending,
                "through": through, "source": "ledger",
                "pending_writes": pending_writes() if (with_pending and date_iso == today) else 0}
    finally:
        if own:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def _sheet_row(c, sheet: str, date_iso: str) -> Optional[int]:
    r = c.execute("SELECT row FROM row_dates WHERE sheet=? AND date=? ORDER BY row DESC LIMIT 1",
                  (sheet, date_iso)).fetchone()
    return r[0] if r else None


def _cell(book, sheet: str, col: str, row: int) -> Optional[float]:
    """One strict cell as a float; None when no writer or baseline gave it a
    number, or its formula cannot be evaluated. Never raises."""
    try:
        v = book.get(sheet, col, row)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _sum_cells(book, sheet: str, cols, row: Optional[int]) -> Optional[float]:
    """Σ of the cells that hold a number; None when the row is unknown or
    none of them does."""
    if row is None:
        return None
    vals = [v for v in (_cell(book, sheet, col, row) for col in cols) if v is not None]
    return sum(vals) if vals else None


WATCH_KCAL = ("hcbi", ("U",))                 # calories eaten
WATCH_HCB = ("hcbi", ("Y", "AA"))             # hcbp + hcbc, the day's score
# hcbi Z (from 2026-12-10) is the hcbp 0分!W counts. It was capped at 315 per
# Thu-Wed week until JM removed the cap 2026-12-16; Z is now =Y. Rows without
# Z fall back to Y.
WATCH_HCBP_CAPPED = "Z"
WATCH_SALAT = ("0n", ("AP",))                 # ص
WATCH_HCMP = ("0n", ("AQ", "AR", "AS"))       # o314 + 冥想 + 其他人, minutes


def watch_view(date_iso: str, conn=None) -> Optional[dict]:
    """The neg1n watch's numbers from the ledger alone (2026-11-22, replaces
    the xlwings-built .points-cache.json, which stopped carrying them on
    2026-10-08): {"points", "calories", "hcbp_hcbc", "prayers", "hcmp_minutes",
    "through"}, each None when the ledger has no value for it.

    points is day_view's Σ. The rest are strict cells (rules._Book): what
    writers sent through the daemon on top of the 03:50 baseline, formulas
    re-evaluated here, so an edit typed into Excel is not seen. calories is
    None until something is eaten (the old cache's rule); hcmp_minutes is 0 on
    a known row with nothing logged.

    No daemon call and no Excel call. None when the DB is absent or the day
    has no 0分 baseline yet (00:00 to 03:50). Never raises."""
    if conn is None and not db_present():
        return None
    if conn is None and os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("NEON_TEST_DB_OK"):
        return None
    own = conn is None
    try:
        c = conn or ledger.connect()
    except Exception:  # noqa: BLE001
        return None
    try:
        day = day_view(date_iso, conn=c, with_pending=False)
        if day is None:
            return None
        out = {"points": day.get("total"), "through": day.get("through"),
               "calories": None, "hcbp_hcbc": None, "prayers": None, "hcmp_minutes": None}
        try:
            book = rules._Book(c, True)
            rows = {s: _sheet_row(c, s, date_iso) for s in ("hcbi", "0n")}
            kcal = _sum_cells(book, WATCH_KCAL[0], WATCH_KCAL[1], rows["hcbi"])
            out["calories"] = kcal if kcal is not None and kcal > 0 else None
            cols = WATCH_HCB[1]
            if rows["hcbi"] is not None and _cell(book, "hcbi", WATCH_HCBP_CAPPED, rows["hcbi"]) is not None:
                cols = tuple(WATCH_HCBP_CAPPED if c == "Y" else c for c in cols)
            out["hcbp_hcbc"] = _sum_cells(book, WATCH_HCB[0], cols, rows["hcbi"])
            out["prayers"] = _sum_cells(book, WATCH_SALAT[0], WATCH_SALAT[1], rows["0n"])
            hcmp = _sum_cells(book, WATCH_HCMP[0], WATCH_HCMP[1], rows["0n"])
            out["hcmp_minutes"] = hcmp if hcmp is not None else (0.0 if rows["0n"] is not None else None)
        except Exception:  # noqa: BLE001 — points still stand
            pass
        return out
    finally:
        if own:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def pick(excel_value, ledger_value):
    """The value a reader shows, by NEON_READ_SOURCE. Excel wins by default;
    with "ledger" the ledger value is shown when it exists, else Excel."""
    if read_source() == "ledger" and ledger_value is not None:
        return ledger_value
    return excel_value


READER_DIFF_LOG = os.path.expanduser("~/.cache/neon-rules/reader-diff.jsonl")
_last_logged: dict = {}


def log_reader_diff(reader: str, date_iso: str, excel_value, ledger_value) -> bool:
    """Journal a reader's Excel-vs-ledger disagreement, once per distinct
    (reader, date, excel, ledger) — dtd recomputes every 45 s, so logging
    every call would be a line a minute. Outside the vault on purpose
    (autopush). Returns True when a line was written."""
    if excel_value is None or ledger_value is None:
        return False
    try:
        if abs(float(excel_value) - float(ledger_value)) <= rules.TOL:
            return False
    except (TypeError, ValueError):
        return False
    key = (reader, date_iso, excel_value, ledger_value)
    if _last_logged.get(reader) == key:
        return False
    _last_logged[reader] = key
    try:
        import json
        os.makedirs(os.path.dirname(READER_DIFF_LOG), exist_ok=True)
        with open(READER_DIFF_LOG, "a") as f:
            f.write(json.dumps({"ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                                "reader": reader, "date": date_iso, "excel": excel_value,
                                "ledger": ledger_value}, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True
