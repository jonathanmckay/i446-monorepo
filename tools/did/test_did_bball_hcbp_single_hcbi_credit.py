"""Regression (2026-12-16): swiping a bball Toggl entry on the phone sends
did-fast "bball 60 @hcbp". bball is an HCBI_HABITS minutes log (hcbi!Y) and
@hcbp is an hcbi-routed domain (also hcbi!Y), and step 5b wrote both: hcbi!Y
got +60+60 in one batch. Seconds earlier a bare "bball" (the card closed with
no minutes) had written +1, because the minutes fell back to write_value,
whose default 1 is a done mark. JM was credited 121 for a 60-minute game.

One item writes at most one credit per hcbi column, and never a bare mark.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
TQ = {"0neon": [], "夜neon": [], "1neon": [], "today": []}


@pytest.fixture(scope="module")
def df():
    spec = importlib.util.spec_from_file_location("df_bball1", _HERE / "did-fast.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["df_bball1"] = mod
    spec.loader.exec_module(mod)
    return mod


def _credits(df, text):
    items = df.parse_input(text)
    df.infer_range_blocks(items)
    (r,) = df.route_items(items, {"0n": {}, "1n": {}}, TQ, skip_todoist=True)
    return df._hcbi_item_credits(r)


@pytest.mark.parametrize("text", ["bball 60 @hcbp", "bball [60] @hcbp", "bball 1700-1800 @hcbp"])
def test_bball_with_hcbp_project_credits_hcbi_y_once(df, text):
    assert _credits(df, text) == [("Y", 60, "pts")]


@pytest.mark.parametrize("text", ["bball 60", "bball 1700-1800", "bball [60]"])
def test_bball_without_project_still_logs_its_minutes_once(df, text):
    assert _credits(df, text) == [("Y", 60, "mins")]


def test_bare_bball_writes_no_stray_minute(df):
    assert _credits(df, "bball") == []


def test_main_builds_hcbi_appends_and_undo_record_from_the_one_helper(df):
    src = (_HERE / "did-fast.py").read_text()
    main = src[src.index("\ndef main("):]
    assert main.count("_hcbi_item_credits(r)") == 2      # step 5b + the result entry
    assert "r.item.time_value or r.write_value" not in src
