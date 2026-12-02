"""2026-12-02: a command typed into janus that did-fast cannot act on alone
("+4 o314" → "分 log needs a domain") files a janus-intent alert for the
autofix dispatcher, whose agent proposes the parser fix."""
import importlib.util
import json
import sys
from pathlib import Path

_HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location("janus_intent", _HERE / "janus.py")
jn = importlib.util.module_from_spec(_spec)
sys.modules["janus_intent"] = jn
_spec.loader.exec_module(jn)


def test_needs_agent_files_one_alert_per_item_and_skips_missing_minutes(tmp_path, monkeypatch):
    sink = tmp_path / "alerts.host.jsonl"
    monkeypatch.setenv("JANUS_INTENT_ALERTS", str(sink))
    n = jn._file_intent_alert("+4 o314", [
        {"name": "o314", "reason": "分 log needs a domain (@code or bare code)"},
        {"name": "hiit", "reason": "hiit: how many minutes?"},
    ])
    assert n == 1
    (a,) = [json.loads(l) for l in sink.read_text().splitlines()]
    assert a["tool"] == "janus-intent" and a["severity"] == "critical"
    assert a["reason"] == "分 log needs a domain (@code or bare code)"   # key: reason only
    assert "'+4 o314'" in a["detail"]


def test_enter_path_files_the_alert_after_a_did_part():
    src = (_HERE / "janus.py").read_text()
    assert "if is_did and _LAST_AGENT_NEEDED:\n                _file_intent_alert(cmd, _LAST_AGENT_NEEDED)" in src


def test_no_alert_under_pytest_without_an_explicit_sink(monkeypatch):
    monkeypatch.delenv("JANUS_INTENT_ALERTS", raising=False)
    assert jn._file_intent_alert("+4 o314", [{"reason": "x"}]) == 0
