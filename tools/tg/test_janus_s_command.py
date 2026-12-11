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


# ─── /out /caf /hiit (2026-12-11: "a value other than s") ────────────────────
def test_parse_value_command():
    mod = _load()
    assert mod.parse_value_command("/out 10") == ("out", "10")
    assert mod.parse_value_command("  /caf -60 yesterday ") == ("caf", "-60 yesterday")
    assert mod.parse_value_command("/hiit 2") == ("hiit", "2")
    assert mod.parse_value_command("/hiit") == ("hiit", "1")
    assert mod.parse_value_command("/hiit yesterday") == ("hiit", "1 yesterday")
    assert mod.parse_value_command("/out １０") == ("out", "１０")


def test_bare_or_unrelated_text_is_not_a_value():
    mod = _load()
    for t in ("/out", "/caf", "out 10", "/outside 3", "/caffeine 5", "/s", "/ate eggs", "/hiits"):
        assert mod.parse_value_command(t) is None, t


def test_value_arg_for_day_appends_viewed_date_or_refuses():
    import datetime as dt
    mod = _load()
    day = dt.date(2026, 12, 9)
    assert mod.value_arg_for_day("10 yesterday", None) == "10 yesterday"
    assert mod.value_arg_for_day("10", day) == "10 2026-12-09"
    assert mod.value_arg_for_day("-60", day) == "-60 2026-12-09"
    assert mod.value_arg_for_day("10 yesterday", day) is None


def test_run_value_cmd_runs_the_ate_script(monkeypatch):
    mod = _load()
    seen = []

    class P:
        stdout = "out → 10 (2026-12-11, hcbi AI400)\n"
        stderr = ""

    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or P())
    assert mod.run_value_cmd("out", "10") == "out → 10 (2026-12-11, hcbi AI400)"
    assert seen[0][1:] == [str(mod.ATE_DIR / "out.py"), "10"]
    for name in mod.VALUE_CMDS:
        assert (mod.ATE_DIR / f"{name}.py").exists(), name


def test_value_routes_after_s_before_skills_and_timers():
    src = (HERE / "janus.py").read_text()
    v_at = src.index("value_cmd = parse_value_command(text)")
    assert src.index("s_count = parse_s_command(text)") < v_at
    assert v_at < src.index("skill = janus_skill.parse(text)")
    assert v_at < src.index("text, code_fixes, bad_codes = _fix_project_codes(text)")
    block = src[v_at:v_at + 900]
    assert "STATE.day_offset" in block and "run_value_cmd" in block
