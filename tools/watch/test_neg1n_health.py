"""POST /api/health: the iPhone Shortcut's daily Health totals (2026-12-20),
and the rule that its token opens that route and no other."""
import json
import sqlite3

import neg1n_status as ns
from funnel_gate import FunnelGate


def test_health_post_stores_one_day(tmp_path, monkeypatch):
    db = tmp_path / "h.db"
    monkeypatch.setattr(ns, "HEALTH_DB", db)
    r = ns.app.test_client().post("/api/health", json={"date": "2026-12-19", "steps": "11,234",
                                                       "distance_mi": 5.2, "flights": 31})
    assert r.get_json() == {"ok": True, "wrote": 3, "stored": {"2026-12-19": {
        "steps": 11234.0, "distance_m": 8368.59, "flights": 31.0}}}
    rows = sqlite3.connect(db).execute("SELECT metric, value FROM daily_push ORDER BY metric").fetchall()
    assert rows == [("distance_m", 8368.59), ("flights", 31.0), ("steps", 11234.0)]


def test_health_post_accepts_days_and_rejects_junk(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "HEALTH_DB", tmp_path / "h.db")
    c = ns.app.test_client()
    r = c.post("/api/health", json={"days": [{"date": "2026-12-18", "steps": 1}, {"date": "2026-12-19", "steps": 2}]})
    assert r.get_json()["wrote"] == 2
    assert c.post("/api/health", json=[1]).status_code == 400
    assert c.post("/api/health", json={"days": "x"}).status_code == 400


def _call(gate, path, token, method="POST", body=b"{}"):
    import io
    got = {}
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "SERVER_NAME": "x", "SERVER_PORT": "1",
           "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(body), "CONTENT_LENGTH": str(len(body)),
           "CONTENT_TYPE": "application/json", "HTTP_AUTHORIZATION": f"Bearer {token}", "REMOTE_ADDR": "9.9.9.9"}
    out = b"".join(gate(env, lambda status, headers: got.update(status=status)))
    return got["status"], out


def test_health_token_opens_health_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "HEALTH_DB", tmp_path / "h.db")
    monkeypatch.setattr(ns, "WATCH_DIAG_LOG", tmp_path / "diag.jsonl")   # the watch-token call below writes it
    toks = tmp_path / "tokens.json"
    toks.write_text(json.dumps({"health-shortcut": "h" * 43, "neg1n-applewatch": "w" * 43}))
    gate = FunnelGate(ns.app.wsgi_app, toks, ns.FUNNEL_DEVICES)
    status, out = _call(gate, "/api/health", "h" * 43, body=b'{"date": "2026-12-19", "steps": 9}')
    assert status.startswith("200") and json.loads(out)["wrote"] == 1
    for path, method in (("/api/neg1n/complete", "POST"), ("/api/neg1n/goal", "POST"), ("/api/sleep", "POST"),
                         ("/api/watch", "GET"), ("/api/neg1n", "GET")):
        status, _ = _call(gate, path, "h" * 43, method=method)
        assert status.startswith("403"), (path, status)
    # the watch's own token is not narrowed by the new rule
    status, _ = _call(gate, "/api/watch/diag", "w" * 43, body=b'{"build": "1"}')
    assert not status.startswith("403")
    assert _call(gate, "/api/health", "nope")[0].startswith("401")
