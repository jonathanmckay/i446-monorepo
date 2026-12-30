#!/usr/bin/env python3
"""Journaled cell writes to one row of a Neon review sheet, for skills.

The weekly review skills (/1i9, /1m5x2, /1s897) used to pipe hand-filled
AppleScript through ix-osa.sh, which bypasses the neon ledger. This CLI is
their write step: it resolves and verifies the row, then sends every cell in
one excel-http /batch_write (Neon-off-Excel step 2c deferred items,
2026-10-30). Numbers stay numbers; prose goes as mode "text" (never a
formula, newlines kept).

    neon-review-write.py --sheet i9+m5x2 --row 44 --label 10.3 --src 1i9 \
        B=MA D=@/tmp/1i9-done.txt E=@/tmp/1i9-exceed.txt F=2134
    neon-review-write.py --sheet 0s897 --date 2026-10-21 --merge-col Z \
        --src 1s897 Z=340 AA=@/tmp/1s897-aa.txt

Cell specs are COL=value: `@path` reads prose from a file (the safe way to
pass multi-line text), a bare number is written as a number, anything else is
text. --label checks the row's week label (col A by default) before writing;
--merge-col checks that the row is the top of that column's merged range
(read from the v14 export's layout with openpyxl, 2026-12-12; no AppleScript).
Exit 1 on any mismatch, nothing written.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
from neon import excel  # noqa: E402

# Merges are layout, not data: the book holds no merge areas, and v12.2 lags
# the book (2026-12-12). The v14 export is a copy of the workbook's layout
# with the book's contents, rewritten daily, so its merged ranges are v12.2's.
V14_EXPORT = (Path.home() / "Library" / "CloudStorage" / "OneDrive-Personal" / "vault-excel"
              / "Neon分v14-export.xlsx")
IX_EXPORT = "OneDrive/vault-excel/Neon分v14-export.xlsx"       # under Ix's home
COL_RE = re.compile(r"^[A-Z]{1,3}$")


def export_path() -> Path:
    """The v14 export to probe: Ix's own file on Ix, a copy fetched from Ix
    anywhere else. Never another Mac's OneDrive mirror: Straylight's ran days
    behind and holds no copy by design since 2026-12-29. A failed fetch is an
    error, not a reason to read a local file."""
    if socket.gethostname().lower().startswith("ix"):
        return V14_EXPORT
    tmp = Path(tempfile.mkdtemp(prefix="neon-export-")) / V14_EXPORT.name
    try:
        r = subprocess.run(["scp", "-q", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
                            f"ix:{IX_EXPORT}", str(tmp)], capture_output=True, text=True, timeout=60)
        err = (r.stderr or "").strip()[:120] if r.returncode else ""
    except (OSError, subprocess.SubprocessError) as e:
        err = str(e)[:120]
    if err or not tmp.exists():
        raise RuntimeError(f"merge probe failed: could not fetch {V14_EXPORT.name} from ix ({err or 'no file'})")
    return tmp
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
# The daemon runs each /batch_write as one osascript call under a 15 s cap;
# 0s.py found four prose cells per call to be the safe size (2026-10-26).
CHUNK = 4
# A /lookup that lands inside a stalled save gets excel_error; osascript's cap
# is 15 s, so wait out one full stall before the single retry.
LOOKUP_RETRY_WAIT = 15


def parse_cell(spec: str) -> dict:
    col, sep, raw = spec.partition("=")
    col = col.strip().upper()
    if not sep or not COL_RE.match(col):
        raise ValueError(f"bad cell spec {spec!r} (want COL=value)")
    if raw.startswith("@"):
        text = Path(raw[1:]).expanduser().read_text(encoding="utf-8").strip("\n")
        return {"col": col, "value": text, "mode": "text"}
    if NUM_RE.match(raw.strip()):
        n = float(raw)
        return {"col": col, "value": int(n) if n.is_integer() else n}
    return {"col": col, "value": raw, "mode": "text"}


def same_label(got: str, want: str) -> bool:
    """Week labels are formulas like =A43+0.1, so compare as numbers."""
    try:
        return round(float(got), 2) == round(float(want), 2)
    except (TypeError, ValueError):
        return str(got).strip() == str(want).strip()


def mdy(d: dt.date) -> str:
    """M/D/YY: year-aware, so 0s897!B's two Januaries cannot collide."""
    return f"{d.month}/{d.day}/{d:%y}"


