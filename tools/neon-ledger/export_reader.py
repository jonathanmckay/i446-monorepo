#!/usr/bin/env python3
"""export_reader: the Neon book as a workbook JM reads (2026-12-19).

JM, 12-19: "retire v12.2, and create a v14 that is effectively an excel
version meant to be read by me so only focused on human readable." So
Neon分v14-export.xlsx stops being a formula-carrying copy of the workbook and
becomes a view: every cell holds its VALUE as the book computes it
(neon.calc), on the styles of a frozen template, with headers frozen, today
marked and the sheets protected against a stray keystroke. Nothing reads it
back. It carries no export stamp, so backport.py refuses it: an edit to this
file goes nowhere. The formula-carrying file for structural edits is made on
demand by export_xlsx.py; the formulas themselves live in the book seed
(rotated by seed_backup below) and the ledger.

How:
  1. load the live book (seed + journal) and evaluate every cell;
  2. open a copy of the TEMPLATE (styles, widths, merges, conditional formats:
     a one-time copy of the last v12.2, kept outside OneDrive), blank every
     cell the book does not hold, set every cell the book holds to its value;
  3. reading aids: frozen header rows and label columns, the view scrolled to
     today, a conditional fill on today's row, retired sheets dropped,
     pictures dropped, sheets protected;
  4. gate: read the result back and compare every cell with the book's
     values. Any difference and nothing is published;
  5. publish with one rename.

  export_reader.py                 export to Neon分v14-export.xlsx
  export_reader.py --out PATH      somewhere else (tests, a look before publishing)
  export_reader.py template --from X.xlsx   (re)take the style template
  export_reader.py seed-backup     dated copy of the book seed, keep 14 days
  export_reader.py status          the last run's log line

Log: ~/.cache/neon-rules/export-v14.jsonl (kind "reader"). Exit 1 when
nothing was published. Python 3.9-clean (runs on Ix).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from neon import book, calc, weeks  # noqa: E402

VAULT_EXCEL = Path.home() / "Library" / "CloudStorage" / "OneDrive-Personal" / "vault-excel"
OUT = VAULT_EXCEL / "Neon分v14-export.xlsx"
SHARE = Path.home() / ".local/share/neon"
TEMPLATE = Path(os.environ.get("NEON_V14_TEMPLATE") or SHARE / "v14-template.xlsx")
SEED_BACKUPS = SHARE / "backups" / "seed"
SEED_DAYS_KEPT = 14
LOG = Path(os.environ.get("NEON_EXPORT_LOG") or Path.home() / ".cache/neon-rules/export-v14.jsonl")

DROP_SHEETS = ("分ledger", "m5x2-old")      # retired; the ledger is neon.db
FIRST_SHEET = "0分"
TODAY_FILL = "FFF2B3"
ROWS_ABOVE_TODAY = 12                       # context kept above today's row
# openpyxl writes these as error cells; anything else calc can produce
# (#CIRC!) is written as text.
MIN_DATE_SERIAL = 36526                      # 2000-01-01
WEEK_LABEL = re.compile(r"^\d{1,2}\.\d$")
XLSX_ERRORS = ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A")


def _cellname(k) -> str:
    return "%s!%s%d" % (k[0], calc.col_letter(k[1]), k[2])


def values(live) -> dict:
    """{(sheet, col, row): value} for every cell the book holds or an array
    formula spills into. Formulas are evaluated; an integral float is an int
    (5, not 5.0); None and "" are left out (an empty cell)."""
    out = {}
    for k in set(live.cells) | set(live.arrays or {}):
        if k[0] in DROP_SHEETS:
            continue
        c = live.cells.get(k)
        is_f = isinstance(c, str) and c.startswith("=") and len(c) > 1
        v = live.value(*k) if (is_f or c is None) else c
        if v is None or v == "":
            continue
        if isinstance(v, bool):
            pass
        elif isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
            v = int(v)
        out[k] = v
    return out


def _put(cell, v) -> None:
    if isinstance(v, calc.Err):
        cell.value = v.code
        cell.data_type = "e" if v.code in XLSX_ERRORS else "s"
    elif isinstance(v, str):
        cell.value = v
        cell.data_type = "s"                 # "=..." text stays text, never a formula
    else:
        cell.value = v


def first_data_row(live, sheet: str) -> tuple:
    """(label column index, first row whose label cell is a number) for a
    dated or weekly sheet, else (None, None)."""
    letter = book.DATE_COL.get(sheet) or book.WEEK_COL.get(sheet)
    if not letter:
        return None, None
    col = calc.col_index(letter)
    weekly = sheet in book.WEEK_COL
    rows = sorted(r for (s, c, r) in live.cells if s == sheet and c == col)
    for r in rows:
        v = live.value(sheet, col, r)
        if not isinstance(v, float) or isinstance(v, bool):
            continue
        # a 周 label is M.W ("1.1"), a day is a date serial; a bare number
        # above them (0n!C1 = 2026) is a header value
        if WEEK_LABEL.match(book._text15(v)) if weekly else v > MIN_DATE_SERIAL:
            return col, r
    return col, None


def _aids(wb, live, today: dt.date) -> dict:
    """Frozen panes, the view on today, today's fill, protection. Returns
    {sheet: today's row} for the log."""
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter
    at = {}
    fill = PatternFill(start_color=TODAY_FILL, end_color=TODAY_FILL, fill_type="solid")
    for ws in wb.worksheets:
        ws._images = []                      # the old donuts; openpyxl would re-embed them
        ws._charts = []
        col, first = first_data_row(live, ws.title)
        if first:
            ws.freeze_panes = "%s%d" % (get_column_letter(col + 1), first)
        elif ws.max_row > 1:
            ws.freeze_panes = "A2"
        row = None
        if ws.title in book.WEEK_COL and first:
            row = book.row_for_week(live, ws.title, weeks.fiscal_week_label(today))
            if row:
                at[ws.title] = row
                ws.sheet_view.pane.topLeftCell = "%s%d" % (get_column_letter(col + 1), max(first, row - ROWS_ABOVE_TODAY))
        if ws.title in book.DATE_COL and first:
            row = book.row_for_date(live, ws.title, today)
            letter = get_column_letter(col)
            last = get_column_letter(max(ws.max_column, col))
            ws.conditional_formatting.add(
                "A%d:%s%d" % (first, last, ws.max_row),
                FormulaRule(formula=["INT($%s%d)=TODAY()" % (letter, first)], fill=fill))
            if row:
                at[ws.title] = row
                top = max(first, row - ROWS_ABOVE_TODAY)
                pane = ws.sheet_view.pane
                if pane is not None:
                    pane.topLeftCell = "%s%d" % (get_column_letter(col + 1), top)
                for sel in ws.sheet_view.selection:
                    sel.activeCell = "%s%d" % (letter, row)
                    sel.sqref = "%s%d" % (letter, row)
        # A view: typing is blocked, looking around is not.
        p = ws.protection
        p.sheet = True
        p.formatColumns = p.formatRows = p.formatCells = False
        p.sort = p.autoFilter = p.selectLockedCells = p.selectUnlockedCells = False
    if FIRST_SHEET in wb.sheetnames:
        wb.active = wb.sheetnames.index(FIRST_SHEET)
        for ws in wb.worksheets:
            ws.sheet_view.tabSelected = ws.title == FIRST_SHEET
    return at


def build(template: Path, live, out: Path, today: dt.date) -> dict:
    """Write the reader to `out`. Returns {"values": {...}, "today_rows": {...}}."""
    import openpyxl
    from openpyxl.cell.cell import MergedCell
    vals = values(live)
    wb = openpyxl.load_workbook(template)
    for name in DROP_SHEETS:
        if name in wb.sheetnames:
            del wb[name]
    by_sheet = {}
    for (s, c, r), v in vals.items():
        by_sheet.setdefault(s, {})[(r, c)] = v
    skipped = []
    for ws in wb.worksheets:
        want = by_sheet.get(ws.title, {})
        for (r, c), cell in list(ws._cells.items()):
            if isinstance(cell, MergedCell):
                continue
            if (r, c) not in want and cell.value is not None:
                cell.value = None            # the template's own data never shows
        for (r, c), v in want.items():
            cell = ws.cell(row=r, column=c)
            if isinstance(cell, MergedCell):
                skipped.append(_cellname((ws.title, c, r)))
                continue
            _put(cell, v)
    for s in by_sheet:
        if s not in wb.sheetnames:
            skipped.append("%s!*" % s)
    today_rows = _aids(wb, live, today)
    now = dt.datetime.now()
    wb.properties.title = "Neon (read-only view of the book, %s)" % now.strftime("%Y-%m-%d %H:%M")
    wb.properties.keywords = "neon-reader"   # never an export id: backport refuses it
    wb.properties.identifier = None
    wb.save(out)
    return {"values": vals, "today_rows": today_rows, "skipped": skipped}


def _norm(v):
    if isinstance(v, calc.Err):
        return ("err", v.code)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", float(v))
    if isinstance(v, str):
        if v in XLSX_ERRORS or v == "#CIRC!":
            return ("err", v)
        return ("s", v)
    return ("?", repr(v))


def _same(x, y) -> bool:
    a, b = _norm(x), _norm(y)
    if a[0] == "n" and b[0] == "n":
        return abs(a[1] - b[1]) <= 1e-9 * max(1.0, abs(b[1]))
    return a == b


def differences(vals: dict, skipped: list, exported: Path, limit: int = 20) -> list:
    """Cells whose value in the file is not the book's (either way)."""
    got, _cached = calc.load_xlsx(exported)
    skip = set(skipped)
    bad = []
    for k in set(vals) | set(got.cells):
        if k[0] in DROP_SHEETS:
            continue
        x, y = vals.get(k), got.cells.get(k)
        if y is None and k[1:] == (1, 1):
            if x is None:
                continue                     # load_xlsx's placeholder for an empty sheet
        if x is None and y is None:
            continue
        if x is not None and _cellname(k) in skip:
            continue
        if x is None or y is None or not _same(x, y):
            bad.append((k, x, y))
    return [{"cell": _cellname(k), "book": repr(x)[:80], "file": repr(y)[:80]}
            for k, x, y in sorted(bad, key=lambda t: str(t[0]))[:limit]]


def excel_has_it_open(out: Path) -> bool:
    """Excel keeps a `~$<name>` owner file beside a workbook it has open."""
    out = Path(out)
    return any(p.name.startswith("~$") and out.name.endswith(p.name[2:].lstrip("$"))
               for p in out.parent.glob("~$*"))


def export(out: Path = OUT, template: Path = None, db_path=None, today: dt.date = None,
           seed_path: Path = None) -> dict:
    t0 = time.time()
    template = Path(template or TEMPLATE)
    out = Path(out)
    today = today or dt.date.today()
    res = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "kind": "reader",
           "template": str(template), "out": str(out), "published": False}
    if not template.exists():
        res["error"] = "no style template at %s (export_reader.py template --from X.xlsx)" % template
        return res
    if out.exists() and excel_has_it_open(out):
        res["error"] = "the export is open in Excel on this Mac; not replacing it"
        res["open"] = True
        return res
    tmp = Path(tempfile.mkdtemp(prefix="neon-reader-"))
    try:
        live = book.load(seed_path, db_path=db_path, today=today) if seed_path else book.load(db_path=db_path, today=today)
        if live is None:
            res["error"] = "no book"
            return res
        copy = tmp / "template.xlsx"
        shutil.copyfile(template, copy)
        built = tmp / "out.xlsx"
        info = build(copy, live, built, today)
        vals = info["values"]
        res.update(through=live.through, writes_applied=live.applied, unknown_writes=len(live.unknown),
                   cells=len(vals), errors=sum(1 for v in vals.values() if isinstance(v, calc.Err)),
                   today_rows=info["today_rows"], skipped=info["skipped"][:20])
        diff = differences(vals, info["skipped"], built)
        if diff:
            res.update(error="exported file differs from the book", differ=diff)
            return res
        part = out.with_name(".neon-export.part")   # a name no Neon picker matches
        shutil.copyfile(built, part)
        os.replace(part, out)
        res.update(published=True, bytes=out.stat().st_size)
        return res
    except Exception as e:  # noqa: BLE001  a failed export must say why, never half-publish
        res["error"] = "%s: %s" % (type(e).__name__, e)
        return res
    finally:
        res["seconds"] = round(time.time() - t0, 1)
        shutil.rmtree(tmp, ignore_errors=True)


