#!/usr/bin/env python3
"""export_xlsx: the ledger's Neon book written back out as a workbook.

2026-11-24, JM: "create a v14 that is a daily back export from the ledger
into neon ... forget about the images, it should just be essentially a
backup." So: Neon分v14-export.xlsx, beside the live workbook, rewritten once
a day from the book (lib/neon/book: the saved workbook's cells + every write the
ledger journaled since). It is an OUTPUT. Nothing reads it and nothing may
write to it; the next run replaces it whole.

The name carries "-export" on purpose. Excel's audit macro (neon-audit
CNeonAudit.cls, IsNeon) and every `Neon分v[\d.]+\.xlsx$` picker in the repo
take a bare "Neon分v14.xlsx" for THE workbook: a cell typed into it would be
journaled as a write to the live one and replayed into the ledger. A hyphen
fails all of them.

How:
  1. copy the saved workbook (never open the file Excel has open) and seed a
     private book from that copy, then replay the ledger onto it: the book is
     exactly "this file + the writes journaled after its save";
  2. open the copy with openpyxl, set every cell whose content the ledger
     changed, save. Number formats, widths and colours survive; pictures and
     the rich-data parts do not (openpyxl drops them, accepted above); formula
     cells carry no cached value, so Excel computes them when the file opens;
  3. gate: read the result back and compare every cell's content with the
     book. Any difference and nothing is published (the previous export stays);
  4. publish with one rename.

  export_xlsx.py                 export to Neon分v14-export.xlsx
  export_xlsx.py --out PATH      somewhere else (tests, dry runs)
  export_xlsx.py status          the last run's log line

Log: ~/.cache/neon-rules/export-v14.jsonl, one line per run. Exit 1 when
nothing was published. Python 3.9-clean (runs on Ix).

Scheduling: a launchd-spawned python on Ix cannot read OneDrive (no Full Disk
Access), an ssh-invoked one can, so the LaunchAgent (com.jm.neon-v14-export,
daily 04:30) runs this over a loopback ssh. See export-v14.sh.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pickle
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from neon import book, calc, ledger  # noqa: E402

# 2026-12-19: Neon分v14-export.xlsx is now the values-only reader
# (export_reader.py), published on the schedule. This file's output is the
# formula-carrying EDIT copy, made on demand for a structural change (a new
# column, a sheet): run it, edit Neon分v14-edit.xlsx in Excel, then
# backport.py diff / apply / reseed. Rows for a new year are appended in the
# book, not here. The styles come from the frozen template, not from v12.2.
VAULT_EXCEL = Path.home() / "Library" / "CloudStorage" / "OneDrive-Personal" / "vault-excel"
OUT = VAULT_EXCEL / "Neon分v14-edit.xlsx"
TEMPLATE = Path(os.environ.get("NEON_V14_TEMPLATE") or Path.home() / ".local/share/neon/v14-template.xlsx")
# What the published export held (write backend 2026-12-12, for the v14
# backport): every cell's content, the newest write folded in, the ledger's
# max events.id read BEFORE the book was loaded (so "nothing journaled since"
# errs towards refusing), and the file's mtime as published. Never beside the
# xlsx: OneDrive would sync it.
BASE = Path(os.environ.get("NEON_V14_BASE") or Path.home() / ".local/share/neon/v14-export-base.pickle")
EDIT_SLACK_S = 2
BASES_KEPT = 30          # one base per published export, by export id
ID_PREFIX = "neon-export:"


def bases_dir(base_path: Path) -> Path:
    return Path(base_path).parent / "v14-bases"


def stamp_of(xlsx: Path) -> str:
    """The export id a file carries (document Keywords / Identifier), or ""."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True)
    try:
        for v in (wb.properties.keywords, wb.properties.identifier):
            if v and str(v).startswith(ID_PREFIX):
                return str(v)[len(ID_PREFIX):]
        return ""
    finally:
        wb.close()


def excel_has_it_open(out: Path) -> bool:
    """Excel keeps a `~$<name>` owner file beside a workbook it has open."""
    out = Path(out)
    return any(p.name.startswith("~$") and out.name.endswith(p.name[2:].lstrip("$"))
               for p in out.parent.glob("~$*"))
LOG = Path(os.environ.get("NEON_EXPORT_LOG") or Path.home() / ".cache/neon-rules/export-v14.jsonl")


def _same(x, y) -> bool:
    if isinstance(x, float) and isinstance(y, float):
        return abs(x - y) <= 1e-9 * max(1.0, abs(y))
    return x == y


