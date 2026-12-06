"""lib/task_entries.py: the append-only task <-> Toggl entry link log."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import task_entries  # noqa: E402


@pytest.fixture
def te(tmp_path, monkeypatch):
    monkeypatch.setenv("TASK_ENTRIES_DIR", str(tmp_path))
    monkeypatch.setattr(task_entries, "_seen", set())
    monkeypatch.setattr(task_entries, "_cache", {"key": None, "rows": []})
    return task_entries


def test_no_dir_under_pytest_writes_nothing(monkeypatch):
    monkeypatch.delenv("TASK_ENTRIES_DIR", raising=False)
    assert task_entries._dir() is None
    assert task_entries.record("6abcdefghij", 123, "t") is False
    assert task_entries.load() == []


def test_record_row_shape(te, tmp_path):
    assert te.record("6abcdefghij", 4242, "link_timer")
    (f,) = tmp_path.glob("task-entries.*.jsonl")
    row = json.loads(f.read_text())
    assert row["task"] == "6abcdefghij" and row["entry"] == "4242"
    assert row["src"] == "link_timer" and row["host"] == te.HOST
    assert row["ts"].endswith("+00:00")


def test_same_pair_once_per_process(te, tmp_path):
    assert te.record("T1aaaaaaaaa", 1, "a")
    assert not te.record("T1aaaaaaaaa", 1, "b")
    assert te.record("T1aaaaaaaaa", 2, "a")
    assert len(next(tmp_path.glob("*.jsonl")).read_text().splitlines()) == 2


def test_blank_ids_skipped(te, tmp_path):
    assert not te.record("", 1)
    assert not te.record("T1aaaaaaaaa", None)
    assert not list(tmp_path.glob("*.jsonl"))


def test_unwritable_dir_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("TASK_ENTRIES_DIR", str(blocker / "sub"))
    monkeypatch.setattr(task_entries, "_seen", set())
    assert task_entries.record("T1aaaaaaaaa", 1) is False


def test_load_unions_hosts_and_task_for_takes_newest(te, tmp_path):
    (tmp_path / "task-entries.ix.jsonl").write_text(
        json.dumps({"ts": "2026-12-01T10:00:00+00:00", "task": "A", "entry": "1"}) + "\n"
        + json.dumps({"ts": "2026-12-01T12:00:00+00:00", "task": "A", "entry": "2"}) + "\n"
        + "{half a li")
    (tmp_path / "task-entries.straylight.jsonl").write_text(
        json.dumps({"ts": "2026-12-01T11:00:00+00:00", "task": "B", "entry": "1"}) + "\n"
        + json.dumps({"ts": "2026-12-01T13:00:00+00:00", "task": "A", "entry": 2}) + "\n")
    assert [r["task"] for r in te.load()] == ["A", "B", "A", "A"]
    assert te.entries_for("A") == ["1", "2"]
    assert te.entries_for("B") == ["1"]
    assert te.task_for(1) == "B"
    assert te.task_for("2") == "A"
    assert te.task_for("9") is None


def test_load_rereads_after_append(te):
    te.record("A1aaaaaaaaa", 1)
    assert te.entries_for("A1aaaaaaaaa") == ["1"]
    te.record("A1aaaaaaaaa", 2)
    assert te.entries_for("A1aaaaaaaaa") == ["1", "2"]
