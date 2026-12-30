"""-1g form (2026-10-16): three optional lines -> build-order block goals (on ix)
+ Todoist #-1g tasks, no Claude subprocess. Save logic tested with the writers
mocked; the planning step is pure."""
import importlib.machinery
import importlib.util
import io
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent


@pytest.fixture
def form():
    loader = importlib.machinery.SourceFileLoader("one_g_form", str(HERE / "-1g-form.py"))
    spec = importlib.util.spec_from_loader("one_g_form", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


def test_plan_goals_get_points_domain_and_plain_todos_split(form):
    p = form.plan(["ship the dtd form @i447 {12}", "call dentist [5]", ""], "午")
    assert p["goals"] == [{"text": "ship the dtd form {12}", "domain": "i447"}]
    assert p["todos"] == [{"text": "call dentist [5]", "domain": "i9"}]


def test_plan_defaults_points_and_block_domain(form):
    p = form.plan(["write the memo", "", ""], "酉")
    assert p["goals"] == [{"text": "write the memo {10}", "domain": "m5x2"}]


class _RC:
    def __init__(self, rc=0):
        self.returncode, self.stdout, self.stderr = rc, "", ""


def test_all_blank_writes_nothing(form, monkeypatch):
    monkeypatch.setattr(form, "_append_on_ix", lambda *a: pytest.fail("must not write"))
    out = io.StringIO()
    assert form.save(["", "", ""], block="午", out=out) == 0
    assert "nothing written" in out.getvalue()


def test_save_appends_on_ix_creates_tasks_and_closes_ritual_once(form, monkeypatch):
    appended, created, ran = [], [], []
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: (appended.append((b, g)) or g))

    class T:
        @staticmethod
        def create_task(content, **kw):
            created.append((content, kw))
            return {"id": "x"}
    monkeypatch.setitem(sys.modules, "todoist", T)
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), _RC())[1])
    out = io.StringIO()
    rc = form.save(["fix janus @i447", "", "call dentist [5]"], block="巳", out=out)
    assert rc == 0
    assert appended == [("巳", ["fix janus {10}"])]
    assert created[0] == ("fix janus {10}", {"labels": ["#-1g", "i447"], "due_string": "today",
                                            "priority": 4, "project_id": form.GOALS_PROJECT})
    assert created[1] == ("call dentist [5]", {"labels": ["i9"], "due_string": "today"})
    # --ritual refreshes the cache itself: exactly one did-fast call, no separate --refresh-cache
    assert [c[-2:] for c in ran] == [["--ritual", "-1g"]]
    assert "1 goals, 1 todos" in out.getvalue()


def test_goals_already_in_build_order_get_no_duplicate_tasks(form, monkeypatch):
    created = []
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: [])   # all already present

    class T:
        @staticmethod
        def create_task(content, **kw):
            created.append(content)
    monkeypatch.setitem(sys.modules, "todoist", T)
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: _RC())
    form.save(["fix janus", "", ""], block="巳", out=io.StringIO())
    assert created == []


def test_todos_only_refreshes_but_does_not_close_the_ritual(form, monkeypatch):
    ran = []

    class T:
        @staticmethod
        def create_task(content, **kw):
            return {"id": "x"}
    monkeypatch.setitem(sys.modules, "todoist", T)
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), _RC())[1])
    form.save(["buy milk [3]", "", ""], block="巳", out=io.StringIO())
    assert [c[-1:] for c in ran] == [["--refresh-cache"]]


def test_ix_unreachable_writes_nothing_locally_and_dumps_recovery(form, monkeypatch, tmp_path):
    monkeypatch.setattr(form, "_on_ix", lambda: False)
    monkeypatch.setattr(form, "RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(form.nb, "append_block_goals", lambda *a, **k: pytest.fail("no local write"))
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: _RC(255) if cmd[0] == "ssh" else _RC())
    monkeypatch.setitem(sys.modules, "todoist", type("T", (), {"create_task": staticmethod(lambda *a, **k: pytest.fail("no task"))}))
    out = io.StringIO()
    assert form.save(["a goal", "", ""], block="巳", out=out) == 1
    assert "FAILED" in out.getvalue() and list(tmp_path.glob("*.json"))


