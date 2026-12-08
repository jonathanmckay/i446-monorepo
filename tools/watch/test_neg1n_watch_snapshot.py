"""GET /api/watch: the Apple Watch app's one-call snapshot (2026-12-07)."""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import neg1n_status as ns  # noqa: E402


def _fake(monkeypatch, status, watch):
    monkeypatch.setattr(ns, "compute_status", lambda now=None: status)
    monkeypatch.setattr(ns, "_today_watch", lambda: watch)


def test_snapshot_carries_all_four(monkeypatch):
    _fake(monkeypatch, {"block": "午", "done": ["سمش"], "not_done": ["-1g"], "ibx_badge": "e5:1"},
          {"points": 940.4, "calories": 1530, "hcbp_hcbc": -894.6, "prayers": 3, "hcmp_minutes": 57})
    j = ns.app.test_client().get("/api/watch").get_json()
    assert j["neg1n"]["block"] == "午" and j["neg1n"]["ibx_badge"] == "e5:1"
    assert j["day_points"] == {"date": datetime.now().date().isoformat(), "points": 940, "max": 1440}
    assert j["hcb"]["hcbp_hcbc"] == -895 and j["hcb"]["goal"] == 131
    assert j["hcmp"]["prayers"] == 3 and j["hcmp"]["hcmp_minutes"] == 57


def test_snapshot_before_baseline_is_nulls(monkeypatch):
    _fake(monkeypatch, {"block": None, "done": [], "not_done": []}, {})
    j = ns.app.test_client().get("/api/watch").get_json()
    assert j["day_points"]["points"] is None
    assert j["hcb"]["calories"] is None and j["hcmp"]["prayers"] is None


def test_status_error_stays_inside_neg1n(monkeypatch):
    _fake(monkeypatch, {"error": "can't read build-order.md"}, {})
    j = ns.app.test_client().get("/api/watch").get_json()
    assert j["neg1n"] == {"error": "can't read build-order.md"}


def test_applewatch_token_is_allowed():
    assert "neg1n-applewatch" in ns.FUNNEL_DEVICES