def take_template(src: Path, template: Path = None) -> dict:
    """Copy `src` (a workbook with the wanted styles and structure) as the
    style template. Its values never show: build() blanks or replaces every cell."""
    template = Path(template or TEMPLATE)
    template.parent.mkdir(parents=True, exist_ok=True)
    part = template.with_suffix(".part")
    shutil.copyfile(src, part)
    os.replace(part, template)
    return {"template": str(template), "from": str(src), "bytes": template.stat().st_size}


def seed_backup(seed: Path = None, dest: Path = None, keep: int = SEED_DAYS_KEPT, now: dt.datetime = None) -> dict:
    """One dated copy of the book seed per day (the newest of the day wins),
    the last `keep` days. With the ledger DB's nightly copy this is the whole
    book, formulas included, now that no formula-carrying xlsx is published."""
    seed = Path(seed or book.SEED)
    dest = Path(dest or SEED_BACKUPS)
    now = now or dt.datetime.now()
    if not seed.exists():
        return {"backed_up": False, "error": "no seed at %s" % seed}
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / ("book-seed-%s.pickle" % now.strftime("%Y%m%d"))
    part = target.with_suffix(".part")
    shutil.copyfile(seed, part)
    os.replace(part, target)
    kept = sorted(dest.glob("book-seed-*.pickle"))
    for old in kept[:-keep]:
        old.unlink(missing_ok=True)
    return {"backed_up": True, "file": str(target), "kept": min(len(kept), keep)}


def _log(res: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="export", choices=["export", "template", "seed-backup", "status"])
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--template", type=Path, default=TEMPLATE)
    ap.add_argument("--from", dest="src", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        try:
            print(LOG.read_text(encoding="utf-8").strip().splitlines()[-1])
        except (OSError, IndexError):
            print("no export has run")
        return 0
    if args.cmd == "template":
        if not args.src:
            print("template needs --from X.xlsx", file=sys.stderr)
            return 2
        print(json.dumps(take_template(args.src, args.template), ensure_ascii=False))
        return 0
    if args.cmd == "seed-backup":
        res = seed_backup()
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["backed_up"] else 1
    res = export(args.out, args.template)
    _log(res)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["published"] else 1


if __name__ == "__main__":
    sys.exit(main())
