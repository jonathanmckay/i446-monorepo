#!/usr/bin/env python3
"""JM 2026-12-04: a "{30}!" on a recurring task pays this occurrence only."""
import importlib.util
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("df_once", _HERE / "did-fast.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["df_once"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_marked_values_come_off_and_plain_ones_stay():
    df = _load()
    assert df.strip_once_values("5^2 s (上月的) (15) [60] {30}!") == "5^2 s (上月的) (15) [60]"
    assert df.strip_once_values("x (5) [10]! {3}") == "x (5) {3}"
    assert df.strip_once_values("wow! (5) [10] {3}") == "wow! (5) [10] {3}"


def test_the_marked_bonus_is_still_read_as_a_bonus():
    df = _load()
    (item,) = df.parse_input("5^2 s (上月的) (15) [60] {30}!")
    (plain,) = df.parse_input("5^2 s (上月的) (15) [60] {30}")
    assert item.curly_points == 30
    assert item.name == plain.name and "!" not in item.name


def test_strip_runs_only_on_a_task_still_open_after_the_close(monkeypatch):
    df = _load()
    sent = []
    monkeypatch.setattr(df, "_todoist_request", lambda url, method="GET", timeout=15.0: (
        200, json.dumps({"content": "5^2 g (30) [60] {30}!", "checked": False}).encode()))

    class _R:
        def read(self): return b"{}"
    monkeypatch.setattr(df.urllib.request, "urlopen",
                        lambda req, timeout=15: sent.append(json.loads(req.data)) or _R())
    df._strip_once_bonus("1")
    assert sent == [{"content": "5^2 g (30) [60]"}]
    monkeypatch.setattr(df, "_todoist_request", lambda url, method="GET", timeout=15.0: (
        200, json.dumps({"content": "one-off {30}!", "checked": True}).encode()))
    df._strip_once_bonus("2")
    assert len(sent) == 1