def test_todoist_failure_is_reported_nonzero(form, monkeypatch):
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: g)

    class T:
        @staticmethod
        def create_task(content, **kw):
            raise RuntimeError("boom")
    monkeypatch.setitem(sys.modules, "todoist", T)
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: _RC())
    out = io.StringIO()
    assert form.save(["a goal", "", ""], block="巳", out=out) == 1
    assert "FAILED" in out.getvalue()


def test_form_has_escape_save_and_ctrl_q_discard(form):
    src = (HERE / "-1g-form.py").read_text()
    assert '@kb.add("escape")' in src and '@kb.add("c-q")' in src


def test_detach_spawns_child_and_reports_in_dtd_header(form, monkeypatch, tmp_path):
    """2026-10-17: returning to dtd waited ~5s on Todoist + Excel + refresh.
    With --detach the form hands the lines to a detached child and exits at
    once; the child reports into dtd's header file."""
    spawned = []
    monkeypatch.setattr(form.subprocess, "Popen", lambda cmd, **kw: spawned.append((cmd, kw)))
    hdr = tmp_path / "hdr"
    monkeypatch.setenv("DTD_HDR_FILE", str(hdr))
    monkeypatch.setattr(form, "LOG", tmp_path / "log")
    form.detach(["fix janus", "", ""], "巳")
    cmd, kw = spawned[0]
    assert cmd[1].endswith("-1g-form.py") and "--from-json" in cmd and cmd[cmd.index("--block") + 1] == "巳"
    assert kw["start_new_session"] is True
    import json as _j
    payload = _j.loads(Path(cmd[cmd.index("--from-json") + 1]).read_text())
    assert payload == {"goals": ["fix janus", "", ""]}
    assert hdr.read_text().startswith("⏳ -1g → 巳")


def test_save_reports_result_into_dtd_header(form, monkeypatch, tmp_path):
    hdr = tmp_path / "hdr"
    monkeypatch.setenv("DTD_HDR_FILE", str(hdr))
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: g)

    class T:
        @staticmethod
        def create_task(content, **kw):
            return {"id": "x"}
    monkeypatch.setitem(sys.modules, "todoist", T)
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: _RC())
    form.save(["a goal", "", ""], block="巳", out=io.StringIO())
    assert hdr.read_text().startswith("✓ -1g → 巳: 1 goals")


def test_main_detach_skips_blank_form(form, monkeypatch):
    monkeypatch.setattr(form, "run_form", lambda block, daily=False: ["", "", ""])
    monkeypatch.setattr(form, "detach", lambda *a: pytest.fail("blank form must not spawn"))
    monkeypatch.setattr(sys, "argv", ["-1g-form.py", "--detach", "--block", "巳"])
    assert form.main() == 0


# --- 0g daily mode (2026-10-18: "0g should also go to a form like -1g does") ---

def test_plan_daily_converts_square_to_brace_and_defaults_15(form):
    assert form.plan_daily(["ship memo @i9 {20}", "call dentist [5]", "walk"]) == \
        ["ship memo @i9 {20}", "call dentist {5}", "walk {15}"]
    assert form.plan_daily(["", "", ""]) == []
    # [N] kept when {N} coexists (square then stays domain points)
    assert form.plan_daily(["mixed [5] {10}", "", ""]) == ["mixed [5] {10}"]


def test_save_daily_appends_0g_logs_syncs_and_marks_habit(form, monkeypatch):
    monkeypatch.setattr(form, "_on_ix", lambda: True)
    appended, ran = [], []
    monkeypatch.setattr(form, "_append_on_ix",
                        lambda b, g, daily=False: (appended.append((b, g, daily)) or g))
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), _RC())[1])
    out = io.StringIO()
    assert form.save_daily(["fix janus [5]", "", "walk"], out=out) == 0
    assert appended == [("", ["fix janus {5}", "walk {15}"], True)]
    # 0g_log (set-time archive), 0g-sync (canonical Todoist path), did-fast 0g, refresh
    assert [Path(c[1]).name for c in ran] == ["0g_log.py", "0g-sync.py", "did-fast.py", "did-fast.py"]
    assert ran[0][2:] == ["fix janus {5}", "walk {15}"]
    assert ran[1][-1] == "sync" and ran[2][-1] == "0g" and ran[3][-1] == "--refresh-cache"
    assert "2 goals" in out.getvalue()