def merge_top(sheet: str, col: str, row: int, path: Path | None = None) -> int:
    """First row of the merged range holding col<row>, from the v14 export's
    merged ranges; the row itself when the cell is not merged (Excel's merge
    area of a lone cell is the cell). Read-only. The 0s897 weeks are merged
    over 5, 6 or 7 rows, so the check is not implied by the date."""
    import openpyxl
    from openpyxl.utils import column_index_from_string
    path = path or export_path()
    if not Path(path).exists():
        raise RuntimeError(f"merge probe failed: no {Path(path).name}")
    wb = openpyxl.load_workbook(path)            # merged_cells needs the full (not read-only) load
    try:
        if sheet not in wb.sheetnames:
            raise RuntimeError(f"merge probe failed: no sheet {sheet!r} in {Path(path).name}")
        ci = column_index_from_string(col)
        for m in wb[sheet].merged_cells.ranges:
            if m.min_col <= ci <= m.max_col and m.min_row <= row <= m.max_row:
                return m.min_row
        return row
    finally:
        wb.close()


def write(sheet: str, row: int, cells: list[dict], *, src: str, key: str | None) -> dict:
    """batch_write in chunks, through the daemon only (fallback=False). A
    queued chunk is saved (the daemon applies it when Excel answers) and is
    counted, not reported as a failure: a rerun would write it twice."""
    results, queued = [], 0
    for i in range(0, len(cells), CHUNK):
        r = excel.batch_write(sheet, cells[i:i + CHUNK], row=row, date=key, src=src,
                              fallback=False)
        if excel.is_queued(r):
            queued += 1
            continue
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or r, "written": results}
        results.extend(r.get("results") or [])
    return {"ok": True, "row": row, "results": results, "queued": queued}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="journaled writes to one Neon review-sheet row")
    ap.add_argument("--sheet", required=True)
    tgt = ap.add_mutually_exclusive_group(required=True)
    tgt.add_argument("--row", type=int)
    tgt.add_argument("--date", help="YYYY-MM-DD (row found by the sheet's date column)")
    ap.add_argument("--label", help="expected week label in --label-col; abort if different")
    ap.add_argument("--label-col", default="A")
    ap.add_argument("--merge-col", help="abort unless the row is the top of this column's merge")
    ap.add_argument("--src", required=True, help="ledger label (who wrote it)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("cells", nargs="+", help="COL=value | COL=@file | COL=<number>")
    a = ap.parse_args(argv)

    try:
        cells = [parse_cell(s) for s in a.cells]
    except (ValueError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    key = None
    row = a.row
    if a.date:
        key = mdy(dt.date.fromisoformat(a.date))
        r = excel.lookup(a.sheet, key)
        if not (r and r.get("ok")) and (r is None or r.get("error") == "excel_error"):
            time.sleep(LOOKUP_RETRY_WAIT)
            r = excel.lookup(a.sheet, key)
        if r is None or (not r.get("ok") and r.get("error") != "date_not_found"):
            why = "daemon unreachable" if r is None else f"{r.get('error')}: {r.get('detail', '')}"
            print(f"ERROR: Excel busy/unreachable looking up {key} in {a.sheet} ({why}). "
                  f"Nothing written; re-run.", file=sys.stderr)
            return 1
        row = r.get("row") if r.get("ok") else None
        if not row:
            print(f"ERROR: {key} not found in {a.sheet}", file=sys.stderr)
            return 1
    if a.label:
        got = excel.read(a.sheet, a.label_col, row=row)
        if not got.get("ok"):
            print(f"ERROR: could not read {a.sheet}!{a.label_col}{row}: {got.get('error') or got}",
                  file=sys.stderr)
            return 1
        if not same_label(got.get("value"), a.label):
            print(f"ERROR: {a.sheet}!{a.label_col}{row} is {got.get('value')!r}, expected "
                  f"{a.label!r}. Nothing written.", file=sys.stderr)
            return 1
        key = a.label  # journaled as `week` on label sheets
    if a.merge_col:
        try:
            top = merge_top(a.sheet, a.merge_col.upper(), row)
        except Exception as e:  # noqa: BLE001
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        if top != row:
            print(f"ERROR: {a.sheet}!{a.merge_col}{row} is not the top of its merged range "
                  f"(top row {top}). Nothing written.", file=sys.stderr)
            return 1

    if a.dry_run:
        print(json.dumps({"sheet": a.sheet, "row": row, "key": key, "cells": cells},
                         ensure_ascii=False, indent=1))
        return 0
    r = write(a.sheet, row, cells, src=a.src, key=key)
    if not r["ok"]:
        done = ",".join(x.get("col", "?") for x in r["written"]) or "none"
        print(f"ERROR: {a.sheet} row {row} write failed ({r['error']}); cells already "
              f"written: {done}", file=sys.stderr)
        return 1
    broken = [x.get("col") for x in r["results"] if x.get("chain") == "broken"]
    print(f"{'QUEUED' if r.get('queued') else 'OK'}: {a.sheet} row {row} ← {','.join(c['col'] for c in cells)}"
          + (" (Excel is not answering; the daemon applies it, do not rerun)" if r.get("queued") else "")
          + (f" (chain broken: {','.join(broken)}; cell was edited outside the daemon)"
             if broken else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
