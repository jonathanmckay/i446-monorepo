"""JM 2026-12-15: "Why don't I see ibx i9 as a todolist item if it is listed
as not done right now?"

He typed `+15 @i9` in janus while the ibx i9 timer ran. janus rides the timer's
name on as the note, did-fast recorded that note in completed-today's names,
and dtd hides any card whose name is there: the ibx i9 habit card was gone for
the day with 0n unmarked and Todoist open.

A 分 log is now recorded as "分 <note>", which no card can be named.
"""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

HERE = Path(__file__).resolve().parent


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


df = _load("didfast_plnc", "did-fast.py")
mc = df.mc


@pytest.fixture
def done(tmp_path, monkeypatch):
    p = tmp_path / "completed-today.json"
    monkeypatch.setattr(mc, "COMPLETED", p)
    return p


def res(name, log):
    return NS(item=NS(name=name, points_log=log))


def test_a_log_is_recorded_under_a_name_no_card_has():
    names, points, logs = df.points_log_records(
        [res("ibx i9", True), res("hiit", False)], ["ibx i9", "hiit"], {"ibx i9": 15, "hiit": 30})
    assert names == ["分 ibx i9", "hiit"]
    assert points == {"hiit": 30} and logs == {"分 ibx i9": 15}


def test_a_run_without_logs_is_untouched():
    names, points = ["hiit"], {"hiit": 30}
    assert df.points_log_records([res("hiit", False)], names, points) == (names, points, {})


def test_a_log_with_no_note_records_nothing():
    assert df.points_log_records([res("", True)], [""], {"": 5}) == ([], {}, {})


def test_the_card_of_the_same_name_is_not_done(done):
    names, points, logs = df.points_log_records([res("ibx i9", True)], ["ibx i9"], {"ibx i9": 15})
    mc.append_names(names, points=points, points_add=logs, today="2026-12-15")
    data = json.loads(done.read_text())
    assert "ibx i9" not in data["names"]                 # what dtd / did-fast compare against
    assert data["points"] == {"分 ibx i9": 15}
    assert mc.is_duplicate_today("ibx i9", today="2026-12-15") is None


def test_two_logs_with_one_note_add_up(done):
    for _ in range(2):
        mc.append_names(["分 ibx i9"], points_add={"分 ibx i9": 15}, today="2026-12-15")
    data = json.loads(done.read_text())
    assert data["names"] == ["分 ibx i9"] and data["points"]["分 ibx i9"] == 30


def test_the_real_completion_and_the_log_live_side_by_side(done):
    mc.append_names(["分 ibx i9"], points_add={"分 ibx i9": 15}, today="2026-12-15")
    mc.append_names(["ibx i9"], ids={"ibx i9": "T1"}, today="2026-12-15")
    data = json.loads(done.read_text())
    assert data["names"] == ["分 ibx i9", "ibx i9"] and data["ids"] == {"ibx i9": "T1"}


def test_undoing_the_log_keeps_the_real_completion(done):
    mc.append_names(["分 ibx i9"], points_add={"分 ibx i9": 15}, today="2026-12-15")
    mc.append_names(["ibx i9"], ids={"ibx i9": "T1"}, today="2026-12-15")
    data = mc.remove_names(["分 ibx i9"])
    assert data["names"] == ["ibx i9"] and data["ids"] == {"ibx i9": "T1"}
    assert "ibx i9" not in data["undone"] and "分 ibx i9" in data["undone"]


def test_a_remote_log_merges_without_marking_the_card():
    local = {"date": "2026-12-15", "names": [], "points": {}, "ids": {}}
    remote = {"date": "2026-12-15", "names": ["分 ibx i9"], "points": {"分 ibx i9": 15},
              "done_at": {"分 ibx i9": 100.0}}
    mc._merge_remote(local, remote)
    assert local["names"] == ["分 ibx i9"] and local["points"] == {"分 ibx i9": 15}


def test_undo_journals_the_recorded_key_not_the_card_name():
    assert 'entry["completed_key"] = mc.points_log_key(r.item.name)' in (HERE / "did-fast.py").read_text()
    assert 'r.get("completed_key", r.get("name", ""))' in (HERE / "undo-fast.py").read_text()
    assert 'r.get("completed_key", r.get("name", ""))' in (HERE / "dtd_outcome.py").read_text()


def test_dtd_hides_by_equal_name_only():
    # The fix rests on this: a prefixed name must not reach a card by prefix
    # or substring.
    dtd = (HERE / "dtd.sh").read_text()
    assert "clean in name_only_completed or prefix in name_only_completed" in dtd
