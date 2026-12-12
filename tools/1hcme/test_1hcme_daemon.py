"""1hcme → 0s897!X through the daemon (text mode, row from the fetch)."""
import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.fixture(scope="module")
def hm():
    spec = importlib.util.spec_from_file_location("one_hcme_daemon", HERE / "1hcme.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["one_hcme_daemon"] = m
    spec.loader.exec_module(m)
    return m


def test_write_answer_uses_daemon_text_mode(hm, monkeypatch):
    seen = {}

    def fake_bw(sheet, items, *, date=None, row=None, src=None, fallback=True):
        seen.update(sheet=sheet, items=items, row=row, fallback=fallback)
        return {"ok": True, "row": row, "results": items}
    monkeypatch.setattr(hm.neon_excel, "batch_write", fake_bw)
    monkeypatch.setattr(hm, "run_bounded", lambda *a, **k: pytest.fail("raw path must not run"))
    assert hm.write_answer(300, "• calm\n• tired") == "OK: %s!%s300" % (hm.SHEET, hm.HCME_COL)
    assert seen["sheet"] == "0s897" and seen["row"] == 300 and seen["fallback"] is False
    assert seen["items"] == [{"col": hm.HCME_COL, "value": "• calm\n• tired", "mode": "text"}]


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "daemon_unreachable", "fallback": True},
    {"ok": False, "timeout": True, "error": "excel-http timed out"},
    {"ok": False, "error": "echo_mismatch"},
])
def test_write_answer_daemon_failure_raises_and_writes_nothing(hm, monkeypatch, reply):
    monkeypatch.setattr(hm.neon_excel, "batch_write", lambda *a, **k: dict(reply))
    monkeypatch.setattr(hm, "run_bounded", lambda *a, **k: pytest.fail("no raw ix-osa write"))
    with pytest.raises(RuntimeError, match=reply["error"]):
        hm.write_answer(300, "x")


def test_write_answer_queued_is_success(hm, monkeypatch):
    monkeypatch.setattr(hm.neon_excel, "batch_write",
                        lambda *a, **k: {"ok": False, "queued": True, "rid": "r1", "error": "queued: ..."})
    monkeypatch.setattr(hm, "run_bounded", lambda *a, **k: pytest.fail("no raw ix-osa write"))
    assert hm.write_answer(300, "x").startswith("QUEUED: 0s897!X300")


def test_raw_write_script_is_gone(hm):
    assert not hasattr(hm, "build_write_script") and not hasattr(hm, "_as_applescript")
    assert "set value of" not in (HERE / "1hcme.py").read_text()


def test_window_is_thursday_through_wednesday(hm):
    import datetime as dt
    target = dt.date(2026, 10, 22)  # Thursday
    days = hm.window(target, dt.date(2026, 10, 24))
    assert days[0] == dt.date(2026, 10, 15) and days[0].weekday() == 3
    assert days[-1] == dt.date(2026, 10, 21) and days[-1].weekday() == 2


def test_checkin_row_is_the_thursday_that_starts_the_reviewed_week(hm, monkeypatch):
    # 2026-11-05: "should be the last 7 days, not the next 7". The check-in
    # reviewing Th 10/29 - We 11/4 belongs on the 10/29 row (11.1), not on
    # 11/5, whose week is the next 7 days.
    import datetime as dt
    seen = []

    def fake_fetch(dates):
        seen.extend(dates)
        return {i: {"row": d.toordinal(), "cells": {}} for i, d in enumerate(dates)}
    monkeypatch.setattr(hm, "fetch", fake_fetch)
    target, today = dt.date(2026, 11, 5), dt.date(2026, 11, 5)
    dates, recs, prev, trec = hm.load(target, today)
    assert dates[0] == dt.date(2026, 10, 29) and dates[-1] == dt.date(2026, 11, 4)
    assert trec["row"] == dt.date(2026, 10, 29).toordinal()
    assert prev["row"] == dt.date(2026, 10, 22).toordinal()
    assert target not in seen
    assert len(recs) == 7 and recs[6]["row"] == dt.date(2026, 11, 4).toordinal()


def test_week_label_names_the_week_under_review(hm, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(hm, "thursday_for_label", lambda label: dt.date(2026, 10, 29))
    assert hm.resolve_target("11.1", dt.date(2026, 11, 5)) == dt.date(2026, 11, 5)


def _answer(hm, keys):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    with create_pipe_input() as inp:
        inp.send_text(keys)
        with create_app_session(input=inp, output=DummyOutput()):
            return hm.read_answer()


def test_enter_on_empty_line_saves(hm):
    assert _answer(hm, "one\rtwo\r\r") == "one\ntwo"


def test_ctrl_s_saves(hm):
    assert _answer(hm, "one\rtwo\x13") == "one\ntwo"


def test_ctrl_c_aborts(hm):
    assert _answer(hm, "one\x03") == ""


# ── 2026-11-03: 0s897!B display moved m/d/yy -> yyyy.mm.dd ──────────────────
# Both col-B lookups key on the date VALUE (y-m-d), never the displayed text.

def test_fetch_matches_date_value_not_display(hm, monkeypatch):
    """2026-12-12: values come from one excel-http /read_range (the book), no
    AppleScript and no colours. Col B is matched as a date value; numbers
    read as a General cell shows them."""
    import datetime as dt
    long = "Thursday, October 29, 2026 at 12:00:00\u202fAM"
    rows = [["", "Wednesday, October 28, 2026 at 12:00:00\u202fAM", "W"],
            ["11.299999999999999", long, "Th", "go", "Title"] + [""] * 10 + ["7.5"]]
    seen = []
    monkeypatch.setattr(hm.neon_excel, "read_range",
                        lambda sheet, rng: seen.append((sheet, rng)) or {"ok": True, "rows": rows})
    monkeypatch.setattr(hm, "run_bounded", lambda *a, **k: pytest.fail("raw path must not run"))
    recs = hm.fetch([dt.date(2026, 10, 29), dt.date(2026, 10, 30)])
    assert seen == [("0s897", "A2:X600")]
    assert list(recs) == [0] and recs[0]["row"] == 3
    cells = recs[0]["cells"]
    assert cells["A"][0] == "11.3" and cells["E"][0] == "Title" and cells["P"][0] == "7.5"
    assert cells["P"][1:] == (hm.WHITE, hm.BLACK)
    assert hm.paint("x", hm.WHITE, hm.BLACK) == "x"           # plain text, no escape codes
    assert not hasattr(hm, "build_fetch_script") and not hasattr(hm, "IX_OSA")


def test_fetch_failure_is_an_error(hm, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(hm.neon_excel, "read_range", lambda *a, **k: {"ok": False, "error": "no_book"})
    with pytest.raises(RuntimeError, match="no_book"):
        hm.fetch([dt.date(2026, 10, 29)])


def test_thursday_for_label_reads_date_value(hm, monkeypatch):
    """2026-11-25: the label lookup left raw ix-osa for excel-http (more in
    test_1hcme_label.py). Col B is still matched as a date value."""
    import datetime as dt
    rows = [["", "Wednesday, October 28, 2026 at 12:00:00\u202fAM", "W"],
            ["11.1", "Thursday, October 29, 2026 at 12:00:00\u202fAM", "Th"]]
    monkeypatch.setattr(hm.neon_excel, "read_range", lambda sheet, rng: {"ok": True, "rows": rows})
    monkeypatch.setattr(hm, "run_bounded", lambda *a, **k: pytest.fail("raw path must not run"))
    assert hm.thursday_for_label("11.1") == dt.date(2026, 10, 29)
