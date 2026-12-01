"""did-fast refuses a past-day morning range item the shared check flags
(toggl_api.am_overwrite_warning, 2026-12-01), before anything is written."""
import importlib.util
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).parent / "did-fast.py"


@pytest.fixture(scope="module")
def df():
    spec = importlib.util.spec_from_file_location("did_fast_am", SRC)
    m = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_am"] = m
    spec.loader.exec_module(m)
    return m


def _item(name, tr, td):
    return SimpleNamespace(name=name, time_range=tr, target_date=td, tag_companion_of=None)


def test_flagged_range_item_becomes_a_refusal(df, monkeypatch):
    seen = []

    class _Toggl:
        def am_overwrite_warning(self, s, e, now=None, entries=None):
            seen.append((s.hour, s.minute, e.hour, e.minute, s.date()))
            return "are you sure? x"

    monkeypatch.setattr(df, "_toggl_api", lambda: _Toggl())
    monkeypatch.setattr(df._daytime, "today", lambda: date(2026, 12, 1))
    out = df.am_overwrite_refusals([_item("1st hci", ("0800", "0830"), "11/30"),
                                    _item("no range", None, "11/30"),
                                    _item("today", ("0800", "0830"), "12/1")])
    assert out == [{"name": "1st hci", "step": "refused", "reason": "are you sure? x"}]
    assert seen == [(8, 0, 8, 30, date(2026, 11, 30))]


def test_a_broken_check_never_blocks(df, monkeypatch):
    def _boom():
        raise RuntimeError("toggl down")

    monkeypatch.setattr(df, "_toggl_api", _boom)
    monkeypatch.setattr(df._daytime, "today", lambda: date(2026, 12, 1))
    assert df.am_overwrite_refusals([_item("1st hci", ("0800", "0830"), "11/30")]) == []
