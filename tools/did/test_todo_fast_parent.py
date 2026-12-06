"""dtd ⌥N (2026-12-06): todo-fast --parent creates a subtask, inheriting the
parent's domain labels when none are typed."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _tf():
    spec = importlib.util.spec_from_file_location("todo_fast_parent", HERE / "todo-fast.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


class Api:
    def __init__(self):
        self.made = []

    def get_task(self, tid):
        return {"id": tid, "labels": ["xk87", "1neon", "-1g", "0g", "家"]}

    def create_task(self, content, **kw):
        self.made.append((content, kw))
        return {"id": "N1", "content": content}


def test_subtask_inherits_domain_labels(monkeypatch):
    tf, api = _tf(), Api()
    monkeypatch.setattr(tf.subprocess, "Popen", lambda *a, **k: None)
    tf.create("book hotel", parent="P1", api=api)
    content, kw = api.made[0]
    assert content == "book hotel" and kw["parent_id"] == "P1" and kw["due_string"] == "today"
    assert kw["labels"] == ["xk87", "家"]


def test_typed_label_wins_and_no_parent_means_plain_task(monkeypatch):
    tf, api = _tf(), Api()
    monkeypatch.setattr(tf.subprocess, "Popen", lambda *a, **k: None)
    tf.create("call agent [5] @m5x2", parent="P1", api=api)
    assert api.made[0][1]["labels"] == ["m5x2"]
    tf.create("plain [3]", api=api)
    assert "parent_id" not in api.made[1][1]