def _cell(k) -> str:
    return "%s!%s%d" % (k[0], calc.col_letter(k[1]), k[2])


def changed_cells(live, seed_cells: dict) -> dict:
    """{(sheet, col, row): content or None} for every cell the ledger's
    replay left different from the seeded workbook (None = cleared)."""
    out = {}
    for k in set(live.cells) | set(seed_cells):
        new = live.cells.get(k)
        if not _same(new, seed_cells.get(k)):
            out[k] = new
    return out


def journaled_since(since_iso: str, db_path=None) -> int:
    """How many writes the ledger holds after `since_iso`, by book.py's own
    rule. Raises on any sqlite error: book.writes_since answers [] on one
    (a busy DB, 1 s timeout), and "the workbook plus zero writes" would then
    pass the gate and be published as the ledger's state."""
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return 0
    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=30.0)
    try:
        return conn.execute(
            """SELECT COUNT(*) FROM events WHERE ts > ? AND row IS NOT NULL
                  AND (kind IN (%s) OR jsonl_kind = 'excel-edit')""" % ",".join("?" * len(book._WRITE_KINDS)),
            (since_iso,) + tuple(book._WRITE_KINDS)).fetchone()[0]
    finally:
        conn.close()


def apply_changes(xlsx: Path, changes: dict, out: Path, export_id: str = "") -> None:
    """Set `changes` on a copy of the workbook and save it as `out`, stamped
    with `export_id` so a backport finds the base it was exported from."""
    import openpyxl
    from openpyxl.worksheet.formula import ArrayFormula
    wb = openpyxl.load_workbook(xlsx)
    if export_id:
        wb.properties.keywords = ID_PREFIX + export_id
        wb.properties.identifier = ID_PREFIX + export_id
    for (sheet, col, row), content in changes.items():
        if sheet not in wb.sheetnames:
            continue
        if isinstance(content, calc.Err):
            content = content.code
        elif isinstance(content, float) and content.is_integer() and abs(content) < 1e15:
            content = int(content)               # 5, not 5.0, as Excel stores it
        cell = wb[sheet].cell(row=row, column=col)
        if isinstance(cell.value, ArrayFormula) and isinstance(content, str) and content.startswith("="):
            content = ArrayFormula(ref=cell.value.ref, text=content)   # an array formula stays one
        cell.value = content
    wb.save(out)


def differences(live, exported: Path, limit: int = 20) -> list:
    """Cells whose content in the exported file is not the book's."""
    got, _cached = calc.load_xlsx(exported, today=live.today)
    bad = [(k, live.cells.get(k), got.cells.get(k))
           for k in set(live.cells) | set(got.cells)
           if not _same(live.cells.get(k), got.cells.get(k))]
    return [{"cell": _cell(k), "book": repr(x)[:80], "file": repr(y)[:80]}
            for k, x, y in sorted(bad, key=lambda t: str(t[0]))[:limit]] if bad else []


def max_event_id(db_path=None) -> int:
    p = Path(db_path or ledger.DB_PATH)
    if not p.exists():
        return 0
    conn = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=30.0)
    try:
        return conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    finally:
        conn.close()


def read_base(path: Path = None) -> dict:
    try:
        with open(path or BASE, "rb") as f:
            d = pickle.load(f)
        return d if isinstance(d, dict) and "cells" in d else None
    except (OSError, pickle.UnpicklingError, EOFError):
        return None


def edited_since_export(out: Path, base_path: Path) -> bool:
    """The published file was saved by someone (JM in Excel) after we wrote it."""
    base = read_base(base_path)
    if base is None or base.get("out") != str(out) or not Path(out).exists():
        return False
    return Path(out).stat().st_mtime > float(base.get("out_mtime") or 0) + EDIT_SLACK_S


