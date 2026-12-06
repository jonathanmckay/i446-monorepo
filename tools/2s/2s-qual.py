#!/usr/bin/env python3
"""2s-qual.py — the monthly 2s survey, off Excel (JM 2026-12-06).

Input is this form, storage is the answers journal (lib/answers.py: JSONL in
~/vault/g245/answers, SQLite index on Ix), rendering is the 5558 dashboard's
/2s page. Replaces the `18-24 2s qual` sheet in 计分卡.

The period is the 4-4-5 label-month (lib/neon/weeks.py), YYYY-MM, the same
month /2s reviews.

Usage:
  2s-qual.py [YYYY-MM]            full-screen form, prefilled with what is saved
  2s-qual.py --show [YYYY-MM]     print a month's answers (default: all months, titles)
  2s-qual.py --from-json F [YYYY-MM]   write answers from a JSON object, no form
  2s-qual.py --backfill-excel [--dry-run]   one-off import of the Excel sheet
  2s-qual.py --backfill-images [--dry-run]  its in-cell pictures, into ~/vault/z_asts
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo/lib"))
import answers  # noqa: E402
from neon import weeks  # noqa: E402

KIND = "2s"
XLSX = Path.home() / "OneDrive/vault-excel/计分卡  2s, 3s.xlsx"
SHEET = "18-24 2s qual"
# Excel column index → question key. 13 (Pic) holds in-cell images, which
# openpyxl reads as #VALUE!; --backfill-images reads them (lib/xlsx_images.py).
EXCEL_COLS = {2: "title", 3: "f693_win", 4: "highlight", 5: "lowlight", 6: "change", 7: "h335",
              8: "xk87", 9: "world_better", 10: "world_worse", 11: "helped", 12: "culture",
              14: "high", 15: "low", 16: "avg", 17: "learnings", 18: "narrative", 23: "notes"}
EXCEL_ERRORS = {"#VALUE!", "#REF!", "#N/A", "#DIV/0!", "#NAME?"}


def default_period(today: _dt.date) -> str:
    y, m = weeks.last_complete_label_month(today)
    return f"{y}-{m:02d}"


def parse_period(arg: str | None, today: _dt.date) -> str:
    if not arg:
        return default_period(today)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", arg)
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise SystemExit(f"bad month {arg!r}: want YYYY-MM")
    return f"{int(m.group(1))}-{int(m.group(2)):02d}"


def _num_text(v) -> str:
    """Excel floats as JM typed them: 7.025 not 7.0249999, 8 not 8.0."""
    f = round(float(v), 3)
    return str(int(f)) if f == int(f) else repr(f).rstrip("0").rstrip(".")


def excel_rows(path: Path = XLSX) -> dict:
    """{period: {q: text}} from the sheet, read-only."""
    import warnings
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(wb[SHEET].iter_rows(values_only=True))
    finally:
        wb.close()
    return rows_to_answers(rows[1:])


def rows_to_answers(rows) -> dict:
    out = {}
    for r in rows:
        try:
            year, month = int(r[0]), int(r[1])
        except (TypeError, ValueError, IndexError):
            continue
        got = {}
        for i, q in EXCEL_COLS.items():
            v = r[i] if i < len(r) else None
            if v is None or (isinstance(v, str) and v.strip() in EXCEL_ERRORS):
                continue
            text = _num_text(v) if isinstance(v, (int, float)) else answers.clean(v)
            if text:
                got[q] = text
        if got:
            out[f"{year}-{month:02d}"] = got
    return out


def backfill(dry: bool) -> int:
    """One-time import. Refuses once any excel-backfill entry exists (on any
    host), and stamps each entry at the start of its month, so a survey edit
    always outranks the Excel text, whenever either was written."""
    if any(e.get("src") == "excel-backfill" for e in answers.iter_journal()):
        print("refused: the Excel sheet was already imported (src excel-backfill in the journal)")
        return 2
    src_rows = excel_rows()
    have = answers.latest(KIND)
    written = 0
    for period in sorted(src_rows):
        todo = {q: t for q, t in src_rows[period].items() if q not in have.get(period, {})}
        if not todo:
            continue
        if dry:
            written += len(todo)
            continue
        written += len(answers.append(KIND, period, todo, "excel-backfill",
                                      ts=f"{period}-01T00:00:00.000000Z", current={}))
    print(f"{'would write' if dry else 'wrote'} {written} answers across {len(src_rows)} months")
    return 0


def run_form(period: str, saved: dict) -> dict | None:
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, ScrollablePane, VSplit, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Frame, TextArea

    qs = answers.questions(KIND, active_only=True)
    areas, rows = {}, []
    for key, label, kind, _active in qs:
        ml = kind == "textml"
        area = TextArea(text=saved.get(key, ""), multiline=ml, height=(3 if ml else 1),
                        wrap_lines=True, style="class:input", scrollbar=ml)
        areas[key] = (area, kind, label)
        tag = " #" if kind == "num" else (" (drag a file)" if kind == "image" else "")
        lbl = Window(FormattedTextControl(label + tag), width=36,
                     style="class:label", dont_extend_width=True)
        rows.append(VSplit([lbl, Window(width=1, char=" "), area]))
    ordered = [(k, areas[k][0], areas[k][1]) for k, *_ in qs]
    last = len(ordered) - 1
    msg = {"text": ""}
    status = Window(FormattedTextControl(
        lambda: msg["text"] or "Enter/Tab next · Tab on last field saves · S-Tab back · ^S save · ^Q cancel"),
        height=1, style="class:status")
    root = HSplit([Frame(ScrollablePane(HSplit(rows)), title=f"2s · {period}"), status])

    def idx(app):
        for i, (_k, a, _kind) in enumerate(ordered):
            if a.control is app.layout.current_control:
                return i
        return None

    def submit(app):
        bad = [lbl for _k, (a, kind, lbl) in areas.items()
               if kind == "num" and a.text.strip() and not _is_num(a.text.strip())]
        if bad:
            msg["text"] = "Not a number: " + ", ".join(bad)
            return
        app.exit(result="submit")

    kb = KeyBindings()

    @kb.add("tab", eager=True)
    def _(e):
        submit(e.app) if idx(e.app) == last else e.app.layout.focus_next()

    @kb.add("s-tab", eager=True)
    def _(e):
        e.app.layout.focus_previous()

    @kb.add("enter", eager=True)
    def _(e):
        i = idx(e.app)
        if i is None:
            return
        if ordered[i][2] == "textml":
            e.current_buffer.insert_text("\n")
        elif i == last:
            submit(e.app)
        else:
            e.app.layout.focus_next()

    @kb.add("escape")
    @kb.add("c-s")
    def _(e):
        submit(e.app)

    @kb.add("c-q")
    @kb.add("c-c")
    def _(e):
        e.app.exit(result=None)

    style = Style([("label", "fg:#7c7c7c"), ("input", "bg:#1b1b1b fg:#cfcfcf"),
                   ("status", "bg:#111111 fg:#00e676"), ("frame.border", "fg:#333333")])
    app = Application(layout=Layout(root, focused_element=ordered[0][1]), key_bindings=kb,
                      full_screen=True, style=style, mouse_support=True)
    app.timeoutlen = 0.05
    if app.run() != "submit":
        return None
    return {k: a.text for k, (a, _kind, _lbl) in areas.items()}


def _is_num(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def ingest_image(period: str, q: str, value: str) -> str:
    """A form or JSON value for an image question → the stored vault path.
    Already-stored paths pass through; anything else is a file path (dragged
    into the terminal, so maybe shell-escaped or quoted) that is copied in."""
    import shlex
    value = value.strip()
    if not value or answers.is_stored_image(value):
        return value
    try:
        parts = shlex.split(value)
    except ValueError:
        parts = [value]
    src = Path(" ".join(parts) if parts else value).expanduser()
    if not src.is_file():
        raise SystemExit(f"{q}: no such file {src}")
    return answers.store_image(KIND, period, q, src.read_bytes(), src.suffix)


def save(period: str, got: dict, saved: dict) -> list:
    """Only fields that changed; a field emptied in the form is a clear.
    Image fields are copied into z_asts first, so the journal never holds a
    path outside the vault."""
    types = {k: t for k, _l, t, _a in answers.questions(KIND)}
    got = dict(got)
    for q, v in list(got.items()):
        if types.get(q) == "image" and answers.clean(v) != saved.get(q, ""):
            got[q] = ingest_image(period, q, v)
    changed = {q: t for q, t in got.items() if answers.clean(t) != saved.get(q, "")}
    return answers.append(KIND, period, changed, "2s-qual", current=saved) if changed else []


# Sheet, column → image question. The qual sheet wins; the quant sheet fills
# empty slots (2024-12..2025-04 are in both, identical but for 2025-02, where
# the quant sheet holds one image in both time columns).
IMAGE_COLS = [("18-24 2s qual", {"N": "pic", "T": "time_overall", "U": "time_other", "V": "points_donut",
                                 "W": "time_daily", "Y": "pic_notes"}),
              ("18-26 2s", {"Q": "time_overall", "R": "time_other", "S": "points_donut", "V": "org_m5c7"})]


def excel_images(path: Path = XLSX) -> list:
    """[(period, q, media part)] in priority order, first per slot wins."""
    import warnings
    import zipfile
    import openpyxl
    import xlsx_images
    z = zipfile.ZipFile(path)
    parts = xlsx_images.sheet_parts(z)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out, seen = [], set()
    try:
        for sheet, cols in IMAGE_COLS:
            rows = {i + 1: r for i, r in enumerate(wb[sheet].iter_rows(max_col=2, values_only=True))}
            for ref, media in sorted(xlsx_images.cell_images(z, parts[sheet]).items()):
                col, row = xlsx_images.split_ref(ref)
                q = cols.get(col)
                ym = rows.get(row)
                if not q or not ym:
                    continue
                try:
                    period = f"{int(ym[0])}-{int(ym[1]):02d}"
                except (TypeError, ValueError):
                    continue
                if (period, q) not in seen:
                    seen.add((period, q))
                    out.append((period, q, media))
    finally:
        wb.close()
    return out


def backfill_images(dry: bool) -> int:
    """Idempotent: a slot with any journal entry is skipped, so a run that
    died halfway is simply run again. File first, journal line second."""
    import zipfile
    have = answers.latest(KIND)
    filled = {(p, q) for p, qs in have.items() for q in qs}
    filled |= {(e["period"], e["q"]) for e in answers.iter_journal() if e["kind"] == KIND}
    todo = [t for t in excel_images() if (t[0], t[1]) not in filled]
    if dry:
        print(f"would import {len(todo)} images")
        return 0
    z = zipfile.ZipFile(XLSX)
    n = 0
    for period, q, media in todo:
        path = answers.store_image(KIND, period, q, z.read(media), media.rsplit(".", 1)[-1])
        answers.append(KIND, period, {q: path}, "excel-backfill-images",
                       ts=f"{period}-01T00:00:00.000000Z", current={})
        n += 1
    print(f"imported {n} images ({len(filled & {(p, q) for p, q, _m in excel_images()})} slots already filled)")
    return 0


def show(period: str | None) -> int:
    data = answers.latest(KIND)
    if period:
        got = data.get(period, {})
        if not got:
            print(f"{period}: no answers")
            return 0
        for key, label, _kind, _a in answers.questions(KIND):
            if key in got:
                print(f"{label}\n  {got[key]}")
        return 0
    for p in sorted(data, reverse=True):
        print(f"{p}  {data[p].get('title', '')}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("period", nargs="?")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--from-json", metavar="FILE")
    ap.add_argument("--backfill-excel", action="store_true")
    ap.add_argument("--backfill-images", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.backfill_excel:
        return backfill(a.dry_run)
    if a.backfill_images:
        return backfill_images(a.dry_run)
    today = _dt.date.today()
    if a.show:
        return show(parse_period(a.period, today) if a.period else None)
    period = parse_period(a.period, today)
    saved = answers.latest(KIND).get(period, {})
    if a.from_json:
        got = json.loads(Path(a.from_json).read_text(encoding="utf-8"))
    else:
        got = run_form(period, saved)
        if got is None:
            print("2s survey cancelled; nothing saved")
            return 1
    wrote = save(period, got, saved)
    print(f"2s {period}: saved {len(wrote)} answer(s)" if wrote else f"2s {period}: no changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