def test_save_daily_all_duplicates_skips_log_but_still_closes_card(form, monkeypatch):
    monkeypatch.setattr(form, "_on_ix", lambda: True)
    ran = []
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g, daily=False: [])
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), _RC())[1])
    assert form.save_daily(["already set", "", ""], out=io.StringIO()) == 0
    assert [Path(c[1]).name for c in ran] == ["0g-sync.py", "did-fast.py", "did-fast.py"]


def test_save_daily_ix_unreachable_dumps_recovery(form, monkeypatch, tmp_path):
    monkeypatch.setattr(form, "_on_ix", lambda: False)
    monkeypatch.setattr(form, "RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(form.nb, "append_daily_goals", lambda *a, **k: pytest.fail("no local write"))
    monkeypatch.setattr(form.subprocess, "run",
                        lambda cmd, **kw: _RC(255) if cmd[0] == "ssh" else _RC())
    out = io.StringIO()
    assert form.save_daily(["a goal", "", ""], out=out) == 1
    assert "FAILED" in out.getvalue() and list(tmp_path.glob("*.json"))


def test_daily_detach_passes_daily_flag_and_reports_header(form, monkeypatch, tmp_path):
    spawned = []
    monkeypatch.setattr(form.subprocess, "Popen", lambda cmd, **kw: spawned.append(cmd))
    hdr = tmp_path / "hdr"
    monkeypatch.setenv("DTD_HDR_FILE", str(hdr))
    monkeypatch.setattr(form, "LOG", tmp_path / "log")
    form.detach(["walk", "", ""], "巳", daily=True)
    assert "--daily" in spawned[0]
    assert hdr.read_text().startswith("⏳ 0g: saving 1 goal(s)")


def test_main_daily_routes_to_save_daily(form, monkeypatch):
    called = {}
    monkeypatch.setattr(form, "run_form", lambda block, daily=False: ["walk", "", ""])
    monkeypatch.setattr(form, "save_daily", lambda lines, **kw: called.setdefault("lines", lines) and 0 or 0)
    monkeypatch.setattr(form, "save", lambda *a, **k: pytest.fail("block save must not run"))
    monkeypatch.setattr(sys, "argv", ["-1g-form.py", "--daily"])
    assert form.main() == 0
    assert called["lines"] == ["walk", "", ""]


def test_save_daily_off_ix_runs_0g_sync_on_ix(form, monkeypatch):
    """Regression 2026-10-24: run on Straylight, 0g-sync read the LOCAL
    build-order before Syncthing delivered the goals just appended on ix,
    created no Todoist tasks, and still said "todoist synced" -- so the 0g
    goals never showed in dtd. Off ix the sync must run on ix."""
    monkeypatch.setattr(form, "_on_ix", lambda: False)
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g, daily=False: g)
    ran = []
    monkeypatch.setattr(form.subprocess, "run", lambda cmd, **kw: (ran.append(cmd), _RC())[1])
    assert form.save_daily(["go to the ocean {30}"], out=io.StringIO()) == 0
    sync = [c for c in ran if any("0g-sync.py" in str(x) for x in c)]
    assert len(sync) == 1 and sync[0][0] == "ssh" and "ix" in sync[0]
    assert sync[0][-1].endswith("0g-sync.py sync")


# --- line-1 prefill from 0₲ (2026-11-02) ---

BO = """## 0₲
- [x] done already {20}
- [ ] Good interviews, then rest {40}
- [ ] tasks to 80 [5]
### 以后的目标
- [ ] later thing {10}

## -1₲
- 未 ☀️
    - [ ] good interviews, then rest {10}
- 申
    - [ ]
"""


