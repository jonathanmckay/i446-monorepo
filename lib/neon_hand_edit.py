"""`set SHEET!COL VALUE [M/D]`: a hand edit to a Neon cell, through the daemon.

Typing into Excel is a write the ledger never sees (the strict check fails
that day), and once Excel is gone there is nothing to type into. This is the
replacement, shared by desktop janus and mobile.py's /api/run (which the iOS
app also posts to), JM 2026-11-29.

    set 0n!其他人 3            today's 其他人 cell = 3
    set 0n!AL 60 11/25        by column letter, on 11/25's row
    set hcbi!Y +15            append "+15" to the cell's formula
    set 0分!R =5+10           a whole formula
    set 0n!0l ''              clear the cell
    set hcbi!BH slept badly   prose (written as text)

Sheets addressed by date only (0分, 0n, hcbi): the weekly sheets have their
own review tools. COL is a column letter or the sheet's header for it.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Optional

SHEETS = ("0分", "0n", "hcbi")
_CMD = re.compile(r"^set\s+(%s)!(\S+)\s+(.+?)(?:\s+(\d{1,2}/\d{1,2}))?$" % "|".join(re.escape(s) for s in SHEETS),
                  re.S)
_COL = re.compile(r"^[A-Z]{1,3}$")
_TERM = re.compile(r"^[+-]\d+(?:\.\d+)?$")
_NUM = re.compile(r"^\d+(?:\.\d+)?$")


def parse(text: str, default_day: Optional[dt.date] = None) -> Optional[dict]:
    """→ {"sheet", "col", "value", "mode", "date" (M/D), "shown"} when `text`
    is a hand edit, {"error": ...} when it is one that cannot be run, None
    when it is not one at all (so the caller's ordinary routing takes it)."""
    m = _CMD.match((text or "").strip())
    if not m:
        return None
    sheet, col, raw, md = m.group(1), m.group(2), m.group(3).strip(), m.group(4)
    if not _COL.match(col):
        try:
            from neon import cols
            hit = cols.maybe_col(sheet, col)
            if hit is None:        # headers are stored as typed in the sheet; try a case-insensitive match
                heads = cols._cfg()["sheets"][sheet]["headers"]
                hit = next((v for k, v in heads.items() if k.lower() == col.lower()), None)
        except Exception:  # noqa: BLE001
            hit = None
        if not hit:
            return {"error": f"no column {col!r} on {sheet}; use its header or its letter"}
        col = hit
    day = default_day or dt.date.today()
    md = md or f"{day.month}/{day.day}"
    if raw in ("''", '""'):
        value, mode, shown = "", "set", "cleared"
    elif _TERM.match(raw):
        value, mode, shown = raw, "append", raw          # a term on the end of the cell's formula
    elif _NUM.match(raw):
        f = float(raw)
        value, mode, shown = (int(f) if f.is_integer() else f), "set", raw
    elif raw.startswith("="):
        value, mode, shown = raw, "set", raw
    else:
        value, mode, shown = raw, "text", raw
    return {"sheet": sheet, "col": col, "value": value, "mode": mode, "date": md, "shown": shown}


def apply(edit: dict) -> dict:
    """Run a parsed edit through the daemon. → {"ok", "msg"} or {"ok": False,
    "error"}. Never writes any other way: a failed write is reported."""
    if edit.get("error"):
        return {"ok": False, "error": edit["error"]}
    from neon import excel
    where = f"{edit['sheet']}!{edit['col']} {edit['date']}"
    try:
        r = excel.batch_write(edit["sheet"], [{"col": edit["col"], "value": edit["value"], "mode": edit["mode"]}],
                              date=edit["date"], src=f"hand edit {edit['sheet']}!{edit['col']}", fallback=False)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{where}: not written ({type(e).__name__}: {e})"}
    if excel.is_queued(r):
        return {"ok": True, "msg": f"⏳ {where} ← {edit['shown']} queued (Excel is not answering; it lands on its own)"}
    res = (r.get("results") or [{}])[0] if isinstance(r, dict) else {}
    if not r or not r.get("ok") or not res.get("ok", True):
        return {"ok": False, "error": f"{where}: not written ({(res or {}).get('error') or (r or {}).get('error') or 'daemon unreachable'})"}
    before = res.get("before_value")
    before = "blank" if before in (None, "", "missing value") else before
    after = res.get("value")
    return {"ok": True, "msg": f"{where}: {before} → {'blank' if after in (None, '') else after}"}


def run(text: str, default_day: Optional[dt.date] = None) -> Optional[dict]:
    """parse + apply. None when `text` is not a hand edit."""
    e = parse(text, default_day)
    return None if e is None else apply(e)
