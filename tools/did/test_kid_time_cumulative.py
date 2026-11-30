#!/usr/bin/env python3
"""Regression test (bug 2026-08-16): a second same-day /did completion for a
kid-time habit (xk20/xk22/xk26 — minutes with Theo/Ren/Rori) was overwriting
the day's 0n cell instead of adding to it. These habits legitimately fire
several times a day (separate play sessions), so each write must accumulate.

Root cause: xk20/xk22/xk26 were in VARIABLE_0N (duration-based value) but
missing from CUMULATIVE_0N, so build_0n_script() took the plain-overwrite
branch (`set value of cell ... to N`) instead of the read-old-add-new branch
every other cumulative habit gets.
"""
import importlib.util
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "did_fast_kidtime", _HERE / "did-fast.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["did_fast_kidtime"] = mod
    spec.loader.exec_module(mod)
    return mod


def _route_result(mod, name, col, val):
    item = mod.ParsedItem(raw=name, name=name)
    return mod.RouteResult(item=item, step="0n", col_num=col, write_value=val)


def test_xk20_xk22_xk26_are_cumulative():
    m = _load()
    assert "xk20" in m.CUMULATIVE_0N
    assert "xk22" in m.CUMULATIVE_0N
    assert "xk26" in m.CUMULATIVE_0N


def _sent(m, monkeypatch, w):
    sent = []
    monkeypatch.setattr(m.neon_excel, "batch_write",
                        lambda sheet, writes, **kw: sent.append(writes) or {"ok": False, "error": "x"})
    m.write_0n_via_daemon([w], "8/16")
    return sent[0][0]


def test_0n_write_accumulates_xk22_instead_of_overwriting(monkeypatch):
    m = _load()
    w = _route_result(m, "xk22", 37, 15)
    assert _sent(m, monkeypatch, w)["mode"] == "add"        # old + 15, not a plain set


def test_0n_write_still_overwrites_non_cumulative_habit(monkeypatch):
    """An ordinary VARIABLE_0N habit NOT in CUMULATIVE_0N (hiit, whose write
    is the day's Toggl total) still gets the plain set."""
    m = _load()
    w = _route_result(m, "hiit", 31, 10)
    assert _sent(m, monkeypatch, w) == {"col": m.neon_cols.col_letter(31), "value": 10, "mode": "set"}
