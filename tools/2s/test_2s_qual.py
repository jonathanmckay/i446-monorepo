"""tools/2s/2s-qual.py: Excel row mapping, backfill guard, form save diff."""
import datetime as dt
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "lib"))
import answers  # noqa: E402

_s = importlib.util.spec_from_file_location("q2s", HERE / "2s-qual.py")
q2s = importlib.util.module_from_spec(_s)
_s.loader.exec_module(q2s)


def _row(**cols):
    r = [None] * 26
    for i, v in cols.items():
        r[int(i[1:])] = v
    return tuple(r)


def test_rows_map_by_column_and_drop_excel_errors_and_images():
    rows = [_row(c0=2025, c1=1, c2="Maybe, Microsoft?\xa0", c13="#VALUE!", c14=8.5, c16=7.0249999999, c23="• 30%")]
    assert q2s.rows_to_answers(rows) == {"2025-01": {"title": "Maybe, Microsoft?", "high": "8.5",
                                                     "avg": "7.025", "notes": "• 30%"}}


def test_default_period_is_the_last_completed_label_month():
    assert q2s.default_period(dt.date(2026, 12, 6)) == "2026-11"
    assert q2s.parse_period("2026-9", dt.date(2026, 12, 6)) == "2026-09"


def test_backfill_refuses_a_second_import(tmp_path, monkeypatch):
    monkeypatch.setattr(answers, "JOURNAL_DIR", tmp_path)
    monkeypatch.setattr(q2s, "excel_rows", lambda: {"2026-11": {"title": "x"}})
    assert q2s.backfill(False) == 0
    assert q2s.backfill(False) == 2
    e = next(answers.iter_journal(answers.journal_files(tmp_path)))
    assert e["ts"].startswith("2026-11-01T00:00:00") and e["src"] == "excel-backfill"


def test_survey_edit_beats_the_backfill(tmp_path, monkeypatch):
    monkeypatch.setattr(answers, "JOURNAL_DIR", tmp_path)
    monkeypatch.setattr(q2s, "excel_rows", lambda: {"2026-11": {"title": "excel"}})
    q2s.backfill(False)
    saved = answers.latest("2s").get("2026-11", {})
    q2s.save("2026-11", {"title": "edited", "highlight": ""}, saved)
    assert answers.latest("2s")["2026-11"] == {"title": "edited"}
