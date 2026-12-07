"""JM 2026-12-07: "when I get 0 points can you surface that for the block?" A
closed scored block whose confirmed G:O cell is 0 now reads a red "0分"
instead of a blank that looked the same as "not read yet"."""
import datetime as dtm
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")
NOW = dtm.datetime(2026, 12, 7, 11, 0, tzinfo=TZ)


def _load(monkeypatch):
    spec = importlib.util.spec_from_file_location("janus_zero_pts", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_zero_pts"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "view_now", lambda: NOW)
    mod.STATE.today_points = 40
    mod.STATE.block_points = {"卯": 3, "辰": 37}
    mod.STATE.block_points_day = NOW.date()
    return mod


def test_closed_zero_block_is_flagged(monkeypatch):
    mod = _load(monkeypatch)
    assert mod._block_zero_closed("巳", 8)          # 08-10 ended, nothing earned


def test_nonzero_current_and_unscored_blocks_are_not(monkeypatch):
    mod = _load(monkeypatch)
    assert not mod._block_zero_closed("辰", 6)      # earned 37
    assert not mod._block_zero_closed("午", 10)     # in progress
    assert not mod._block_zero_closed("子", 22)     # never scored


def test_unread_day_stays_blank(monkeypatch):
    mod = _load(monkeypatch)
    mod.STATE.block_points_day = NOW.date() - dtm.timedelta(days=1)
    assert not mod._block_zero_closed("巳", 8)
    mod.STATE.block_points_day = None
    assert not mod._block_zero_closed("巳", 8)


def test_header_renders_red_zero(monkeypatch):
    mod = _load(monkeypatch)
    frags = mod._compact_block_lines("巳", 8, [], 0, "", is_future=False)
    zeros = [f for f in frags if f[1] == "0分"]
    assert zeros and zeros[0][0] == mod.ZERO_PTS_STYLE
    frags = mod._compact_block_lines("辰", 6, [], 37, "", is_future=False)
    assert not any(f[1] == "0分" for f in frags)