def test_zerog_prefill_skips_goals_already_in_block_and_strips_points(form):
    assert form.zerog_prefill(BO, "申") == "Good interviews, then rest"
    # already a 未 goal (case/points-insensitive) -> next open 0g goal, lone [N] dropped
    assert form.zerog_prefill(BO, "未") == "tasks to 80"
    assert form.zerog_prefill("## -1₲\n- 申\n", "申") is None


def test_zerog_prefill_ignores_subsection_goals(form):
    assert form.zerog_prefill("## 0₲\n- [ ]\n### 以后的目标\n- [ ] later {10}\n", "申") is None


def _drive(form, monkeypatch, tmp_path, keys):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    bo = tmp_path / "bo.md"
    bo.write_text(BO)
    monkeypatch.setattr(form.nb, "BUILD_ORDER", bo)
    with create_pipe_input() as inp:
        inp.send_text(keys)
        with create_app_session(input=inp, output=DummyOutput()):
            return form.run_form("申")


def test_form_untouched_prefill_is_submitted_unsplit(form, monkeypatch, tmp_path):
    out = _drive(form, monkeypatch, tmp_path, "\x13")          # ^S save untouched
    assert out == ["- Good interviews, then rest", "", ""]
    assert [g["text"] for g in form.plan(out, "申")["goals"]] == ["Good interviews, then rest {10}"]


def test_form_typing_replaces_prefill(form, monkeypatch, tmp_path):
    assert _drive(form, monkeypatch, tmp_path, "x\x13") == ["x", "", ""]


def test_form_typing_then_erasing_does_not_resurrect_prefill(form, monkeypatch, tmp_path):
    assert _drive(form, monkeypatch, tmp_path, "x\x7f\x13") == ["", "", ""]


def test_form_backspace_dismisses_prefill(form, monkeypatch, tmp_path):
    assert _drive(form, monkeypatch, tmp_path, "\x7f\x13") == ["", "", ""]


def test_form_typing_over_prefill_records_a_rejection(form, monkeypatch, tmp_path):
    """2026-11-09: declining the ghost must count, so the third form offers a new goal."""
    rej = tmp_path / "rej.json"
    monkeypatch.setenv("JM_1G_PREFILL_REJECTS", str(rej))
    monkeypatch.setattr(form.nb, "zerog_day", lambda now=None: "2026-11-09")
    assert _drive(form, monkeypatch, tmp_path, "x\x13") == ["x", "", ""]
    assert form.nb.load_prefill_rejects() == {"good interviews, then rest": 1}
    assert _drive(form, monkeypatch, tmp_path, "\x7f\x13") == ["", "", ""]   # dismiss + blank save
    assert form.nb.load_prefill_rejects() == {"good interviews, then rest": 2}
    # third form: the twice-rejected goal is gone, the next open 0g goal is the ghost
    assert _drive(form, monkeypatch, tmp_path, "\x13") == ["- tasks to 80", "", ""]


def test_form_accepting_prefill_records_nothing(form, monkeypatch, tmp_path):
    rej = tmp_path / "rej.json"
    monkeypatch.setenv("JM_1G_PREFILL_REJECTS", str(rej))
    assert _drive(form, monkeypatch, tmp_path, "\x13") == ["- Good interviews, then rest", "", ""]
    assert _drive(form, monkeypatch, tmp_path, "Good interviews, then rest\x13")[0] == "Good interviews, then rest"
    assert not rej.exists()


# --- history pool (2026-12-26): ghost from JM's own block goals, digits pick ---

