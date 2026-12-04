"""`/s` in janus (JM 2026-12-04): the prayer counter, same as the /s skill.
"/s" adds 1 to today's ص cell, "/s N" sets it; both run salat-fast.py."""
import ast
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_s_cmd", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_s_cmd"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_parse_s_command():
    mod = _load()
    assert mod.parse_s_command("/s") == ""
    assert mod.parse_s_command("  /s  ") == ""
    assert mod.parse_s_command("/s 4") == "4"
    assert mod.parse_s_command("/s ٣") == "٣"
    assert mod.parse_s_command("/ص") == ""
    assert mod.parse_s_command("/ص 5") == "5"


def test_non_s_text_is_not_a_prayer():
    mod = _load()
    for t in ("s", "/s3x y", "/sleep", "/s 3 4", "/d s", "salat", "/s3"):
        assert mod.parse_s_command(t) is None, t


def test_run_salat_fast_passes_count_only_when_given(monkeypatch):
    mod = _load()
    seen = []

    class P:
        stdout = "ص: 3\n"
        stderr = ""

    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or P())
    assert mod.run_salat_fast("") == "ص: 3"
    assert mod.run_salat_fast("3") == "ص: 3"
    assert seen[0][1:] == [mod.SALAT_FAST]
    assert seen[1][1:] == [mod.SALAT_FAST, "3"]


def test_s_routes_before_the_timer_path_and_refuses_past_days():
    src = (HERE / "janus.py").read_text()
    s_at = src.index("s_count = parse_s_command(text)")
    assert s_at < src.index("text, code_fixes, bad_codes = _fix_project_codes(text)")
    block = src[s_at:s_at + 800]
    assert "STATE.day_offset" in block and "run_salat_fast" in block
