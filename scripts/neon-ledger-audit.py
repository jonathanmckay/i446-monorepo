#!/usr/bin/env python3
"""neon-ledger-audit — verify the Neon points ledger.

The excel-http daemon on ix journals every /append and /write to
~/vault/g245/neon-ledger/YYYY-MM.jsonl with each cell's before/after formula
(see services/excel-http/server.py). This script is the auditor:

  1. Chain replay — for every cell, entry N's before-formula must equal entry
     N-1's after-formula. A break = something wrote to the cell outside the
     daemon (manual edit, stray osascript, sync clobber). Acks reset the
     baseline; fallback entries (daemon was down, before unknown) warn only.
  2. Live check — for cells touched in the last 48h, read the CURRENT formula
     from Excel and compare to the ledger's last after-formula. A mismatch is
     an unjournaled edit that happened since the last daemon write.
     Book primary (2026-12-12): Excel is the book's mirror, so the check
     becomes mirror_check (Excel vs the book, warnings only).
  3. Mirror — RETIRED 2026-11-29. The 分ledger sheet was rewritten here with
     raw AppleScript, outside the daemon; nothing regenerates it any more.
     --mirror-only / --no-mirror are still accepted.

Runs hourly on ix via launchd (com.jm.neon-ledger-audit). Report prepends to
~/vault/g245/neon-ledger-audit.md; exit code 1 when errors were found.

Manual-edit blessing:
  neon-ledger-audit.py --ack '0分!R' --date 7/28 --note 'hand-fixed double credit'
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, "/Users/mckay/i446-monorepo/lib")
from neon import excel  # noqa: E402

LEDGER_DIR = os.path.expanduser("~/vault/g245/neon-ledger")
REPORT = os.path.expanduser("~/vault/g245/neon-ledger-audit.md")
PRIMARY_MARKER = os.path.expanduser("~/.local/share/neon/book-primary")
MAX_ITEMS = 200  # per report section; the ledger JSONL is the full record
BRANCHES = "卯辰巳午未申酉戌亥"


def block_glyph(ts: str) -> str:
    try:
        h = int(ts[11:13])
    except (ValueError, IndexError):
        return ""
    if h < 4 or h > 21:
        return "亥" if h >= 22 else "卯"
    return BRANCHES[(h - 4) // 2]


def ledger_files(now=None):
    now = now or datetime.datetime.now()
    prev = now.replace(day=1) - datetime.timedelta(days=1)
    return [os.path.join(LEDGER_DIR, m.strftime("%Y-%m") + ".jsonl")
            for m in (prev, now)]


def iter_entries(paths):
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue  # torn trailing line from a live append
        except FileNotFoundError:
            continue


def entry_key(e):
    # Row first (2026-10-11): one physical cell was journaled under two keys,
    # '@10/11' by date-addressed writers (block-turnover) and '@r282' by
    # row-addressed ones (ritual -1n), so each key's chain missed the other's
    # writes and logged ~10 false chain breaks a day. The daemon records the
    # resolved row on every entry; date is only the fallback.
    anchor = f"r{e['row']}" if e.get("row") is not None else e.get("date")
    return (e.get("sheet", ""), e.get("col", ""), str(anchor))


def replay(entries):
    """→ (errors, warns, last_after {key: (entry, after)}).

    A break on a cell that a LATER ack blesses is downgraded to a warning —
    the ack is the acknowledgment; without this every acked incident would
    alarm on every audit run forever."""
    errors, warns = [], []
    last = {}
    pending = {}  # key → break messages not yet covered by an ack
    for e in entries:
        key = entry_key(e)
        cell = f"{key[0]}!{key[1]} @{key[2]}"
        prev = last.get(key)
        if e.get("kind") == "ack":
            for msg in pending.pop(key, []):
                warns.append(f"{msg} [acked {e.get('ts')}: {e.get('note')}]")
            last[key] = (e, e.get("after"))
            continue
        if e.get("before") is None and e.get("kind") == "baseline" and prev is None:
            # Nightly reconcile's first sighting of a cell (~135/day): a chain
            # start, not a daemon-down write. Warning on these buried the real
            # fallbacks under ~3,800 lines (2026-11-14). A baseline on a cell
            # the audit HAS seen still warns below.
            pass
        elif e.get("before") is None:  # fallback write, daemon was down
            warns.append(f"{e.get('ts')} {cell}: fallback write (before unknown), src={e.get('src')}")
        elif prev is not None and e["before"] != prev[1]:
            pending.setdefault(key, []).append(
                f"{e.get('ts')} {cell}: chain BREAK — expected before "
                f"`{prev[1]}` but write saw `{e['before']}` (src={e.get('src')})")
        if e.get("after") is not None:
            last[key] = (e, e["after"])
    for msgs in pending.values():
        errors.extend(msgs)
    return errors, warns, last


def live_check(last, hours=48):
    """Compare current Excel formulas to the ledger's last after-formula."""
    errors = []
    cutoff = (datetime.datetime.now() - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
    for (sheet, col, anchor), (e, after) in sorted(last.items()):
        if (e.get("ts") or "") < cutoff:
            continue
        kw = {"date": anchor} if not anchor.startswith("r") else {"row": int(anchor[1:])}
        cur = excel.read(sheet, col, source="excel", **kw)   # the LIVE cell, not the book
        if not cur.get("ok"):
            errors.append(f"{sheet}!{col} @{anchor}: live read failed ({cur.get('error')})")
            continue
        if cur.get("formula", "") != after:
            errors.append(
                f"{sheet}!{col} @{anchor}: LIVE formula `{cur.get('formula')}` != ledger "
                f"`{after}` — unjournaled edit; if deliberate: "
                f"neon-ledger-audit.py --ack '{sheet}!{col}' "
                + (f"--date {anchor}" if not anchor.startswith("r") else f"--row {anchor[1:]}")
                + " --note '<why>'")
    return errors


def book_primary() -> bool:
    """The book is the store (lib/neon/book.py PRIMARY_MARKER); Excel is its mirror."""
    return os.path.exists(PRIMARY_MARKER)


def mirror_check(last, hours=48):
    """Book primary (2026-12-12): Excel is a best-effort copy of the book, so
    the live question is no longer "did someone edit Excel behind the ledger"
    but "does the mirror hold what the book holds". Compares v12.2's formula
    with the BOOK's for the cells written in the last `hours`, never with the
    ledger's last after-formula: a structural reseed (a column inserted in
    1n+, 12-11) leaves row-anchored chains one letter off, and those read as
    unjournaled edits for 48 h. → warnings: lag is reported, never adopted,
    and there is nothing to ack."""
    warns = []
    cutoff = (datetime.datetime.now() - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
    for (sheet, col, anchor), (e, _after) in sorted(last.items()):
        if (e.get("ts") or "") < cutoff:
            continue
        kw = {"date": anchor} if not anchor.startswith("r") else {"row": int(anchor[1:])}
        want = excel.read(sheet, col, **kw)                      # the book
        cur = excel.read(sheet, col, source="excel", **kw)       # the mirror
        if not want.get("ok") or not cur.get("ok"):
            warns.append(f"{sheet}!{col} @{anchor}: mirror not compared "
                         f"(book {want.get('error') or 'ok'}, Excel {cur.get('error') or 'ok'})")
            continue
        if cur.get("formula", "") != want.get("formula", ""):
            warns.append(f"{sheet}!{col} @{anchor}: MIRROR `{cur.get('formula')}` != book "
                         f"`{want.get('formula')}` (v12.2 lags or was typed into; the book is the store)")
    return warns


def refresh_mirror(entries):
    """No-op since 2026-11-29: the 分ledger mirror sheet is retired (it was
    the one raw AppleScript write of Neon cells on a primary path)."""
    print("mirror: 分ledger sheet is retired; nothing written")
    return None


def write_report(errors, warns, n_entries):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    status = "❌ ERRORS" if errors else ("⚠️ warnings" if warns else "✅ clean")
    lines = [f"## {now} — {status} ({n_entries} ledger entries checked, "
             f"{len(errors)} errors, {len(warns)} warnings)", ""]
    items = [f"- ❌ {e}" for e in errors] + [f"- ⚠️ {w}" for w in warns]
    lines += items[:MAX_ITEMS]
    if len(items) > MAX_ITEMS:
        lines.append(f"- … {len(items) - MAX_ITEMS} more; run scripts/neon-ledger-audit.py for the full list")
    lines.append("")
    section = "\n".join(lines)
    try:
        with open(REPORT, encoding="utf-8") as f:
            old = f.read()
    except FileNotFoundError:
        old = "# Neon Ledger Audit\n\nNightly/hourly chain + live checks of ~/vault/g245/neon-ledger/. Newest first.\n\n"
    head, _, tail = old.partition("\n## ")
    # Cap retained history: unbounded prepend grew the report to 14.5 MB by
    # 2026-08-16, which crashes Obsidian's renderer on vault index (found via
    # bisection). Keep the newest MAX_SECTIONS runs; the ledger JSONL remains
    # the full history.
    # 2026-10-11: the cap alone wasn't enough. ~3,000 standing September
    # chain-break errors repeated in every hourly section put 48 runs at
    # 3.8 MB, and each hourly rewrite froze Obsidian again. Only the newest
    # run keeps its item list (capped at MAX_ITEMS); older runs keep just
    # their header line, which carries the counts.
    MAX_SECTIONS = 48
    old_sections = ("## " + tail).split("\n## ") if tail else []
    old_sections = [sec.split("\n", 1)[0].removeprefix("## ") for sec in old_sections]
    kept = "\n".join("## " + h for h in old_sections[:MAX_SECTIONS - 1])
    body = head + "\n" + section + ("\n" + kept if kept else "")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(body)


def do_ack(target, date, row, note, src):
    sheet, _, col = target.partition("!")
    if not sheet or not col or not note:
        sys.exit("usage: --ack 'SHEET!COL' (--date M/D | --row N) --note '<why>'")
    body = {"sheet": sheet, "col": col, "note": note, "src": src or "audit-cli"}
    if date:
        body["date"] = date
    if row:
        body["row"] = int(row)
    out = excel._curl("/ack", body)
    if not out or not out.get("ok"):
        sys.exit(f"ack failed: {out}")
    print(f"acked {sheet}!{col}: baseline now `{out.get('formula')}` (superseded `{out.get('superseded')}`)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mirror-only", action="store_true")
    ap.add_argument("--no-mirror", action="store_true")
    ap.add_argument("--ack", metavar="SHEET!COL")
    ap.add_argument("--date")
    ap.add_argument("--row")
    ap.add_argument("--note")
    ap.add_argument("--src")
    args = ap.parse_args()

    if args.ack:
        return do_ack(args.ack, args.date, args.row, args.note, args.src)

    entries = list(iter_entries(ledger_files()))
    errors, warns = [], []
    if not args.mirror_only:
        errors, warns, last = replay(entries)
        if book_primary():
            # 2026-12-19: the mirror is off and v12.2 retired; there is no
            # second copy to compare. (mirror_check read every recent write
            # back from Excel: ~10,000 forced Excel reads a day.)
            pass
        else:
            errors += live_check(last)
        write_report(errors, warns, len(entries))
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        for w in warns:
            print(f"warn: {w}", file=sys.stderr)
    if not args.no_mirror:
        err = refresh_mirror(entries)
        if err:
            print(err, file=sys.stderr)
            errors.append(err)
    print(f"audit: {len(entries)} entries, {len(errors)} errors, {len(warns)} warnings")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