def _drive_hist(form, monkeypatch, tmp_path, keys, bo_text="## 0₲\n- [ ] \n\n## -1₲\n- 申\n    - [ ]\n"):
    import datetime as dt
    hist = tmp_path / "hist"
    hist.mkdir()
    day = form.goal_history._zerog_day() - dt.timedelta(days=1)
    (hist / f"{day:%Y.%m.%d}-build-order.md").write_text(
        "## -1₲\n- 申 ☀️\n    - [x] 200分 「10」 {10}\n    - [x] Call Cody [15] {10}\n"
        "- 酉\n    - [ ] Schedule things, maybe {10}\n")
    monkeypatch.setenv("JM_1G_HISTORY_ROOTS", str(hist))
    monkeypatch.setenv("JM_1G_PREFILL_REJECTS", str(tmp_path / "rej.json"))
    logged = []
    monkeypatch.setattr(form.nb, "log_1g_suggestions", lambda *a, **k: logged.append((a, k)))
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    bo = tmp_path / "bo.md"
    bo.write_text(bo_text)
    monkeypatch.setattr(form.nb, "BUILD_ORDER", bo)
    with create_pipe_input() as inp:
        inp.send_text(keys)
        with create_app_session(input=inp, output=DummyOutput()):
            return form.run_form("申"), logged


def test_form_with_no_0g_ghosts_the_top_history_goal(form, monkeypatch, tmp_path):
    out, logged = _drive_hist(form, monkeypatch, tmp_path, "\x13")
    assert out == ["- 200分 「10」", "", ""]
    (block, shown, raw, picks, custom, _reason), kw = logged[0]
    assert [s["source"] for s in shown] == ["hist", "hist", "carry"]
    assert picks == [1] and custom == [] and kw["mode"] == "form"


def test_form_digit_takes_a_pool_item_and_logs_the_pick(form, monkeypatch, tmp_path):
    out, logged = _drive_hist(form, monkeypatch, tmp_path, "x\r3\x13")
    assert out == ["x", "- Schedule things, maybe", ""]
    assert [g["text"] for g in form.plan(out, "申")["goals"]] == ["x {10}", "Schedule things, maybe {10}"]
    (_b, _shown, raw, picks, custom, _r), _kw = logged[0]
    assert picks == [3] and custom == ["x"] and raw == "3 | x"
    assert form.nb.load_prefill_rejects() == {"200分 「10」": 1}   # ghost was typed over


def test_form_cancel_logs_the_pool_as_skip(form, monkeypatch, tmp_path):
    out, logged = _drive_hist(form, monkeypatch, tmp_path, "\x11")
    assert out is None
    (_b, shown, raw, picks, custom, _r), _kw = logged[0]
    assert len(shown) == 3 and raw == "" and picks == []


# --- optimistic dtd row-hide (2026-11-12: "-1g ... flash before it disappears") ---

def _hide_env(monkeypatch, tmp_path):
    f = tmp_path / "removed.ids"
    monkeypatch.setenv("DTD_TASK_ID", "CARD1G")
    monkeypatch.setenv("DTD_HIDE_IDS_FILE", str(f))
    return f


def test_detach_hides_card_before_fork_only_when_a_goal_closes_it(form, monkeypatch, tmp_path):
    f = _hide_env(monkeypatch, tmp_path)
    monkeypatch.setattr(form, "LOG", tmp_path / "log")
    seen = []
    monkeypatch.setattr(form.subprocess, "Popen",
                        lambda cmd, **kw: seen.append(f.read_text() if f.exists() else None))
    # todos-only input closes no card: nothing hidden
    form.detach(["@i9 fix janus [5]", "", ""], "巳")
    assert form.plan(["@i9 fix janus [5]"], "巳")["goals"] == []
    assert seen == [None]
    # a goal -> --ritual -1g will close the card: hidden BEFORE Popen
    form.detach(["ship the thing", "", ""], "巳")
    assert seen[-1] == "CARD1G\n"
    # 0g daily mode likewise
    f.unlink()
    form.detach(["daily goal", "", ""], "巳", daily=True)
    assert seen[-1] == "CARD1G\n"