def save_base(path: Path, live, out: Path, event_id: int, export_id: str = "") -> None:
    """The latest base at `path`, and the same under v14-bases/<export id>
    (the last BASES_KEPT), so a file JM kept open across later exports still
    finds the base it was exported from."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"cells": live.cells, "through": live.through, "max_event_id": event_id, "export_id": export_id,
            "exported": dt.datetime.now().isoformat(timespec="seconds"), "out": str(out),
            "out_mtime": Path(out).stat().st_mtime}
    targets = [path]
    if export_id:
        d = bases_dir(path)
        d.mkdir(parents=True, exist_ok=True)
        targets.append(d / ("%s.pickle" % export_id))
    for t in targets:
        part = t.with_suffix(".part")
        with open(part, "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(part, t)
    if export_id:
        for old in sorted(bases_dir(path).glob("*.pickle"))[:-BASES_KEPT]:
            old.unlink(missing_ok=True)


def export(src: Path = TEMPLATE, out: Path = OUT, db_path=None, base_path: Path = None) -> dict:
    """base_path: where to record what was published (default BASE, but only
    for the real OUT; a test or dry run to another path records nothing)."""
    t0 = time.time()
    res = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "src": str(src), "out": str(out),
           "published": False}
    if base_path is None and Path(out) == OUT:
        base_path = BASE
    # Only once the book is primary: until then v12.2 is where JM edits and
    # v14 is a pure backup, replaced whole as before.
    if base_path is not None and book.book_primary() and excel_has_it_open(Path(out)):
        res["error"] = "the export is open in Excel; not replacing it under JM"
        res["open"] = True
        return res
    if base_path is not None and book.book_primary() and edited_since_export(Path(out), Path(base_path)):
        # JM saved the export in Excel: overwriting it would destroy his edits.
        res["error"] = "the export was edited since it was published; run backport.py diff, then apply or release"
        res["edited"] = True
        return res
    tmp = Path(tempfile.mkdtemp(prefix="neon-export-"))
    try:
        event_id = max_event_id(db_path)
        copy = tmp / "src.xlsx"
        before = Path(src).stat().st_mtime
        shutil.copy2(src, copy)                  # keeps the mtime: the replay starts from it
        if abs(copy.stat().st_mtime - before) > 1 or abs(Path(src).stat().st_mtime - before) > 1:
            res["error"] = "the workbook was saved while it was being copied"
            return res
        seed_path = tmp / "seed.pickle"          # private: never the shared book.SEED
        meta = book.seed(copy, seed_path)
        if book.book_primary():
            # The book is primary: the workbook is only the template (formats,
            # widths). Its last save may lag the journal, so the cells come
            # from the shared book, never from "this save + writes since".
            live = book.load(db_path=db_path, today=dt.date.today())
            res["from"] = "book"
        else:
            live = book.load(seed_path, db_path=db_path, today=dt.date.today())
        if live is None:
            res["error"] = "no book"
            return res
        since = dt.datetime.fromtimestamp(meta["src_mtime"] - book.MARGIN_S).isoformat(timespec="seconds")
        want = 0 if res.get("from") == "book" else journaled_since(since, db_path)
        if live.applied + len(live.unknown) < want:
            res["error"] = "the ledger holds %d writes since %s, the book replayed %d" % (
                want, since, live.applied + len(live.unknown))
            return res
        seed_cells = book.read_seed(seed_path)["cells"]
        changes = changed_cells(live, seed_cells)
        res.update(workbook_saved=meta["saved"], through=live.through, writes_applied=live.applied,
                   cells_changed=len(changes), unknown_writes=len(live.unknown), cells=len(live.cells))
        # A write whose content the journal does not carry cannot be exported;
        # the saved workbook usually has it already. Reported, not fatal: this
        # is a backup, and yesterday's file is a worse one.
        built = tmp / "out.xlsx"
        export_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        apply_changes(copy, changes, built, export_id)
        diff = differences(live, built)
        if diff:
            res.update(error="exported file differs from the book", differ=diff)
            return res
        out = Path(out)
        part = out.with_name(".neon-export.part")   # a name no Neon picker matches
        shutil.copyfile(built, part)
        os.replace(part, out)
        res.update(published=True, bytes=out.stat().st_size)
        if base_path is not None:
            save_base(Path(base_path), live, out, event_id, export_id)
            res["base"] = {"max_event_id": event_id, "through": live.through, "export_id": export_id}
        return res
    except Exception as e:  # noqa: BLE001  a failed backup must say why, never half-publish
        res["error"] = "%s: %s" % (type(e).__name__, e)
        return res
    finally:
        res["seconds"] = round(time.time() - t0, 1)
        shutil.rmtree(tmp, ignore_errors=True)


def _log(res: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="export", choices=["export", "status"])
    ap.add_argument("--src", type=Path, default=TEMPLATE)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        try:
            print(LOG.read_text(encoding="utf-8").strip().splitlines()[-1])
        except (OSError, IndexError):
            print("no export has run")
        return 0
    if args.out.resolve() == args.src.resolve():
        print("refusing to export over the source workbook", file=sys.stderr)
        return 1
    res = export(args.src, args.out)
    _log(res)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["published"] else 1


if __name__ == "__main__":
    sys.exit(main())
