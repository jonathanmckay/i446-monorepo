"""Regression tests for neon-ledger-audit replay logic (no Excel, no daemon)."""

import importlib.util
import os

HERE = os.path.dirname(__file__)
spec = importlib.util.spec_from_file_location(
    "neon_ledger_audit", os.path.join(HERE, "neon-ledger-audit.py"))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def E(**kw):
    base = {"ts": "2026-07-28T10:00:00", "kind": "append", "sheet": "0分",
            "col": "R", "row": 207, "date": "7/28", "value": "+10",
            "before": "=1", "after": "=1+10", "src": "test"}
    base.update(kw)
    return base


def test_replay_clean_chain():
    errors, warns, last = audit.replay([
        E(before="=1", after="=1+10"),
        E(before="=1+10", after="=1+10+5"),
    ])
    assert errors == [] and warns == []
    assert last[("0分", "R", "r207")][1] == "=1+10+5"


def test_replay_detects_break():
    errors, _, _ = audit.replay([
        E(before="=1", after="=1+10"),
        E(before="=999", after="=999+5"),  # someone edited the cell in between
    ])
    assert len(errors) == 1 and "chain BREAK" in errors[0]


def test_ack_resets_baseline():
    errors, _, _ = audit.replay([
        E(before="=1", after="=1+10"),
        E(kind="ack", value=None, before="=1+10", after="=999", note="hand fix"),
        E(before="=999", after="=999+5"),
    ])
    assert errors == []


def test_fallback_warns_not_errors():
    errors, warns, last = audit.replay([
        E(before="=1", after="=1+10"),
        E(before=None, after="=1+10+5", fallback=True),
        E(before="=1+10+5", after="=1+10+5+2"),
    ])
    assert errors == [] and len(warns) == 1 and "fallback" in warns[0]


def test_first_baseline_is_silent_and_starts_chain():
    # Nightly reconcile journals a never-seen cell as kind=baseline with
    # before=None; that is a chain start, not a daemon-down fallback.
    errors, warns, last = audit.replay([
        E(kind="baseline", value=None, before=None, after="=0", src="baseline"),
        E(before="=0", after="=0+10"),
    ])
    assert errors == [] and warns == []
    assert last[("0分", "R", "r207")][1] == "=0+10"


def test_baseline_on_seen_cell_still_warns():
    _, warns, _ = audit.replay([
        E(before="=1", after="=1+10"),
        E(kind="baseline", value=None, before=None, after="=7", src="baseline"),
    ])
    assert len(warns) == 1


def test_break_after_baseline_is_an_error():
    errors, _, _ = audit.replay([
        E(kind="baseline", value=None, before=None, after="=0", src="baseline"),
        E(before="=5", after="=5+10"),
    ])
    assert len(errors) == 1 and "chain BREAK" in errors[0]


def test_entry_key_row_fallback():
    assert audit.entry_key({"sheet": "1n+", "col": "AI", "row": 35, "date": None}) == ("1n+", "AI", "r35")


def test_block_glyph():
    assert audit.block_glyph("2026-07-28T10:15:00") == "午"
    assert audit.block_glyph("2026-07-28T04:00:00") == "卯"
    assert audit.block_glyph("2026-07-28T23:30:00") == "亥"
    assert audit.block_glyph("2026-07-28T02:00:00") == "卯"


def test_later_ack_downgrades_earlier_break_to_warning():
    errors, warns, _ = audit.replay([
        E(before="=1", after="=1+10"),
        E(before="=999", after="=999+5"),  # break
        E(kind="ack", value=None, before="=999+5", after="=999+5", note="explained"),
    ])
    assert errors == []
    assert any("chain BREAK" in w and "acked" in w for w in warns)


def test_unacked_break_still_errors():
    errors, _, _ = audit.replay([
        E(before="=1", after="=1+10"),
        E(before="=999", after="=999+5"),
    ])
    assert len(errors) == 1


def test_report_stays_small_with_thousands_of_standing_errors(tmp_path, monkeypatch):
    """2026-10-11: 48 hourly runs x ~3,000 repeated errors = 3.8 MB, which
    froze Obsidian on every rewrite. Older runs collapse to their header."""
    rep = tmp_path / "audit.md"
    monkeypatch.setattr(audit, "REPORT", str(rep))
    errs = [f"chain BREAK number {i} " + "x" * 80 for i in range(3000)]
    for _ in range(60):
        audit.write_report(errs, [], 2979)
    text = rep.read_text()
    assert len(text) < 60_000
    assert text.count("\n## ") == 48
    assert text.count("- ❌") == audit.MAX_ITEMS
    assert "2800 more" in text
    assert "3000 errors, 0 warnings" in text.split("\n## ")[-1]


def test_same_cell_by_date_and_row_is_one_chain():
    """2026-10-11: block-turnover writes 0分!P by date, ritual -1n by row; the
    daemon logs the resolved row on both, so they must share one chain."""
    entries = [
        {"ts": "1", "kind": "write", "sheet": "0分", "col": "P", "date": "10/11", "row": 282, "before": "=0", "after": "=3"},
        {"ts": "2", "kind": "write", "sheet": "0分", "col": "P", "date": None, "row": 282, "before": "=3", "after": "=3+13"},
        {"ts": "3", "kind": "write", "sheet": "0分", "col": "P", "date": "10/11", "row": 282, "before": "=3+13", "after": "=3+13+13"},
    ]
    errors, _, _ = audit.replay(entries)
    assert errors == []


def test_mirror_is_retired_and_writes_nothing(capsys):
    """2026-11-29: the 分ledger mirror was a raw AppleScript write outside the
    daemon. refresh_mirror is a no-op now and the script can start no process."""
    assert audit.refresh_mirror([E(), E()]) is None
    assert capsys.readouterr().out.strip() == "mirror: 分ledger sheet is retired; nothing written"
    assert not hasattr(audit, "subprocess")
    with open(os.path.join(HERE, "neon-ledger-audit.py"), encoding="utf-8") as f:
        src = f.read()
    assert "osascript" not in src.split('"""', 2)[2]
    assert "--mirror-only" in src and "--no-mirror" in src


def test_book_primary_compares_the_mirror_with_the_book_not_the_chain(monkeypatch):
    """2026-12-12: a column inserted in 1n+ and adopted by the reseed left the
    row-anchored chains one letter off; the live check called each such cell
    an unjournaled edit. With the book primary the mirror is judged against
    the book, and a difference is a warning (lag), never an error to ack."""
    import datetime
    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    last = {("1n+", "V", "r54"): (E(ts=now), "=20+19"),        # chain: stale letter
            ("1n+", "W", "r54"): (E(ts=now), "1"),
            ("0分", "R", "7/28"): (E(ts="2026-07-28T10:00:00"), "=1")}   # older than 48 h
    book = {"V": "1", "W": "=20+19"}
    mirror = {"V": "1", "W": "=20"}                              # W lags

    def read(sheet, col, source=None, **kw):
        assert kw == {"row": 54}
        return {"ok": True, "formula": (mirror if source == "excel" else book)[col]}
    monkeypatch.setattr(audit.excel, "read", read)
    warns = audit.mirror_check(last)
    assert len(warns) == 1 and "1n+!W @r54: MIRROR `=20` != book `=20+19`" in warns[0]
    monkeypatch.setattr(audit.excel, "read",
                        lambda sheet, col, source=None, **kw: {"ok": False, "error": "osascript_timeout"}
                        if source == "excel" else {"ok": True, "formula": "1"})
    assert all("not compared" in w and "osascript_timeout" in w for w in audit.mirror_check(last))