def test_save_unhides_when_did_fast_does_not_confirm_the_close(form, monkeypatch, tmp_path):
    import io
    import json as _j
    import subprocess as _sp
    f = _hide_env(monkeypatch, tmp_path)
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: g)

    class T:
        @staticmethod
        def create_task(content, **kw):
            return {"id": "x"}
    monkeypatch.setitem(sys.modules, "todoist", T)

    def run_with(stdout=None, rc=0, raise_timeout=False):
        def _run(cmd, **kw):
            if raise_timeout:
                raise _sp.TimeoutExpired(cmd, 120)
            r = _RC(rc)
            r.stdout = stdout or ""
            return r
        monkeypatch.setattr(form.subprocess, "run", _run)

    # confirmed close: the hide stays
    f.write_text("CARD1G\n")
    run_with(_j.dumps({"todoist": {"closed": True}}))
    assert form.save(["a goal", "", ""], block="巳", out=io.StringIO()) == 0
    assert f.read_text() == "CARD1G\n"
    # rc 0 but no card matched: unhide, and say so, without failing the save
    f.write_text("CARD1G\n")
    run_with(_j.dumps({"todoist": {"closed": False, "note": "no open -1neon task matched"}}))
    out = io.StringIO()
    assert form.save(["a goal", "", ""], block="巳", out=out) == 0
    assert f.read_text() == "" and "card not closed" in out.getvalue()
    # timeout: unhide and report FAILED
    f.write_text("CARD1G\n")
    run_with(raise_timeout=True)
    out = io.StringIO()
    assert form.save(["a goal", "", ""], block="巳", out=out) == 1
    assert f.read_text() == "" and "FAILED" in out.getvalue()
    # build-order write failure returns before did-fast runs: unhide there too
    f.write_text("CARD1G\n")
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g: (_ for _ in ()).throw(RuntimeError("ssh")))
    monkeypatch.setattr(form, "_dump_recovery", lambda *a: tmp_path / "rec")
    assert form.save(["a goal", "", ""], block="巳", out=io.StringIO()) == 1
    assert f.read_text() == ""


def test_save_daily_checks_the_0g_close_not_the_refresh(form, monkeypatch, tmp_path):
    import io
    import json as _j
    f = _hide_env(monkeypatch, tmp_path)
    monkeypatch.setattr(form, "_append_on_ix", lambda b, g, daily=False: g)
    monkeypatch.setattr(form, "_zerog_sync", lambda: _RC(0))
    calls = []

    def _run(cmd, **kw):
        calls.append(cmd[2:])
        r = _RC(0)
        if cmd[2:] == ["0g"]:
            r.stdout = _j.dumps({"results": [{"todoist": {"closed": True}}]})
        return r
    monkeypatch.setattr(form.subprocess, "run", _run)
    f.write_text("CARD1G\n")
    assert form.save_daily(["daily goal"], out=io.StringIO()) == 0
    assert ["0g"] in calls and ["--refresh-cache"] in calls
    assert f.read_text() == "CARD1G\n", "a confirmed 0g close keeps the hide; the refresh's empty stdout must not unhide"


# ── 2026-12-29 12:27: hotspot down for six minutes. Both forms made one ssh
# attempt, dumped the goals to RECOVERY_DIR and stopped; nothing reads that
# directory, so the 0g goal was never written. The detached child now waits.
def _offline_then_back(form, monkeypatch, tmp_path, fails, rc=255):
    """ssh to ix fails `fails` times, then answers. Returns the ssh call log."""
    calls = []

    def _run(cmd, **kw):
        if cmd[0] != "ssh":
            return _RC()
        calls.append(cmd)
        if len(calls) <= fails:
            r = _RC(rc)
            r.stderr = "ssh: Could not resolve hostname ix.local: nodename nor servname provided, or not known"
            return r
        r = _RC()
        r.stdout = '["a goal {15}"]' if "python3" in cmd else ""
        return r
    monkeypatch.setattr(form, "_on_ix", lambda: False)
    monkeypatch.setattr(form, "RECOVERY_DIR", tmp_path / "rec")
    monkeypatch.setattr(form.subprocess, "run", _run)
    monkeypatch.setattr(form.time, "sleep", lambda s: None)
    monkeypatch.setattr(form, "_run_did_fast", lambda *a, **k: None)
    monkeypatch.setattr(form, "_zerog_sync", lambda: _RC())
    monkeypatch.setenv("DTD_HDR_FILE", str(tmp_path / "hdr"))
    return calls


