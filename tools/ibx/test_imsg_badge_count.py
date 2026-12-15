"""imsg_badge_count (2026-12-15): Messages unread count from the Dock badge on
Ix, read through the tmux server because that is what holds the Accessibility
grant. A failed read must write nothing, never a 0."""
import json

import imsg_badge_count as m


def test_parse_badge():
    assert m.parse_badge("3") == 3
    assert m.parse_badge("12\n") == 12
    assert m.parse_badge("missing value") == 0      # Dock item with no badge
    assert m.parse_badge("") == 0
    assert m.parse_badge("execution error: osascript is not allowed assistive access. (-1719)") is None
    assert m.parse_badge("•") is None


def _run(monkeypatch, tmp_path, running, hop):
    monkeypatch.setattr(m._ic, "Z_IBX", tmp_path)
    monkeypatch.setattr(m._ic, "host_slug", lambda hostname=None: "ix-local")
    monkeypatch.setattr(m, "messages_running", lambda: running)
    monkeypatch.setattr(m, "via_tmux", lambda script: hop)
    monkeypatch.setattr(m.sys, "argv", ["imsg_badge_count.py"])
    assert m.main() == 0
    p = tmp_path / "inbox-counts-ix-local-imsg.json"
    return json.loads(p.read_text()) if p.exists() else None


def test_writes_the_imsg_record(monkeypatch, tmp_path):
    snap = _run(monkeypatch, tmp_path, True, ("4", "ok"))
    assert snap["host"] == "ix-local-imsg" and snap["habits"] == {"imsg": {"count": 4, "ok": True}}
    assert m._ic.card_badge("-1ibx", m._ic.read_badges(tmp_path)) == "m:4"


def test_failures_write_nothing(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path, True, (None, "tmux server did not run it")) is None
    assert _run(monkeypatch, tmp_path, True, ("execution error: not allowed (-1719)", "ok")) is None
    # Messages quit: its Dock icon has no badge, which is not a zero
    assert _run(monkeypatch, tmp_path, False, ("missing value", "ok")) is None


def test_unchanged_count_is_not_rewritten(monkeypatch, tmp_path):
    first = _run(monkeypatch, tmp_path, True, ("2", "ok"))
    again = _run(monkeypatch, tmp_path, True, ("2", "ok"))
    assert again["ts"] == first["ts"]
    changed = _run(monkeypatch, tmp_path, True, ("3", "ok"))
    assert changed["habits"]["imsg"]["count"] == 3 and changed["ts"] >= first["ts"]
