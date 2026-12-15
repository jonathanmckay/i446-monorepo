"""imsg_badge_count (2026-12-15): Messages unread count from the Dock badge on
Ix, read through the tmux server because that is what holds the Accessibility
grant. A failed read is written as failed (m:? in dtd), never a 0."""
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


def test_failures_write_a_failed_record(monkeypatch, tmp_path):
    # JM 2026-12-15: "a failed read shows ? rather than nothing"
    for running, hop in ((True, (None, "tmux server did not run it")),
                         (True, ("execution error: not allowed (-1719)", "ok")),
                         # Messages quit: its Dock icon has no badge, which is not a zero
                         (False, ("missing value", "ok"))):
        snap = _run(monkeypatch, tmp_path, running, hop)
        rec = snap["habits"]["imsg"]
        assert rec["ok"] is False and rec["count"] == 0 and rec["why"]
        b = m._ic.read_badges(tmp_path)
        assert m._ic.card_badge("-1ibx", b) == "m:?"
        assert m._ic.card_badge("ibx s897", b) == "m:?"
    # and it recovers on the next good read
    _run(monkeypatch, tmp_path, True, ("2", "ok"))
    assert m._ic.card_badge("-1ibx", m._ic.read_badges(tmp_path)) == "m:2"


def test_unchanged_count_is_not_rewritten(monkeypatch, tmp_path):
    first = _run(monkeypatch, tmp_path, True, ("2", "ok"))
    again = _run(monkeypatch, tmp_path, True, ("2", "ok"))
    assert again["ts"] == first["ts"]
    changed = _run(monkeypatch, tmp_path, True, ("3", "ok"))
    assert changed["habits"]["imsg"]["count"] == 3 and changed["ts"] >= first["ts"]
