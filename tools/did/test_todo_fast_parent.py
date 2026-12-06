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
    monkeypatch.setattr(tf, "_show_now", lambda *a, **k: None)
    monkeypatch.setattr(tf, "_cached_parent_labels", lambda pid: None)
    tf.create("book hotel", parent="P1", api=api)
    content, kw = api.made[0]
    assert content == "book hotel" and kw["parent_id"] == "P1" and kw["due_string"] == "today"
    assert kw["labels"] == ["xk87", "家"]


def test_typed_label_wins_and_no_parent_means_plain_task(monkeypatch):
    tf, api = _tf(), Api()
    monkeypatch.setattr(tf.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(tf, "_show_now", lambda *a, **k: None)
    monkeypatch.setattr(tf, "_cached_parent_labels", lambda pid: None)
    tf.create("call agent [5] @m5x2", parent="P1", api=api)
    assert api.made[0][1]["labels"] == ["m5x2"]
    tf.create("plain [3]", api=api)
    assert "parent_id" not in api.made[1][1]


def test_cached_parent_labels_skip_the_get(monkeypatch):
    tf, api = _tf(), Api()
    monkeypatch.setattr(tf.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(tf, "_show_now", lambda *a, **k: None)
    monkeypatch.setattr(tf, "_cached_parent_labels", lambda pid: ["m5x2", "0neon"])
    api.get_task = lambda tid: (_ for _ in ()).throw(AssertionError("GET"))
    tf.create("ask lx", parent="P1", api=api)
    assert api.made[0][1]["labels"] == ["m5x2"]


def test_new_subtask_lands_in_cache_before_the_refresh(monkeypatch, tmp_path):
    """JM 2026-12-06: "when a task is created, it should show under the task
    way faster". The row is in the cache before the refresh is spawned."""
    import json
    sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
    import recent_adds
    import daytime
    today = daytime.today().isoformat()
    cache = tmp_path / "task-queue.json"
    cache.write_text(json.dumps({"today": [{"id": "P1", "content": "trip (30) [20]", "labels": ["xk87"], "due": today}]}))
    adds = tmp_path / "recent-adds.json"
    monkeypatch.setattr(recent_adds, "PATH", adds)
    real_insert, real_record = recent_adds.insert_row, recent_adds.record
    monkeypatch.setattr(recent_adds, "insert_row", lambda row, **k: real_insert(row, cache_path=cache))
    monkeypatch.setattr(recent_adds, "record", lambda tid, **k: real_record(tid, path=adds))
    monkeypatch.setattr(recent_adds, "parent_labels", lambda pid, **k: ["xk87"])
    seen = []
    tf, api = _tf(), Api()
    api.create_task = lambda content, **kw: {"id": "N9", "content": content, "labels": kw.get("labels"),
                                             "parent_id": kw.get("parent_id"), "due": {"date": today, "string": "today"}}
    monkeypatch.setattr(tf.subprocess, "Popen",
                        lambda *a, **k: seen.append([t["id"] for t in json.loads(cache.read_text())["today"]]))
    tf.create("book hotel", parent="P1", api=api)
    assert seen == [["P1", "N9"]]                          # inserted before the refresh spawned
    row = json.loads(cache.read_text())["today"][1]
    assert row["parent_id"] == "P1" and row["labels"] == ["xk87"] and row["parent_content"] == "trip (30) [20]"
    assert recent_adds.ids(path=adds) == ["N9"]


def test_refresh_carries_recent_adds(tmp_path):
    sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
    import recent_adds
    adds = tmp_path / "a.json"
    recent_adds.record("N9", now=1000, path=adds)
    recent_adds.record("OLD", now=0, path=adds)
    new = [{"id": "A"}]
    n = recent_adds.carry(new, [{"id": "N9"}, {"id": "OLD"}, {"id": "A"}], now=1000 + 60, path=adds)
    assert n == 1 and [t["id"] for t in new] == ["A", "N9"]   # OLD is past MAX_AGE
