"""janus_skill: /<skill> in janus's input box opens a Claude session, nothing else does."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import janus_skill as js  # noqa: E402


def _skills(tmp_path, *names):
    for n in names:
        (tmp_path / n).mkdir()
        (tmp_path / n / "SKILL.md").write_text("x")
    return tmp_path


def test_installed_skill_parses(tmp_path):
    d = _skills(tmp_path, "-1l", "1hcb")
    assert js.parse("/-1l", d) == ("-1l", "")
    assert js.parse("  /1hcb week 49 ", d) == ("1hcb", "week 49")


def test_non_skills_fall_through(tmp_path):
    d = _skills(tmp_path, "-1l", "ate", "d", "s")
    assert js.parse("-1l", d) is None            # no slash: a timer
    assert js.parse("/nope", d) is None          # not installed
    assert js.parse("/ate eggs", d) is None      # janus answers itself
    assert js.parse("/d write memo", d) is None
    assert js.parse("/s", d) is None
    assert js.parse("/../etc", d) is None
    assert js.parse("vibing /-1l", d) is None    # slash only at the start


def test_command_quotes_prompt():
    cmd = js.command("-1l", "0612-0631 it's")
    assert cmd.endswith("'/-1l 0612-0631 it'\"'\"'s'")
    assert "claude-tracked" in cmd


# ── headless skills (JM 2026-12-08: "I want it to run automatically") ──────

def test_headless_skill_starts_detached_on_ix_not_a_window(monkeypatch):
    seen = {}

    class R:
        returncode = 0
        stderr = ""

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return R()
    monkeypatch.setattr(js.subprocess, "run", fake_run)
    monkeypatch.setattr(js, "_on_ix", lambda: False)
    msg = js.launch("-1t", "dry")
    assert seen["argv"][:1] == ["ssh"] and "ix" in seen["argv"]
    remote = seen["argv"][-1]
    assert remote.startswith("nohup ") and remote.endswith("&")
    assert "run-skill.sh -1t dry" in remote and "open-tui" not in remote
    assert "running on ix" in msg


def test_headless_on_ix_runs_locally(monkeypatch):
    seen = {}

    class R:
        returncode = 0
        stderr = ""
    monkeypatch.setattr(js.subprocess, "run", lambda argv, **kw: seen.setdefault("argv", argv) and R())
    monkeypatch.setattr(js, "_on_ix", lambda: True)
    js.launch("auton156", "yesterday")
    assert seen["argv"][:2] == ["bash", "-c"] and "auton156 yesterday" in seen["argv"][2]


def test_interactive_skill_still_opens_a_window(monkeypatch):
    seen = {}

    class R:
        returncode = 0
        stdout = "opened"
        stderr = ""
    monkeypatch.setattr(js.subprocess, "run", lambda argv, **kw: seen.setdefault("argv", argv) and R())
    js.launch("1hcb")
    assert seen["argv"][0] == js.OPEN_TUI


def test_new_results_skips_history_then_reports_new_lines(tmp_path):
    js._seen.clear()
    f = tmp_path / "skill-runs.ix.tsv"
    f.write_text("1\t/-1t\tok\t✓ /-1t · 2 entries logged\n")
    assert js.new_results(tmp_path) == []          # start-up: no replay
    with f.open("a") as fh:
        fh.write("2\t/-1t\tok\t✓ /-1t · 1 entry logged · card closed\n")
        fh.write("3\t/-1t\tfail\talready running\n")
    assert js.new_results(tmp_path) == ["✓ /-1t · 1 entry logged · card closed",
                                        "/-1t: already running"]
    assert js.new_results(tmp_path) == []


# ── past-day view (JM 2026-12-09: "pass the day and we run -1l for that day") ──

def test_with_day_prefixes_viewed_day_for_headless_skills():
    import datetime as dt
    d = dt.date(2026, 12, 8)
    assert js.with_day("-1t", "", d) == "2026-12-08"
    assert js.with_day("-1t", "dry", d) == "2026-12-08 dry"
    assert js.with_day("auton156", "2100-2130", d) == "2026-12-08 2100-2130"


def test_with_day_leaves_today_and_named_days_alone():
    import datetime as dt
    d = dt.date(2026, 12, 8)
    assert js.with_day("-1t", "dry", None) == "dry"              # today's view
    assert js.with_day("-1t", "yesterday", d) == "yesterday"
    assert js.with_day("-1t", "12/7 dry", d) == "12/7 dry"
    assert js.with_day("1hcb", "", d) == ""                      # not headless


# ── /-1l from janus is headless (JM 2026-12-26: "opens another terminal
#    window? ... it should work headless"), on the viewed day ──

def test_neg1l_runs_headless_and_never_opens_a_window(monkeypatch):
    import datetime as dt
    assert {"-1l", "-1t"} <= js.HEADLESS
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(js.subprocess, "run", fake_run)
    msg = js.launch("-1l", "")
    assert len(calls) == 1 and js.OPEN_TUI not in calls[0]       # no open-tui.sh, no window
    assert "run-skill.sh" in " ".join(calls[0]) and "-1l" in " ".join(calls[0])
    assert "running on ix" in msg
    assert js.with_day("-1l", "", dt.date(2026, 12, 8)) == "2026-12-08"
    assert js.with_day("1hcb", "", dt.date(2026, 12, 8)) == ""
