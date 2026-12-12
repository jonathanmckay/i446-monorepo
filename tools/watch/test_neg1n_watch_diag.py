"""POST /api/watch/diag: the Apple Watch's reminder self-report (2026-12-12)."""
import json

import neg1n_status as ns


def test_watch_diag_appends_one_json_line(tmp_path, monkeypatch):
    log = tmp_path / "diag.jsonl"
    monkeypatch.setattr(ns, "WATCH_DIAG_LOG", log)
    c = ns.app.test_client()
    r = c.post("/api/watch/diag", json={"permission": "denied", "pending": 0, "build": "1"})
    assert r.get_json() == {"ok": True}
    row = json.loads(log.read_text().splitlines()[-1])
    assert row["permission"] == "denied" and row["pending"] == 0 and "at" in row


def test_watch_diag_rejects_non_object(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "WATCH_DIAG_LOG", tmp_path / "d.jsonl")
    r = ns.app.test_client().post("/api/watch/diag", json=[1, 2])
    assert r.status_code == 400
