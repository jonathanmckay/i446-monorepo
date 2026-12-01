"""A PM time typed without its 12, for an earlier day, over real morning entries
(2026-12-01: "fall asleep 0900-0945" and "1st hci 0800-0830" logged the next
morning for the evening before, each trimming that morning's entries)."""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))
from toggl_server import toggl_api  # noqa: E402

TZ = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 1, 7, 30, tzinfo=TZ)


def _dt(h, m, day=30):
    return datetime(2026, 11, day, h, m, tzinfo=TZ)


def _e(desc, h1, m1, h2, m2):
    return {"description": desc, "start": _dt(h1, m1).isoformat(), "stop": _dt(h2, m2).isoformat()}


MORNING = [_e("睡觉", 8, 0, 8, 42), _e("wake up", 8, 42, 9, 16), _e("-1g", 20, 1, 20, 1)]


def test_warns_when_morning_is_taken_and_evening_is_empty():
    w = toggl_api.am_overwrite_warning(_dt(8, 0), _dt(8, 30), now=NOW, entries=MORNING)
    assert w and w.startswith("are you sure?")
    assert "睡觉" in w and "2000-2030" in w and toggl_api.AM_CONFIRM_TOKEN in w


def test_quiet_when_the_evening_slot_is_already_logged():
    entries = MORNING + [_e("stuart call", 19, 30, 20, 10)]
    assert toggl_api.am_overwrite_warning(_dt(8, 0), _dt(8, 30), now=NOW, entries=entries) is None


def test_quiet_when_nothing_is_overwritten():
    assert toggl_api.am_overwrite_warning(_dt(6, 0), _dt(6, 30), now=NOW, entries=MORNING) is None


def test_quiet_for_today_and_for_afternoon_ranges():
    same_day = datetime(2026, 11, 30, 21, 0, tzinfo=TZ)
    assert toggl_api.am_overwrite_warning(_dt(8, 0), _dt(8, 30), now=same_day, entries=MORNING) is None
    pm = [_e("lunch", 13, 0, 13, 40)]
    assert toggl_api.am_overwrite_warning(_dt(13, 0), _dt(13, 30), now=NOW, entries=pm) is None
