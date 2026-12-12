"""1g_set.py: section bounds, formula-safe clears, daemon writes."""
import importlib.util
import sys
from pathlib import Path

import pytest

_P = Path(__file__).parent / "1g_set.py"
_S = importlib.util.spec_from_file_location("set1g", _P)
s = importlib.util.module_from_spec(_S)
sys.modules["set1g"] = s
_S.loader.exec_module(s)

def _layout(rows: dict) -> dict:
    """rows: {r: (A, D, E, F, G)} → a book holding them → layout_from_book
    (2026-12-12: the scan reads the book's cell contents, not Excel)."""
    from neon import calc
    cells = {}
    for r, vals in rows.items():
        for c, v in zip(s.COLS, vals):
            if v != "":
                cells[("1g", calc.col_index(c), r)] = float(v) if v.isdigit() else v
    return s.layout_from_book(calc.Book(cells))


# Live shape on 2026-10-30: " xk87" with a leading space; s897 is the last
# section and row 46 carries the totals formulas.
LIVE = _layout({
    34: (" xk87", "T", "", "", ""),
    35: ("", "Plan next Spokane outing", "20", "40", "0"),
    38: ("hcmc", "Th", "", "", ""),
    39: ("", "No late night youtube ", "0", "300", "0"),
    41: ("s897", "", "", "", ""),
    42: ("", "Meet with Kelly / family", "20", "40", "0"),
    43: ("", "Coordinate fort dates", "15", "30", ""),
    46: ("", "", "", "=SUM(W5:W9,F21:F22,F35:F36,F39)", "=I46/F46"),
    48: ("", "", "", "", "1"),
})


def test_leading_space_header_matches():
    assert s.section_bounds(LIVE, "xk87") == (34, 38)


def test_last_section_stops_at_totals_row():
    assert s.section_bounds(LIVE, "s897") == (41, 46)
    p = s.plan(LIVE, "s897", [{"text": "Dinner", "fen": 20, "focus": 40}])
    assert set(p["rows"]) == {42, 43}           # 46 and 48 never touched
    assert [it["col"] for it in p["rows"][43]] == ["D", "E", "F"]   # only non-empty cells
    assert all(it["value"] == "" and it["mode"] == "text" for it in p["rows"][43])


def test_goal_writes_and_numbers():
    p = s.plan(LIVE, "xk87", [{"text": " Plan outing ", "fen": "20", "focus": 40.0}])
    assert p["rows"][35] == [{"col": "D", "value": "Plan outing", "mode": "text"},
                             {"col": "E", "value": 20}, {"col": "F", "value": 40}]


def test_too_many_goals_refused():
    with pytest.raises(ValueError, match="only 3 rows"):
        s.plan(LIVE, "xk87", [{"text": t} for t in "abcd"])


def test_missing_section():
    with pytest.raises(LookupError):
        s.plan(LIVE, "zz99", [{"text": "x"}])


def test_m5x2_alias():
    lay = _layout({13: ("m5c7", "M", "", "150", ""), 17: ("hcmp", "", "", "", "")})
    assert s.plan(lay, "m5x2", [{"text": "x"}])["header"] == 13


def test_apply_one_batch_write_per_row(monkeypatch):
    calls = []
    monkeypatch.setattr(s.neon_excel, "batch_write",
                        lambda sheet, items, *, row=None, date=None, src=None, fallback=True:
                        calls.append((sheet, row, src, fallback)) or {"ok": True})
    p = s.plan(LIVE, "s897", [{"text": "Dinner", "fen": 20, "focus": 40}])
    assert s.apply(p, "s897") == []
    assert calls == [("1g", 42, "1g s897", True), ("1g", 43, "1g s897", True)]


def test_scan_reads_the_book_not_excel(monkeypatch):
    """2026-12-12: formulas come from the book's cell contents; no AppleScript."""
    from neon import calc
    b = calc.Book({("1g", 1, 41): "s897", ("1g", 6, 46): "=SUM(F42:F43)", ("1g", 5, 42): 20.0})
    monkeypatch.setattr(s.neon_excel, "IS_IX", True)
    monkeypatch.setattr(s.neon_book, "load", lambda *a, **k: b)
    lay = s.read_layout()
    assert lay[41]["A"] == "s897" and lay[46]["F"] == "=SUM(F42:F43)" and lay[42]["E"] == "20"
    assert lay[1] == {"A": "", "D": "", "E": "", "F": "", "G": ""} and len(lay) == s.SCAN_ROWS
    src = _P.read_text()
    assert "IX_OSA" not in src and "Microsoft Excel" not in src and not hasattr(s, "scan_script")


def test_scan_without_a_book_is_an_error(monkeypatch):
    monkeypatch.setattr(s.neon_excel, "IS_IX", True)
    monkeypatch.setattr(s.neon_book, "load", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="no Neon book"):
        s.read_layout()


def test_off_ix_the_scan_asks_ix(monkeypatch):
    seen = []

    def run(argv, **k):
        seen.append(argv)
        return type("P", (), {"returncode": 0, "stdout": '{"41": {"A": "s897", "D": "", "E": "", "F": "", "G": ""}}',
                              "stderr": ""})()
    monkeypatch.setattr(s.neon_excel, "IS_IX", False)
    monkeypatch.setattr(s.subprocess, "run", run)
    assert s.read_layout() == {41: {"A": "s897", "D": "", "E": "", "F": "", "G": ""}}
    assert seen[0][0] == "ssh" and seen[0][-1].endswith("1g_set.py --layout")
