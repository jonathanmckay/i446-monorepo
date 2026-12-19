"""tools/neon-ledger/export_reader.py — Neon分v14-export.xlsx as a values-only
view of the book (2026-12-19)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from neon import book, ledger  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("export_reader", Path(__file__).parent / "export_reader.py")
rd = importlib.util.module_from_spec(_SPEC)
sys.modules["export_reader"] = rd
_SPEC.loader.exec_module(rd)

SAVED = dt.datetime(2026, 11, 22, 7, 50, 45)
TODAY = dt.date(2026, 11, 22)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """A workbook (the template and the seed's source), its seed, an empty ledger."""
    monkeypatch.setattr(book, "PRIMARY_MARKER", tmp_path / "no-marker")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "0分"
    ws["A1"], ws["B1"], ws["P1"], ws["Q1"] = "周", "5^0", "-1₦", "0g"
    for i, day in enumerate((21, 22, 23)):
        r = 2 + i
        ws.cell(row=r, column=2, value=dt.datetime(2026, 11, day)).number_format = "m/d"
        ws.cell(row=r, column=16, value=13)
        ws.cell(row=r, column=17, value="=P%d*2" % r)
    ws["D3"] = "=SUM(P3:Q3)"
    ws["Z3"] = "stale template text"
    n = wb.create_sheet("0n")
    n["C1"], n["C5"] = 2026, dt.datetime(2026, 11, 22)
    w = wb.create_sheet("1n+")
    w["B1"], w["B2"], w["B4"], w["C4"] = 5, "()", 11.3, 1
    wb.create_sheet("分ledger")["A1"] = "ts"
    src = tmp_path / "Neon分v12.2.xlsx"
    wb.save(src)
    os.utime(src, (SAVED.timestamp(), SAVED.timestamp()))
    seed = tmp_path / "seed.pickle"
    book.seed(src, seed)
    dbp = tmp_path / "neon.db"
    ledger.connect(dbp).close()
    monkeypatch.setattr(rd, "LOG", tmp_path / "log.jsonl")
    return {"src": src, "seed": seed, "db": dbp, "tmp": tmp_path}


def _w(dbp, ts, sheet, col, row, after):
    db = ledger.connect(dbp)
    ledger.record({"ts": ts, "kind": "write", "sheet": sheet, "col": col, "row": row, "date": "11/22",
                   "value": after, "before": "", "after": after, "after_value": "", "before_value": "",
                   "src": "t", "chain": "ok"}, db)
    db.commit()
    db.close()


def _export(world, out=None):
    out = out or world["tmp"] / "Neon分v14-export.xlsx"
    return rd.export(out, world["src"], db_path=world["db"], today=TODAY, seed_path=world["seed"]), out


def test_every_formula_is_published_as_its_value(world):
    _w(world["db"], "2026-11-22T09:00:00", "0分", "P", 3, "=13+20")
    res, out = _export(world)
    assert res["published"], res
    ws = openpyxl.load_workbook(out)["0分"]
    assert ws["P3"].value == 33 and ws["Q3"].value == 66 and ws["D3"].value == 99
    assert not any(c.data_type == "f" for row in ws.iter_rows() for c in row), "no formula survives"
    assert ws["B3"].is_date, "the template's date format still shows the serial as a date"


def test_template_data_the_book_does_not_hold_never_shows(world):
    _w(world["db"], "2026-11-22T09:00:00", "0分", "Z", 3, "")      # cleared in the book
    res, out = _export(world)
    assert res["published"], res
    assert openpyxl.load_workbook(out)["0分"]["Z3"].value is None


def test_text_that_starts_with_an_equals_sign_stays_text(world):
    live = book.load(world["seed"], db_path=world["db"], today=TODAY)
    live.cells[("0分", 26, 4)] = 5.0
    vals = rd.values(live)
    assert vals[("0分", 26, 4)] == 5 and isinstance(vals[("0分", 26, 4)], int)
    wb = openpyxl.Workbook()
    c = wb.active["A1"]
    rd._put(c, "=not a formula")
    assert c.data_type == "s" and c.value == "=not a formula"


def test_retired_sheets_are_dropped_and_the_file_is_not_backportable(world):
    res, out = _export(world)
    wb = openpyxl.load_workbook(out)
    assert "分ledger" not in wb.sheetnames and wb.sheetnames[0] == "0分"
    assert not str(wb.properties.keywords or "").startswith("neon-export:"), "backport.py must refuse this file"
    assert all(ws.protection.sheet for ws in wb.worksheets)


def test_headers_are_frozen_and_the_view_opens_on_today(world):
    res, out = _export(world)
    wb = openpyxl.load_workbook(out)
    p = wb["0分"].sheet_view.pane
    assert (p.xSplit, p.ySplit, p.state) == (2, 1, "frozen")
    assert res["today_rows"]["0分"] == 3
    n = wb["0n"].sheet_view.pane
    assert n.ySplit == 4, "0n!C1 holds 2026, a header value, not the first day"
    w = wb["1n+"].sheet_view.pane
    assert w.ySplit == 3, "1n+!B1 holds 5, a header value, not the first week"


def test_nothing_is_published_when_the_file_does_not_match_the_book(world, monkeypatch):
    out = world["tmp"] / "Neon分v14-export.xlsx"
    out.write_text("yesterday")
    real = rd.build

    def wrong(template, live, built, today):
        info = real(template, live, built, today)
        wb = openpyxl.load_workbook(built)
        wb["0分"]["P3"].value = 999
        wb.save(built)
        return info
    monkeypatch.setattr(rd, "build", wrong)
    res, _ = _export(world, out)
    assert not res["published"] and res["differ"][0]["cell"] == "0分!P3"
    assert out.read_text() == "yesterday", "the previous export stays"


def test_no_template_is_an_error_not_a_crash(world):
    res = rd.export(world["tmp"] / "o.xlsx", world["tmp"] / "absent.xlsx", db_path=world["db"],
                    today=TODAY, seed_path=world["seed"])
    assert not res["published"] and "no style template" in res["error"]


def test_seed_backup_keeps_one_file_a_day(world):
    dest = world["tmp"] / "seeds"
    for d in range(1, 6):
        rd.seed_backup(world["seed"], dest, keep=3, now=dt.datetime(2026, 12, d, 6, 10))
    rd.seed_backup(world["seed"], dest, keep=3, now=dt.datetime(2026, 12, 5, 8, 10))
    assert sorted(p.name for p in dest.glob("*.pickle")) == [
        "book-seed-20261203.pickle", "book-seed-20261204.pickle", "book-seed-20261205.pickle"]