def test_detached_daily_save_waits_for_ix_and_then_writes(form, monkeypatch, tmp_path):
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=3)
    monkeypatch.setenv(form.form_detach.ENV_PARENT, "999999")
    hdrs = []
    monkeypatch.setattr(form, "_hdr", hdrs.append)
    out = io.StringIO()
    assert form.save_daily(["a goal", "", ""], out=out) == 0
    assert len(calls) == 4                                  # 3 unreachable, then the write
    assert hdrs[0].startswith("⏳ 0g: Ix unreachable") and "✗" not in hdrs[0] and "failed" not in hdrs[0].lower()
    assert hdrs[-1].startswith("✓ 0g: 1 goals")
    assert not list((tmp_path / "rec").glob("*.json"))      # written: the saved copy is gone


def test_detached_block_save_waits_for_ix_and_then_writes(form, monkeypatch, tmp_path):
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=2)
    monkeypatch.setenv(form.form_detach.ENV_PARENT, "999999")
    monkeypatch.setattr(form.nb, "current_block", lambda h: "未")
    created = []
    monkeypatch.setitem(sys.modules, "todoist", type("T", (), {
        "create_task": staticmethod(lambda c, **k: created.append(c))}))
    out = io.StringIO()
    assert form.save(["a goal {15}", "", ""], block="未", out=out) == 0
    assert len(calls) == 3 and created == ["a goal {15}"]
    assert not list((tmp_path / "rec").glob("*.json"))


def test_wait_gives_up_at_the_deadline_with_one_saved_copy(form, monkeypatch, tmp_path):
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=10 ** 6)
    monkeypatch.setenv(form.form_detach.ENV_PARENT, "999999")
    monkeypatch.setenv("JM_1G_RETRY_S", "60")
    clock = iter(range(0, 10 ** 6, 25))                     # each look at the clock is 25s later
    monkeypatch.setattr(form.time, "time", lambda: next(clock))
    out = io.StringIO()
    assert form.save_daily(["a goal", "", ""], out=out) == 1
    last = out.getvalue().strip().splitlines()[-1]
    assert last.startswith("✗ 0g FAILED") and "still unreachable after 1 min" in last
    recs = list((tmp_path / "rec").glob("*.json"))
    assert len(recs) == 1 and str(recs[0]) in last          # one copy, and the message names it
    assert 2 <= len(calls) < 10


def test_block_goal_is_not_written_into_a_later_block(form, monkeypatch, tmp_path):
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=1)
    monkeypatch.setenv(form.form_detach.ENV_PARENT, "999999")
    monkeypatch.setattr(form.nb, "current_block", lambda h: "申")   # 未 is over
    monkeypatch.setitem(sys.modules, "todoist", type("T", (), {
        "create_task": staticmethod(lambda *a, **k: pytest.fail("no task"))}))
    out = io.StringIO()
    assert form.save(["a goal", "", ""], block="未", out=out) == 1
    assert len(calls) == 1 and "block 未 ended" in out.getvalue()
    assert len(list((tmp_path / "rec").glob("*.json"))) == 1


def test_no_wait_in_the_foreground_or_when_ix_itself_refuses(form, monkeypatch, tmp_path):
    # foreground caller (no detached-child marker): fails at once, as before
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=5)
    monkeypatch.delenv(form.form_detach.ENV_PARENT, raising=False)
    assert form.save_daily(["a goal", "", ""], out=io.StringIO()) == 1 and len(calls) == 1
    # detached, but ix answered and its python refused (rc 1): retrying would repeat it
    calls = _offline_then_back(form, monkeypatch, tmp_path, fails=5, rc=1)
    monkeypatch.setenv(form.form_detach.ENV_PARENT, "999999")
    assert form.save_daily(["a goal", "", ""], out=io.StringIO()) == 1 and len(calls) == 1
