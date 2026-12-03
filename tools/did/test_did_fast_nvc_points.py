"""The daily NVC card writes 分 into its 0n cell: 3 by default, or what JM types.

JM 2026-12-03: "let's also add a daily recurring task which is: did I use NVC
today / how could I have done better with that? [3], marking it done gives 3
points, or if I say more points in the prompt then more are given."

0n!AO (NVC) sums into 0分!X at 1分 a unit, so the cell is the credit. The card
is "NVC (3) [3]"; dtd sends "NVC", /fin sends the card text, janus /done sends
"NVC HHMM-HHMM".

Run: python3 -m pytest tools/did/test_did_fast_nvc_points.py -v
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location("didfast_nvc", _HERE / "did-fast.py")
df = importlib.util.module_from_spec(_spec)
sys.modules["didfast_nvc"] = df
_spec.loader.exec_module(df)

HEADERS = {"0n": {"nvc": 41, "0l": 19}, "1n": {}}
TQ = {"0neon": [], "夜neon": [], "1neon": []}


@pytest.fixture(autouse=True)
def _no_toggl(monkeypatch):
    # a timer on the card must never price it: 12 minutes is not 12分
    monkeypatch.setattr(df, "toggl_minutes_for", lambda name: 12)


def _route(inp):
    (r,) = df.route_items(df.parse_input(inp), HEADERS, TQ, skip_todoist=True)
    return r


@pytest.mark.parametrize("inp, value", [
    ("NVC", 3),                 # dtd's ⌥↵ (estimate and value stripped)
    ("NVC (3) [3]", 3),         # /fin: the card text
    ("nvc 5", 5),               # a typed number
    ("nvc [5]", 5),             # typed points
    ("NVC 1000-1012", 3),       # janus /done with its timer's range
])
def test_nvc_cell_is_points(inp, value):
    r = _route(inp)
    assert r.step == "0n" and r.col_num == 41
    assert r.write_value == value
    assert not r.fen_col and not r.fen_points      # the sheet credits 0分!X; nothing written there too


def test_other_habits_still_take_minutes():
    assert _route("0l").write_value == 12          # the Toggl minutes, as before


def test_nvc_stays_out_of_habit_project():
    """A HABIT_PROJECT entry would make a typed [N] land in 0分 on top of the cell."""
    assert not set(df.POINT_0N_DEFAULT) & set(df.HABIT_PROJECT)
