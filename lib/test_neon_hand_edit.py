"""lib/neon_hand_edit.py: `set SHEET!COL VALUE [M/D]`, through the daemon only."""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import neon_hand_edit as he  # noqa: E402
from neon import excel  # noqa: E402

D = dt.date(2026, 11, 29)


def test_ordinary_commands_are_not_hand_edits():
    for t in ("coffee @epcn", "set up the tent 1400-1500 @xk87", "+15 @hcbp walk", "set", "set the table",
              "set 1n+!K 20", "settle 0n!AL 60"):
        assert he.parse(t, D) is None, t


def test_value_forms():
    p = lambda t: he.parse(t, D)
    assert p("set 0n!AL 60") == {"sheet": "0n", "col": "AL", "value": 60, "mode": "set", "date": "11/29", "shown": "60"}
    assert p("set 0n!AL 60 11/25")["date"] == "11/25"
    assert (p("set hcbi!Y +15")["value"], p("set hcbi!Y +15")["mode"]) == ("+15", "append")
    assert (p("set 0分!W -7.5")["value"], p("set 0分!W -7.5")["mode"]) == ("-7.5", "append")
    assert (p("set 0分!R =5+10")["value"], p("set 0分!R =5+10")["mode"]) == ("=5+10", "set")
    assert (p("set 0n!AF ''")["value"], p("set 0n!AF ''")["mode"]) == ("", "set")
    prose = p("set hcbi!BH slept badly, twice 11/26")
    assert (prose["value"], prose["mode"], prose["date"]) == ("slept badly, twice", "text", "11/26")
    assert p("set 0n!AL 1.5")["value"] == 1.5


def test_header_resolves_to_its_column(monkeypatch):
    from neon import cols
    monkeypatch.setattr(cols, "_cfg", lambda: {"sheets": {"0n": {"headers": {"其他人": "AS", "0l": "T"}}}})
    assert he.parse("set 0n!其他人 3", D)["col"] == "AS"
    assert he.parse("set 0n!0L 1", D)["col"] == "T"                    # case-insensitive
    assert "no column" in he.parse("set 0n!nosuch 1", D)["error"]


def test_apply_goes_through_the_daemon_with_a_src_and_no_fallback(monkeypatch):
    seen = []

    def bw(sheet, writes, *, date=None, row=None, src=None, fallback=True):
        seen.append((sheet, writes, date, src, fallback))
        return {"ok": True, "row": 334, "results": [{"ok": True, "col": "AL", "before_value": "5.0", "value": "60.0"}]}
    monkeypatch.setattr(excel, "batch_write", bw)
    out = he.run("set 0n!AL 60 11/25", D)
    assert seen == [("0n", [{"col": "AL", "value": 60, "mode": "set"}], "11/25", "hand edit 0n!AL", False)]
    assert out == {"ok": True, "msg": "0n!AL 11/25: 5.0 → 60.0"}


def test_failure_and_queued_replies(monkeypatch):
    monkeypatch.setattr(excel, "batch_write", lambda *a, **k: {"ok": False, "error": "daemon_unreachable", "fallback": True})
    out = he.run("set 0n!AL 60", D)
    assert out["ok"] is False and "not written (daemon_unreachable)" in out["error"]
    monkeypatch.setattr(excel, "batch_write", lambda *a, **k: {"ok": False, "queued": True, "rid": "r"})
    monkeypatch.setattr(excel, "is_queued", lambda r: bool(r.get("queued")))
    assert he.run("set 0n!AL 60", D)["ok"] is True

    def boom(*a, **k):
        raise OSError("ssh died")
    monkeypatch.setattr(excel, "batch_write", boom)
    assert "ssh died" in he.run("set 0n!AL 60", D)["error"]
    assert he.run("coffee", D) is None
