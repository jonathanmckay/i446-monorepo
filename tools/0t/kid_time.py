#!/usr/bin/env python3
"""kid_time.py: fill the 0n kid-time columns from Toggl at day close.

JM 2026-11-24. xk20 / xk22 / xk26 (minutes with Theo / Ren / Rori) and xk88
(minutes with LX) used to be written only when a card was closed or a live
timer was finished through janus / did-fast. An entry backfilled afterwards
(/auton156, /-1l, /2n fill, the Toggl app) never reached its column: on
2026-11-18 a 41-minute "中文 #xk20" landed nowhere, and xk20 read 1.

Rule, per day and per column:
  * an entry counts for a kid when it carries that kid's tag (any project), or
    is an xk87 / project-less entry named with a kid nickname (熙熙);
  * weight 1.0 on an xk87 or project-less entry, janus_done.INDEPENDENT_RATE
    elsewhere (the kid worked alone while JM did something else);
  * xk88 = minutes of entries on the xk88 project;
  * credit = min(minutes of entries no client has logged yet,
                 max(0, the day's Toggl total - the cell)).
    The first term keeps an entry janus already logged from being paid twice;
    the second keeps a card closed on its "(N)" estimate from being paid again
    when its entry turns up. It never lowers a cell, so bonuses credited live
    stay, and a second run adds nothing.
  * every entry it counted is written to lib/entry_points.py, which is what
    janus's double-credit guard reads, so a later swipe on that row is refused.

Known limit: an estimate-closed card and a different, backfilled session on the
same day yield the larger of the two, not their sum.

plan() is pure. run() does the reads and writes and never raises.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "lib"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import janus_done  # noqa: E402

KIDS = ("xk20", "xk22", "xk26")
SPOUSE = "xk88"
SRC = "0t kid-time"
SWEEP_DAYS = 3          # yesterday and the two days before: late backfills


def _minutes(e: dict) -> float:
    return max(0, int(e.get("duration") or 0)) / 60.0


def _norm(desc) -> str:
    return " ".join(janus_done._ANNOT_RE.sub(" ", str(desc or "")).split()).lower()


def attribute(e: dict, code_of, kid_alias, session_names) -> tuple[dict, bool]:
    """({column: weighted minutes}, untagged teaching session?) for one entry."""
    mins = _minutes(e)
    if mins <= 0:
        return {}, False
    code = (code_of(e.get("project_id")) or "").lower()
    if code == SPOUSE:
        return {SPOUSE: mins}, False
    tags = [str(t).lower() for t in (e.get("tags") or [])]
    kids = [k for k in KIDS if k in tags]
    if not kids and code in ("", "xk87"):
        nick = kid_alias(_norm(e.get("description")))
        if nick in KIDS:
            kids = [nick]
    if kids:
        w = janus_done.kid_weight(code)
        # Both kids present = each kid's column gets the minutes, as the live
        # path does (primary kid + the other kid's tag as a secondary).
        return {k: mins * w for k in kids}, False
    return {}, code == "xk87" and _norm(e.get("description")) in session_names


def plan(entries: list[dict], logged: set, current: dict, code_of, kid_alias,
         session_names) -> dict:
    """{"credits": {col: minutes to add}, "totals": {col: day total},
    "counted": {entry id: minutes}, "untagged": [...]}. `current` maps each
    column to its cell's number; `logged` holds ids a client already logged."""
    totals = {c: 0.0 for c in KIDS + (SPOUSE,)}
    fresh = dict(totals)
    counted: dict = {}
    by_col: dict = {c: [] for c in totals}      # fresh minutes per entry, for the block credit
    untagged: list = []
    for e in entries:
        eid = str(e.get("id"))
        got, teach = attribute(e, code_of, kid_alias, session_names)
        if teach and eid not in logged and round(_minutes(e)) >= 1:
            untagged.append({"id": e.get("id"), "desc": e.get("description"),
                             "minutes": round(_minutes(e))})
        for col, m in got.items():
            totals[col] += m
            if eid not in logged:
                fresh[col] += m
                counted[eid] = round(counted.get(eid, 0) + m)
                by_col[col].append((eid, m))
    credits = {}
    for col in totals:
        room = round(totals[col]) - round(float(current.get(col) or 0))
        add = min(round(fresh[col]), max(0, room))
        if add > 0:
            credits[col] = add
    return {"credits": credits, "totals": {c: round(v) for c, v in totals.items() if v},
            "counted": counted, "untagged": untagged,
            "fresh": {c: v for c, v in by_col.items() if v}}


