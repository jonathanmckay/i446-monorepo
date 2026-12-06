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
# openpyxl reads as #VALUE!; they are not migrated.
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
        lbl = Window(FormattedTextControl(label + (" #" if kind == "num" else "")), width=36,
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


def save(period: str, got: dict, saved: dict) -> list:
    """Only fields that changed; a field emptied in the form is a clear."""
    changed = {q: t for q, t in got.items() if answers.clean(t) != saved.get(q, "")}
    return answers.append(KIND, period, changed, "2s-qual", current=saved) if changed else []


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
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.backfill_excel:
        return backfill(a.dry_run)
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
