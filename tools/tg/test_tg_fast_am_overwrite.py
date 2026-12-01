"""tg-fast refuses a past-day morning range the shared check flags, unless the
input carried "!!" (toggl_api.am_overwrite_warning, 2026-12-01)."""
import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

SRC = Path(__file__).parent / "tg-fast.py"


@pytest.fixture()
def mod(monkeypatch):
    spec = importlib.util.spec_from_file_location("tg_fast_am", SRC)
    m = importlib.util.module_from_spec(spec)
    sys.modules["tg_fast_am"] = m
    spec.loader.exec_module(m)
    calls = {"trim": 0, "create": 0}

    class _Toggl:
        def am_overwrite_warning(self, s, e):
            return "are you sure? 0800-0830 on 11/30 overwrites 睡觉"

        def trim_range(self, s, e, exclude_ids=None):
            calls["trim"] += 1
            return []

    def _cli(*a):
        calls["create"] += 1
        return "Created: x [id:1]"

    monkeypatch.setattr(m, "_toggl_api", lambda: _Toggl())
    monkeypatch.setattr(m, "_run_cli", _cli)
    m._calls = calls
    return m


def test_past_day_morning_range_is_refused_before_any_write(mod):
    mod._DATE_OVERRIDE = date(2026, 11, 30)
    out = mod.cmd_create_range("1st hci", "hci", [], "08:00", "08:30")
    assert out.startswith("err: are you sure?")
    assert mod._calls == {"trim": 0, "create": 0}


def test_confirm_token_lets_it_through(mod):
    mod._DATE_OVERRIDE = date(2026, 11, 30)
    mod._AM_CONFIRMED = True
    out = mod.cmd_create_range("1st hci", "hci", [], "08:00", "08:30")
    assert "Created" in out and mod._calls == {"trim": 1, "create": 1}


def test_today_is_never_checked(mod):
    out = mod.cmd_create_range("1st hci", "hci", [], "08:00", "08:30")
    assert "Created" in out
