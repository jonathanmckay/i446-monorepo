"""Writes judged against the book (NEON_WRITE_BACKEND=shadow, 2026-12-12).

Unit tests drive write_backend.judge with hand-made journal entries; the
daemon tests run the real handlers through server._run_write against a fake
Excel that is itself a calc.Book, so a clean shadow means the book and the
AppleScript handlers agree, and the reply must be byte-identical with the
shadow on or off. Nothing here touches Excel, the real ledger or Todoist."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "lib")))

from neon import bookops, calc  # noqa: E402
import write_backend as wb  # noqa: E402

ROW = 321
D = calc.serial(dt.date(2026, 11, 19))


def cells():
    return {("0分", 2, ROW - 1): D - 1, ("0分", 2, ROW): D,
            ("0分", 4, ROW): "=SUM(P321:Y321)", ("0分", 18, ROW): "='0n'!BK324",
            ("0n", 3, 324): D, ("0n", 63, 324): 40.0,
            ("1n+", 2, 50): 11.3, ("1n+", 3, 50): 20.0}


def book():
    return calc.Book(dict(cells()))


def entry(**kw):
    e = {"kind": "append", "sheet": "0分", "col": "R", "row": ROW, "date": "11/19", "value": "+15",
         "before": "='0n'!BK324", "before_value": "40.0", "after": "='0n'!BK324+15", "after_value": "55.0",
         "chain": "ok"}
    e.update(kw)
    return e


# ── judge ────────────────────────────────────────────────────────────────────

def test_clean_append_write_and_batch_modes():
    b = book()
    assert wb.judge(b, "/append", {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15"},
                    {"ok": True}, [entry()]) == [{"cause": None}]
    # /write of a literal: Excel infers a number; values render with ".0"
    e = entry(kind="write", col="P", value="12", before="", before_value="", after="12", after_value="12.0")
    assert wb.judge(b, "/write", {"sheet": "0分", "col": "P", "row": ROW, "value": "12"}, {"ok": True}, [e]) == [
        {"cause": None}]
    # /batch_write: add onto 12, text, and a JSON number set
    body = {"sheet": "0分", "date": "11/19", "writes": [
        {"col": "P", "value": 3, "mode": "add"}, {"col": "Q", "value": "fine", "mode": "text"},
        {"col": "S", "value": 1}]}
    es = [entry(kind="write", col="P", value="3", mode="add", before="12", before_value="12.0",
                after="15", after_value="15.0"),
          entry(kind="write", col="Q", value="fine", mode="text", before="", before_value="", after="fine",
                after_value="fine"),
          entry(kind="write", col="S", value="1", before="", before_value="", after="1", after_value="1.0")]
    assert wb.judge(b, "/batch_write", body, {"ok": True}, es) == [{"cause": None}] * 3


def test_causes():
    b = book()
    req = {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15"}
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(before="=1", after="=1+15")])[0]["cause"] == "drift"
    b = book()
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(after="='0n'!BK324+16")])[0]["cause"] == "backend"
    b = book()
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(after_value="56.0")])[0]["cause"] == "value"
    b = book()
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(after_value="55")])[0]["cause"] == "format"
    b = book()
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(row=ROW - 1, before="", before_value="",
                                                            after="=15", after_value="15.0")])[0]["cause"] == "lookup"
    b = book()
    assert wb.judge(b, "/append", req, {"ok": True}, [entry(after="", after_value="")])[0]["cause"] == "blind"
    b = book()
    got = wb.judge(b, "/append", {**req, "_reapply": True}, {"ok": True}, [entry(before="='0n'!BK324+15")])
    assert got[0]["cause"] == "reapply"
    assert wb.judge(None, "/append", req, {"ok": True}, [entry()]) == [{"cause": "nobook"}]


def test_a_miss_does_not_cascade_excel_is_adopted():
    b = book()
    req = {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15"}
    wb.judge(b, "/append", req, {"ok": True}, [entry(before="=1", after="=1+15", after_value="16.0")])
    assert bookops.read(b, "0分", "R", ROW)[1] == "=1+15"
    nxt = entry(value="+2", before="=1+15", before_value="16.0", after="=1+15+2", after_value="18.0")
    assert wb.judge(b, "/append", {**req, "value": "+2"}, {"ok": True}, [nxt]) == [{"cause": None}]


def test_request_level_outcomes():
    b = book()
    req = {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15"}
    assert wb.judge(b, "/append", req, {"ok": True, "dup": True, "row": ROW}, []) == [{"cause": "dup"}]
    assert wb.judge(b, "/append", req, {"ok": True, "skipped": "applied"}, []) == [{"cause": "dup"}]
    # Excel found no row, the book does: a lookup difference
    got = wb.judge(b, "/append", req, {"ok": False, "error": "date_not_found_or_missing_target"}, [])
    assert got[0]["cause"] == "lookup"
    got = wb.judge(b, "/append", {**req, "date": "1/1"}, {"ok": False, "error": "date_not_found_or_missing_target"}, [])
    assert got[0]["cause"] == "rejected"
    got = wb.judge(b, "/append", req, {"ok": False, "error": "-1712 timed out", "queued": True}, [])
    assert got[0]["cause"] == "excel_fail"
    # a batch with one idem duplicate among its results
    res = {"ok": True, "results": [{"ok": True, "dup": True}, {"ok": True}]}
    got = wb.judge(b, "/batch", {"sheet": "0分", "date": "11/19", "appends": [{"col": "R", "value": "+15"},
                                                                          {"col": "S", "value": "+1"}]},
                   res, [entry(col="S", value="+1", before="", before_value="", after="=1", after_value="1.0")])
    assert [g["cause"] for g in got] == [None, "dup"]


def test_shadow_counts_logs_once_and_never_raises(tmp_path):
    log, counts = tmp_path / "w.jsonl", tmp_path / "c.json"
    sh = wb.Shadow(str(log), str(counts), load=book)
    req = {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15", "src": "t"}
    sh.judge("/append", req, {"ok": True}, [entry()], sh.begin())
    for _ in range(2):
        sh.judge("/append", req, {"ok": True}, [entry(after_value="56.0")], sh.begin())
    sh.judge("/append", req, {"ok": True, "dup": True}, [], sh.begin())
    sh.failed("/append", req, subprocess.TimeoutExpired("osascript", 15))
    t = sh.state()["today"]
    assert (t["requests"], t["judged"], t["clean"], t["value"], t["dup"], t["excel_fail"]) == (5, 3, 1, 2, 1, 1)
    lines = [json.loads(l) for l in log.read_text().splitlines()]
    assert [l["cause"] for l in lines] == ["value", "excel_fail"]        # the repeat is not logged again
    assert json.loads(counts.read_text())

    def boom():
        raise RuntimeError("seed unreadable")
    sh2 = wb.Shadow(str(log), str(tmp_path / "c2.json"), load=boom)
    assert sh2.judge("/append", req, {"ok": True}, [entry()], sh2.begin())[0]["cause"] == "error"
    assert sh2.judge("/append", req, {"ok": True}, [entry()], "garbage")[0]["cause"] == "error"
    assert sh.judge("/read", req, {"ok": True}, [], sh.begin()) == []


# ── the daemon ───────────────────────────────────────────────────────────────

class BookExcel:
    """A fake Excel that IS a calc.Book: it runs the /append and /write
    scripts the real handlers build by applying them with bookops."""

    def __init__(self):
        self.b = book()
        self.up = True

    def osascript(self, script):
        if not self.up:
            raise subprocess.TimeoutExpired("osascript", 15)
        sheet = re.search(r'sheet "([^"]+)"', script).group(1)
        m = re.search(r'cell \("([A-Z]+)(\d+)"\)', script)
        col, row = m.group(1), int(m.group(2))
        if "oldFormula &" not in script:
            v, f = bookops.read(self.b, sheet, col, row)
            return 0, f"{v}\t{f}", ""
        if 'if oldFormula = "" or oldFormula = "0"' in script:
            val = re.search(r'oldFormula & "([^"]*)"', script).group(1)
            out = bookops.apply(self.b, sheet, col, row, "append", val)
        else:
            val = re.search(r'set (?:formula|value) of theCell to "(.*)"\n', script).group(1)
            out = bookops.apply(self.b, sheet, col, row, "write", val)
        return 0, "\t".join(out), ""


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("NEON_DB", str(tmp_path / "neon.db"))
    for k in [k for k in sys.modules if k == "neon" or k.startswith("neon.")]:
        del sys.modules[k]
    spec = importlib.util.spec_from_file_location("excel_http_server_wb", os.path.join(HERE, "server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.LEDGER_DIR = str(tmp_path / "jsonl")
    m.CHAIN_INDEX.clear(); m.IDEM_INDEX.clear(); m.APPLIED.clear()
    m.xl = BookExcel()
    monkeypatch.setattr(m, "osascript", m.xl.osascript)
    monkeypatch.setattr(m, "lookup_row_cached", lambda sheet, d: ROW)
    m.journal_book = {"cells": cells()}           # what the journal says (book.load's view)
    m.WRITE_SHADOW = wb.Shadow(str(tmp_path / "w.jsonl"), str(tmp_path / "c.json"),
                               load=lambda: calc.Book(dict(m.journal_book["cells"])))
    return m


def test_shadow_does_not_change_the_reply_and_judges_clean(srv):
    body = {"sheet": "0分", "col": "R", "date": "11/19", "value": "+15", "src": "t"}
    res = srv._run_write("/append", dict(body))
    assert res["ok"] and res["formula"] == "='0n'!BK324+15" and res["value"] == "55.0"
    t = srv.WRITE_SHADOW.state()["today"]
    assert (t["requests"], t["judged"], t["clean"]) == (1, 1, 1)
    assert srv._CAPTURE.entries is None
    # the same request with the shadow off answers the same bytes
    srv.xl.b = book()
    srv.CHAIN_INDEX.clear()
    srv.LEDGER_DIR += "-off"                    # a fresh journal: the second run starts where the first did
    shadow, srv.WRITE_SHADOW = srv.WRITE_SHADOW, None
    assert srv._run_write("/append", dict(body)) == res
    srv.WRITE_SHADOW = shadow


def test_daemon_shadow_sees_drift_and_write(srv):
    srv.xl.b.set("0分", calc.col_index("R"), ROW, "=7")          # typed into Excel, never journaled
    srv._run_write("/append", {"sheet": "0分", "col": "R", "date": "11/19", "value": "+1"})
    srv._run_write("/write", {"sheet": "0分", "col": "P", "row": ROW, "value": "12"})
    t = srv.WRITE_SHADOW.state()["today"]
    assert (t["judged"], t["drift"], t["clean"]) == (2, 1, 1)


def test_excel_down_counts_excel_fail_and_clears_capture(srv):
    srv.xl.up = False
    with pytest.raises(subprocess.TimeoutExpired):
        srv._run_write("/append", {"sheet": "0分", "col": "R", "date": "11/19", "value": "+1"})
    assert srv._CAPTURE.entries is None
    assert srv.WRITE_SHADOW.state()["today"]["excel_fail"] == 1
    srv.journal({"kind": "baseline", "sheet": "0分", "col": "Z", "row": 1, "after": "x"})   # no capture active


def test_reads_and_other_paths_bypass_the_shadow(srv):
    srv._run_write("/read", {"sheet": "0分", "col": "R", "row": ROW})
    assert srv.WRITE_SHADOW.state()["today"] == {}


def test_health_carries_writes(srv):
    assert srv.WRITE_SHADOW.state()["mode"] == "shadow"
    src = open(os.path.join(HERE, "server.py")).read()
    assert '"writes": WRITE_SHADOW.state()' in src
