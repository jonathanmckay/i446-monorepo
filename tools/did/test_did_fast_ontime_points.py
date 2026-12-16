"""The daily `ontime` card writes 分 into its 0n cell: 15, or 20 when on time.

JM 2026-12-12: "a daily habit - Kids dressed and ready on-time - which does a
survey after whether they were ontime or not, if ontime [20], if not [15], we
can mark the task as worth [15]".

0n!AM (ontime, the old qft column) sums into 0分!X with the other xk columns,
so the cell is the credit, as for NVC. The card is "ontime (5) [15]"; a bare
"ontime" is 15, and the card's form (tools/ontime/ontime.py, opened by dtd's
⌥↵ since 2026-12-16) sends "ontime 20" or "ontime 15".

Run: python3 -m pytest tools/did/test_did_fast_ontime_points.py -v
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location("didfast_ontime", _HERE / "did-fast.py")
df = importlib.util.module_from_spec(_spec)
sys.modules["didfast_ontime"] = df
_spec.loader.exec_module(df)

HEADERS = {"0n": {"ontime": 39, "0l": 19}, "1n": {}}
TQ = {"0neon": [], "夜neon": [], "1neon": []}


@pytest.fixture(autouse=True)
def _no_toggl(monkeypatch):
    monkeypatch.setattr(df, "toggl_minutes_for", lambda name: 12)


def _route(inp):
    (r,) = df.route_items(df.parse_input(inp), HEADERS, TQ, skip_todoist=True)
    return r


@pytest.mark.parametrize("inp, value", [
    ("ontime", 15),               # dtd's ⌥↵, a phone swipe: the card's [15]
    ("ontime (5) [15]", 15),      # /fin: the card text
    ("ontime 20", 20),            # the form, on time
    ("ontime 15", 15),            # the form, late
    ("kids on time", 15),         # the long names still route
    ("kids on time 20", 20),
    ("准时 20", 20),
])
def test_ontime_cell_is_points(inp, value):
    r = _route(inp)
    assert r.step == "0n" and r.col_num == 39
    assert r.write_value == value
    assert not r.fen_col and not r.fen_points      # the sheet credits 0分!X; nothing written there too


def test_ontime_stays_out_of_habit_project():
    assert "ontime" in df.POINT_0N_DEFAULT
    assert not set(df.POINT_0N_DEFAULT) & set(df.HABIT_PROJECT)
