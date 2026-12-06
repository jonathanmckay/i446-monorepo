"""A create/start that names its task logs the link (lib/task_entries,
2026-12-06); one that doesn't, or only has $JMSOURCE_TASK in its env, logs
nothing: a batch process's env names one task, not each entry's."""
import json
import sys
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))
sys.path.insert(0, str(MCP_DIR.parent / "lib"))
from toggl_server import toggl_api  # noqa: E402
import task_entries  # noqa: E402


@pytest.fixture
def links(tmp_path, monkeypatch):
    monkeypatch.setenv("TASK_ENTRIES_DIR", str(tmp_path / "ev"))
    monkeypatch.setattr(task_entries, "_seen", set())
    monkeypatch.setattr(task_entries, "_cache", {"key": None, "rows": []})
    ids = iter([501, 502, 503])
    monkeypatch.setattr(toggl_api, "_request",
                        lambda *a, **k: {"id": next(ids), "start": "2026-12-06T10:00:00Z",
                                         "duration": -1, "description": "x"})

    def rows():
        f = tmp_path / "ev" / f"task-entries.{task_entries.HOST}.jsonl"
        return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []
    return rows


def test_start_with_task_records_the_link(links):
    toggl_api.start_timer("deep work", task_id="6abcDEF12345")
    (row,) = links()
    assert (row["task"], row["entry"], row["src"]) == ("6abcDEF12345", "501", "toggl_api")


def test_create_with_task_records_the_link(links):
    toggl_api.create_entry("deep work", "2026-12-06T10:00:00Z", "2026-12-06T10:30:00Z",
                           1800, None, None, task_id="6abcDEF12345")
    assert [r["entry"] for r in links()] == ["501"]


def test_no_task_or_env_only_records_nothing(links, monkeypatch):
    monkeypatch.setenv("JMSOURCE_TASK", "6abcDEF12345")
    toggl_api.start_timer("deep work")
    toggl_api.create_entry("x", "2026-12-06T10:00:00Z", "2026-12-06T10:30:00Z", 1800)
    assert links() == []
