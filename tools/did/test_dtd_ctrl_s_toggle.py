#!/usr/bin/env python3
"""ctrl-s on the running row stops the timer; anywhere else it starts one.

JM 2026-12-17: "if I hit ctrl+s on an active task in dtd it should stop the
timer ... It didn't happen". ctrl-s ran the start script, which stops whatever
runs and starts the selected row, so the running row's timer was restarted.

Covers dtd_timer_toggle.py's decision (same precedence as the list generator)
and the real generated start script, run against a stub Toggl CLI.
"""
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dtd_timer_toggle as tt  # noqa: E402

DTD = (HERE / "dtd.sh").read_text()
NOW = 1_800_000_000
TID, OTHER = "taskaaaa0001", "taskbbbb0002"


def _timer(tmp, clean="write memo", started=NOW - 600, tid=TID):
    p = tmp / "timer"
    p.write_text(f"{clean}\t{started}\t{tid}\ti9\n")
    return p


def _decide(tmp, task_id, clean, timer=None, obs=None, out="Stopped: 10:00-10:10 write memo @i9 (10min) [id:1]"):
    calls = []
    def stop():
        calls.append(1)
        return out
    r = tt.decide(timer or tmp / "none", task_id, clean, hint_path=tmp / "hint", obs=obs, now=NOW, stop=stop)
    return r, len(calls)


def test_running_row_stops_with_elapsed_minutes(tmp_path):
    assert _decide(tmp_path, TID, "write memo", _timer(tmp_path)) == ("STOPPED 10", 1)


def test_other_row_starts_and_never_stops_here(tmp_path):
    assert _decide(tmp_path, OTHER, "other thing", _timer(tmp_path)) == ("START", 0)


def test_same_name_different_id_is_not_the_running_row(tmp_path):
    assert _decide(tmp_path, OTHER, "write memo", _timer(tmp_path)) == ("START", 0)


def test_nothing_running_starts(tmp_path):
    assert _decide(tmp_path, TID, "write memo") == ("START", 0)


def test_newer_observation_of_another_task_wins_over_stale_timer_file(tmp_path):
    obs = {"ts": NOW - 60, "desc": "other thing", "started": NOW - 120, "task_id": OTHER}
    assert _decide(tmp_path, TID, "write memo", _timer(tmp_path), obs) == ("START", 0)
    assert _decide(tmp_path, OTHER, "other thing", _timer(tmp_path), obs) == ("STOPPED 2", 1)


def test_newer_idle_observation_clears_a_stale_timer_file(tmp_path):
    obs = {"ts": NOW - 60, "desc": "", "started": 0, "task_id": ""}
    assert _decide(tmp_path, TID, "write memo", _timer(tmp_path), obs) == ("START", 0)


def test_timer_started_elsewhere_matches_by_observed_id_despite_different_text(tmp_path):
    obs = {"ts": NOW - 5, "desc": "Write  Memo - draft", "started": NOW - 1800, "task_id": TID}
    assert _decide(tmp_path, TID, "write memo", None, obs) == ("STOPPED 30", 1)


def test_name_match_only_when_no_id_is_known(tmp_path):
    obs = {"ts": NOW - 5, "desc": "Write Memo", "started": NOW - 300, "task_id": ""}
    assert _decide(tmp_path, TID, "write memo", None, obs) == ("STOPPED 5", 1)


def test_row_looked_running_but_toggl_had_nothing(tmp_path):
    assert _decide(tmp_path, TID, "write memo", _timer(tmp_path), out="No timer running.") == ("IDLE", 1)


def test_stop_clears_a_janus_hint_for_the_same_task(tmp_path):
    (tmp_path / "hint").write_text(f"write memo\t{NOW - 300}\t{TID}\n")
    assert _decide(tmp_path, TID, "write memo")[0] == "STOPPED 5"
    assert (tmp_path / "hint").read_text() == ""


def test_binding_passes_toggle_and_enter_does_not():
    assert 'ctrl-s:execute-silent($DTD_START {2} toggle)' in DTD
    enter = re.search(r"<<\s*ENTEREOF\n(.*?)\nENTEREOF\n", DTD, re.S).group(1)
    assert '"\\$START" "\\$1"' in enter and "toggle" not in enter
    assert "ctrl-s: timer start/stop" in DTD