def _local_start(e: dict):
    try:
        t = dt.datetime.fromisoformat(str(e.get("start") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t).astimezone()


def block_credits(entries: list[dict], fresh: dict, credits: dict, local_start=_local_start) -> dict:
    """{地支 block: 分} for the minutes a run adds (bug 2026-12-19: the sweep
    wrote 0n only, so a closed day's locked block cells never got them and
    janus showed 戌 and 亥 at 0). did-fast's rule: the block the entry ended
    in, or its minutes per block once it is worth more than SPLIT_MIN_POINTS.
    Per column, never more than the cell took (`credits`), earliest first."""
    import neon_blocks as nb
    by_id = {str(e.get("id")): e for e in entries}
    out: dict = {}
    for col, rows in fresh.items():
        left = int(credits.get(col) or 0)
        timed = [(local_start(by_id[i]), i, m) for i, m in rows if i in by_id]
        for start, eid, m in sorted((t for t in timed if t[0] is not None), key=lambda t: t[0]):
            take = min(left, round(m))
            if take <= 0:
                break
            left -= take
            mins = max(1, round(_minutes(by_id[eid])))
            per: dict = {}
            for k in range(mins):
                b = nb.current_block((start + dt.timedelta(minutes=k)).hour)
                per[b] = per.get(b, 0) + 1
            last = nb.current_block((start + dt.timedelta(minutes=mins - 1)).hour)
            if take <= janus_done.SPLIT_MIN_POINTS or len(per) < 2:
                out[last] = out.get(last, 0) + take
                continue
            given = 0
            for b, n in per.items():
                share = take - given if b == last else round(take * n / mins)
                given += share if b != last else 0
                out[b] = out.get(b, 0) + share
    return {b: v for b, v in out.items() if v > 0}


_RESIDUAL = __import__("re").compile(r"\bD\$?\d+|SUM\(", __import__("re").IGNORECASE)


def credit_blocks(day: dt.date, blocks: dict, neon_cols, neon_excel) -> dict:
    """Append `blocks` to the day's 0分 block cells. A cell still holding the
    live "=D-SUM(locked)" residual already counts the minutes (D rose with
    0n), so it is left alone, as did-fast's resolve_past_block_credit does."""
    md, items, skipped = f"{day.month}/{day.day}", [], []
    for b, pts in blocks.items():
        col = neon_cols.col("0分", b)
        resp = neon_excel.read("0分", col, date=md) or {}
        if not resp.get("ok") or _RESIDUAL.search(str(resp.get("formula") or "")):
            skipped.append(b)
            continue
        items.append({"col": col, "value": f"+{pts}"})
    out = {"blocks": {b: v for b, v in blocks.items() if b not in skipped}}
    if skipped:
        out["live_or_unread"] = skipped
    if items:
        res = neon_excel.batch_append("0分", items, date=md, src=SRC + " →" + "".join(out["blocks"]))
        if not (res or {}).get("ok"):
            out["error"] = f"block credit failed: {res}"
    return out


def _cell_number(resp) -> float:
    try:
        return float((resp or {}).get("value") or 0)
    except (TypeError, ValueError):
        return 0.0


def run(day: dt.date, entries: list[dict], dry: bool = False) -> dict:
    """Reconcile one closed day. `entries` are that local day's Toggl entries."""
    try:
        from neon import cols as neon_cols, excel as neon_excel
        from neon.rates import VARIABLE_SESSION_BONUS
        import entry_points
        from mcp.toggl_server.config import PROJECT_NAMES, kid_alias
    except Exception as e:   # noqa: BLE001
        return {"error": f"imports: {e}"}
    md = f"{day.month}/{day.day}"
    try:
        logged = {str(k) for k, v in entry_points.logged_for_day(day).items() if v is not None}
        letters = {c: neon_cols.col("0n", c) for c in KIDS + (SPOUSE,)}
        current = {c: _cell_number(neon_excel.read("0n", letters[c], date=md)) for c in letters}
    except Exception as e:   # noqa: BLE001
        return {"error": f"read: {e}"}
    p = plan(entries, logged, current, PROJECT_NAMES.get, kid_alias, set(VARIABLE_SESSION_BONUS))
    out = {"date": md, "totals": p["totals"], "cells": {c: round(v) for c, v in current.items() if v},
           "credits": p["credits"], "untagged": p["untagged"]}
    if dry:
        out["dry_run"] = True
        return out
    written = {}
    for col, add in p["credits"].items():
        res = neon_excel.append("0n", letters[col], date=md, value=f"+{add}", src=SRC)
        if not (res or {}).get("ok"):
            out["error"] = f"append {col} failed: {res}"
            break
        written[col] = add
    out["written"] = written
    # The same minutes into the blocks they were spent in, only for what the
    # cells took, so a rerun (credits empty) adds nothing.
    if written:
        try:
            blk = credit_blocks(day, block_credits(entries, p["fresh"], written), neon_cols, neon_excel)
            out["blocks"] = blk["blocks"]
            if blk.get("live_or_unread"):
                out["blocks_live_or_unread"] = blk["live_or_unread"]
            if blk.get("error"):
                out["block_error"] = blk["error"]
        except Exception as e:   # noqa: BLE001 -- the minutes landed; never fail the run on the block copy
            out["block_error"] = str(e)
    # Mark what was counted even when the cell already covered it, so janus
    # refuses a second log of the same row. Not on a failed write: a rerun
    # must still see those entries as unlogged.
    if "error" not in out and p["counted"]:
        entry_points.record(day, p["counted"], SRC)
    return out
