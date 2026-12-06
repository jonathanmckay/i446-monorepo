"""lib/task_focus.py (JM 2026-12-06)."""
import datetime as dt

import pytest

import task_focus as tf


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setattr(tf, "STATE_FILE", tmp_path / "jm-focus.json")


def _ts(h, m=0):
    return dt.datetime(2026, 12, 6, h, m).timestamp()


def test_block_end_is_next_odd_hour():
    assert tf.block_end(_ts(8, 15)) == _ts(9)
    assert tf.block_end(_ts(9, 0)) == _ts(11)
    assert tf.block_end(_ts(10, 55)) == _ts(13)   # <10 min left → next block


def test_toggle_sets_then_clears_and_expires():
    now = _ts(8, 15)
    tf.toggle("m5x2", now=now)
    assert tf.current(now) == "m5x2"
    assert tf.current(_ts(9, 1)) == ""            # expired at block end
    tf.toggle("i9", now=now)                       # any row turns it off
    assert tf.current(now) == ""
    tf.toggle("", now=now)                         # unlabelled row never focuses
    assert tf.current(now) == ""


def test_apply_keeps_domain_habits_protected_and_soon():
    dom = lambda t: t["d"]
    now = _ts(8, 15)
    ts = [
        {"id": "a", "d": "i9", "labels": []},
        {"id": "b", "d": "m5x2", "labels": []},
        {"id": "c", "d": "hcb", "labels": ["-1neon"]},
        {"id": "d", "d": "i9", "labels": []},                      # running
        {"id": "e", "d": "s897", "labels": [], "due_datetime": "2026-12-06T08:45:00"},
        {"id": "f", "d": "s897", "labels": [], "due_datetime": "2026-12-06T15:00:00"},
    ]
    kept, hidden = tf.apply(ts, "m5x2", dom, protected={"d"}, now=now)
    assert [t["id"] for t in kept] == ["b", "c", "d", "e"]   # order kept
    assert hidden == 2


def test_apply_off_is_identity():
    ts = [{"id": "a"}]
    assert tf.apply(ts, "", lambda t: "x") == (ts, 0)


def test_toggle_id_reads_map(tmp_path):
    m = tmp_path / "map.json"
    m.write_text('{"x1": "m5x2"}')
    tf.main(["toggle-id", "x1", str(m)])
    assert tf.current() == "m5x2"


def test_group_blocks_move_together():
    dom = lambda t: t["d"]
    ts = [
        {"id": "p", "d": "i9", "labels": []},
        {"id": "c1", "d": "zzz", "labels": [], "parent_id": "p"},
        {"id": "c2", "d": "m5x2", "labels": [], "parent_id": "p"},
        {"id": "q", "d": "m5x2", "labels": []},
        {"id": "q1", "d": "zzz", "labels": [], "parent_id": "q"},
        {"id": "r", "d": "i9", "labels": []},
    ]
    kept, hidden = tf.apply(ts, "m5x2", dom, now=_ts(8))
    assert [t["id"] for t in kept] == ["p", "c1", "c2", "q", "q1"]
    assert hidden == 1