# ── the real generated start script ─────────────────────────────────────────

def _build(tmp):
    """Expand dtd.sh's STARTEOF heredoc with zsh, against a fake HOME."""
    home = tmp / "home"
    for d in ("i446-monorepo/mcp/toggl_server", "i446-monorepo/tools/tg", "i446-monorepo/tools/did",
              ".local/state/jm"):
        (home / d).mkdir(parents=True)
    log = tmp / "toggl.log"
    (home / "i446-monorepo/mcp/toggl_server/toggl_cli.py").write_text(textwrap.dedent(f"""\
        import sys
        open({str(log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
        if sys.argv[1] == "stop":
            print("Stopped: 10:00-10:10 write memo @i9 (10min) [id:1]")
    """))
    (home / "i446-monorepo/tools/tg/tg-fast.py").write_text("print('i9')\n")
    (home / "i446-monorepo/tools/did/dtd_started.py").write_text("")
    resolve = tmp / "resolve.py"
    resolve.write_text("print('write memo (30) [50] @i9')\n")
    i = DTD.index('DTD_START="/tmp/dtd-$DTD_ID.start.sh"')
    j = DTD.index('chmod +x "$DTD_START"', i)
    block = DTD[i:j].replace('DTD_START="/tmp/dtd-$DTD_ID.start.sh"', f'DTD_START="{tmp}/start.sh"', 1)
    block = re.sub(r'DTD_TIMER_TOGGLE="[^"\n]*"', f'DTD_TIMER_TOGGLE="{HERE}/dtd_timer_toggle.py"', block, 1)
    pre = (f'DTD_ID=t; DTD_HDR="{tmp}/hdr"; DTD_TIMER="{tmp}/timer"; DTD_EVENTS="{tmp}/events"; '
           f'DTD_RESOLVE="{resolve}"; DTD_CACHE_FILE="{tmp}/cache"\n')
    gen = tmp / "gen.zsh"
    gen.write_text(pre + block)
    subprocess.run(["zsh", str(gen)], check=True, timeout=20)
    return home, log


def _run(tmp, home, *args):
    env = dict(os.environ, HOME=str(home), XDG_STATE_HOME=str(home / ".local/state"))
    env.pop("DTD_WARM", None)
    env.pop("DTD_SKIP_TTY_DRAIN", None)
    subprocess.run(["zsh", str(tmp / "start.sh"), *args], env=env, timeout=30,
                   stdin=subprocess.DEVNULL, capture_output=True)
    import time
    time.sleep(0.3)   # the backgrounded dtd_started.py record


def _log(log):
    return log.read_text().split("\n")[:-1] if log.exists() else []


def test_script_ctrl_s_on_running_row_stops_without_restart(tmp_path):
    home, log = _build(tmp_path)
    import time
    (tmp_path / "timer").write_text(f"write memo\t{int(time.time()) - 600}\t{TID}\ti9\n")
    _run(tmp_path, home, TID, "toggle")
    assert _log(log) == ["stop"]
    assert (tmp_path / "timer").read_text() == ""
    assert (tmp_path / "hdr").read_text().strip() == "■ Stopped: write memo (10m)"
    assert not (home / ".local/state/jm/dtd-started").exists()


def test_script_ctrl_s_on_another_row_starts_as_before(tmp_path):
    home, log = _build(tmp_path)
    (tmp_path / "timer").write_text(f"something else\t1\t{OTHER}\ti9\n")
    _run(tmp_path, home, TID, "toggle")
    assert _log(log) == ["stop", f"start write memo i9 --task {TID}"]
    assert (tmp_path / "timer").read_text().split("\t")[2] == TID
    assert (tmp_path / "hdr").read_text().strip() == "▶ Started: write memo → i9"
    assert TID in (home / ".local/state/jm/dtd-started").read_text()


def test_script_enter_on_running_row_still_restarts(tmp_path):
    home, log = _build(tmp_path)
    (tmp_path / "timer").write_text(f"write memo\t1\t{TID}\ti9\n")
    _run(tmp_path, home, TID)
    assert _log(log) == ["stop", f"start write memo i9 --task {TID}"]
    assert (tmp_path / "hdr").read_text().strip() == "▶ Started: write memo → i9"


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
