"""1i9 → i9+m5x2 B/D/E/F through the daemon only (no raw ix-osa behind it, 2026-11-29)."""
import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.fixture(scope="module")
def m():
    spec = importlib.util.spec_from_file_location("one_i9_daemon", HERE / "1i9.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["one_i9_daemon"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_write_row_uses_daemon(m, monkeypatch):
    seen = {}

    def fake_bw(sheet, items, *, date=None, row=None, src=None, fallback=True):
        seen.update(sheet=sheet, items=items, date=date, row=row, src=src, fallback=fallback)
        return {"ok": True, "row": row, "results": items}
    monkeypatch.setattr(m.neon_excel, "batch_write", fake_bw)
    assert m.write_row(44, "MA", "shipped X\nmet Y", "=ship Z", 2134, label="10.3") == \
        "OK: i9+m5x2!row 44"
    assert seen["sheet"] == "i9+m5x2" and seen["row"] == 44 and seen["date"] == "10.3"
    assert seen["fallback"] is False and seen["src"] == "1i9"
    assert seen["items"] == [
        {"col": "B", "value": "MA", "mode": "text"},
        {"col": "D", "value": "shipped X\nmet Y", "mode": "text"},
        {"col": "E", "value": "=ship Z", "mode": "text"},   # prose, never a formula
        {"col": "F", "value": 2134},
    ]
    assert "C" not in {it["col"] for it in seen["items"]}  # C is a formula into 1分+1s


def _no_raw(m, monkeypatch):
    monkeypatch.setattr(m, "run_bounded", lambda *a, **k: pytest.fail("no raw ix-osa write"))


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "daemon_unreachable", "fallback": True},
    {"ok": False, "timeout": True, "error": "excel-http timed out"},
    {"ok": False, "error": "echo_mismatch:1/4"},
])
def test_write_row_daemon_failure_raises_and_writes_nothing(m, monkeypatch, reply):
    monkeypatch.setattr(m.neon_excel, "batch_write", lambda *a, **k: dict(reply))
    _no_raw(m, monkeypatch)
    with pytest.raises(RuntimeError, match=reply["error"].split(":")[0]):
        m.write_row(44, "MA", "d", "e", 5)


def test_write_row_queued_is_success(m, monkeypatch):
    monkeypatch.setattr(m.neon_excel, "batch_write",
                        lambda *a, **k: {"ok": False, "queued": True, "rid": "r1", "error": "queued: ..."})
    _no_raw(m, monkeypatch)
    assert m.write_row(44, "MA", "d", "e", 5).startswith("QUEUED: i9+m5x2!row 44")


def test_raw_write_helpers_are_gone(m):
    for name in ("_osa", "write_script", "_as_applescript", "IX_OSA"):
        assert not hasattr(m, name)
    assert "set value of" not in (HERE / "1i9.py").read_text()
