#!/usr/bin/env python3
"""Regression tests for the 0s daily-review Excel writer."""
import datetime as dt
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("zeros", Path(__file__).parent / "0s.py")
z = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(z)

TODAY = dt.date(2026, 7, 14)


def test_mdy_matches_sheet_format():
    assert z._mdy(TODAY) == "7/14/26"
    assert z._mdy(dt.date(2026, 1, 1)) == "1/1/26"


def test_motivation_targets_tomorrow_row():
    mot = [f for f in z.FIELDS if f[0] == "motivation"][0]
    assert mot[2] == "D" and mot[3] == "tomorrow"


def test_daemon_items_today_and_tomorrow_and_skip_empty():
    today, tomorrow = z.daemon_writes(
        {"title": "Good day", "neon": "8", "motivation": "ship it", "win": ""})
    assert {"col": "E", "value": "Good day", "mode": "text"} in today   # text → reviewed day
    assert {"col": "K", "value": 8.0} in today                          # num stays a number
    assert tomorrow == [{"col": "D", "value": "ship it", "mode": "text"}]  # motivation → next day
    assert "H" not in [i["col"] for i in today]                         # empty field never written


def test_no_raw_applescript_writer_is_left():
    """2026-11-29: excel-http is the only writer; the ix-osa script is gone."""
    for name in ("build_applescript", "_as_applescript", "IX_OSA", "write_answers_daemon"):
        assert not hasattr(z, name)
    assert "set value of" not in (Path(__file__).parent / "0s.py").read_text()


def test_non_numeric_num_field_skipped():
    today, _tom = z.daemon_writes({"neon": "high"})
    assert "K" not in [i["col"] for i in today]


# ── Shared BackgroundWriter adoption (2026-08-11) ───────────────────────────
# 0s had NO recovery mechanism before this — an ix-osa hiccup meant an
# unhandled RuntimeError straight out of main() and the user's typed answers
# were just gone. Adopting lib/review_form_writer.py's BackgroundWriter (the
# same module xk887 now uses) backfills that, at the cost of no wall-clock
# speedup here (0s is single-page, so unlike xk887 there's no "next page" to
# usefully advance into — see the shared plan doc for why the Neon write and
# the 0l mark-done call stay serialized rather than running concurrently).

def test_main_uses_shared_background_writer():
    assert isinstance(z._writer, z.BackgroundWriter)


def test_write_failure_dumps_recovery_and_returns_nonzero(monkeypatch, tmp_path):
    import argparse
    monkeypatch.setattr(z, "RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(z, "run_form", lambda target: {"title": "typed answer"})

    def _boom(answers, target):
        raise RuntimeError("Invalid object specifier (workbook not open)")
    monkeypatch.setattr(z, "write_answers", _boom)
    monkeypatch.setattr(
        "sys.argv", ["0s.py"])

    rc = z.main()
    assert rc == 1, "a failed Neon write must make main() exit non-zero"
    assert list(tmp_path.glob("*.json")), "expected a recovery dump for the failed write"


if __name__ == "__main__":
    import sys, pytest
    sys.exit(pytest.main([__file__, "-v"]))


def test_review_date_defaults_to_yesterday():
    """0s is accrual/retrospective: with no date arg it reviews YESTERDAY, so the
    main fields land in yesterday's row (not today's)."""
    assert z._review_date(None) == dt.date.today() - dt.timedelta(days=1)


def test_review_date_arg_is_the_reviewed_day():
    assert z._review_date("2026-07-13") == dt.date(2026, 7, 13)


def test_default_run_writes_main_to_yesterday_motivation_to_today(monkeypatch):
    rd = z._review_date(None)                 # yesterday
    seen = []

    def fake(sheet, items, date, src, fallback):
        seen.append((date, [w["col"] for w in items]))
        return {"ok": True, "row": 10, "results": items}
    monkeypatch.setattr(z.neon_excel, "batch_write", fake)
    z.write_answers({"title": "x", "motivation": "m"}, rd)
    assert seen == [(z._mdy(rd), ["E"]),                              # main -> reviewed day
                    (z._mdy(rd + dt.timedelta(days=1)), ["D"])]       # motivation -> next day


def test_points_checked_is_last_and_has_no_column():
    last = z.FIELDS[-1]
    assert last[0] == "points_checked"
    assert last[2] is None and last[3] is None, "points_checked must not map to a neon column"


def test_points_checked_never_written_to_excel():
    today, tomorrow = z.daemon_writes({"points_checked": "1", "title": "x"})
    # only the real field (title) produces a write
    assert len(today) == 1 and tomorrow == []


def test_points_checked_1_marks_0l_done():
    import ast
    src = (z.__file__ and open(z.__file__).read()) or ""
    m = ast.get_source_segment(src, [n for n in ast.walk(ast.parse(src))
                                     if isinstance(n, ast.FunctionDef) and n.name == "main"][0])
    assert 'answers.get("points_checked")' in m
    assert '== "1"' in m
    assert 'str(DID_FAST), "0l"' in m, "points_checked=1 must run did-fast 0l"


def test_progress_line_printed_before_slow_neon_write():
    """User report 2026-07-25: after ^S the form restores the shell and the
    ssh Excel write runs silently for seconds — it looked like a frozen
    terminal. main() must announce the write (flushed) BEFORE it's queued
    (2026-08-11: the write itself now runs on a background thread via
    BackgroundWriter, so "before write_answers runs" became "before it's
    queued" — the announcement ordering guarantee is unchanged, if anything
    stronger now since queuing never blocks), and announce the 0l mark
    before its did-fast call."""
    import pathlib
    src = pathlib.Path(__file__).with_name("0s.py").read_text()
    main_src = src[src.index("def main()"):]
    announce = main_src.index("writing %d fields to Neon")
    queued = main_src.index("_writer.queue(_write_neon")
    assert announce < queued, "progress line must precede queuing the Excel write"
    assert "flush=True" in main_src[:queued]
    assert main_src.index("marking 0l done") < main_src.index("run_bounded(")


def test_did_fast_0l_timeout_has_headroom():
    """Bug 2026-08-04: 0s wrote to Neon but silently failed to mark 0l done
    because the did-fast subprocess call only got 60s — too little for 0l's
    own two sequential Excel round-trips (0n write ~30s + 0l-completion-time
    write ~15s) plus Todoist search/close. Must be raised well past 60."""
    import ast
    src = open(z.__file__).read()
    main_fn = [n for n in ast.walk(ast.parse(src))
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]
    def _has_0l(arg):
        if isinstance(arg, ast.Constant):
            return arg.value == "0l"
        if isinstance(arg, ast.List):
            return any(_has_0l(e) for e in arg.elts)
        return False

    calls = [n for n in ast.walk(main_fn) if isinstance(n, ast.Call)
             and (getattr(n.func, "attr", None) == "run" or getattr(n.func, "id", None) == "run_bounded")
             and any(_has_0l(a) for a in n.args)]
    assert calls, "expected a run_bounded(...) / subprocess.run(...) call passing \"0l\""
    timeout_kw = next(kw for kw in calls[0].keywords if kw.arg == "timeout")
    assert timeout_kw.value.value >= 120, "0l subprocess timeout must have headroom past 60s"


def test_did_fast_0l_call_overrides_internal_watchdog():
    """Bug 2026-08-11: raising THIS subprocess.run's own timeout to 120
    (2026-08-04 fix) wasn't sufficient — did-fast.py separately installs a
    60s SIGALRM self-kill (DIDFAST_WATCHDOG_SECS, default 60) that hard-exits
    the process with os._exit(124) regardless of how long the caller is
    willing to wait. 0l's known ~45s+ write path routinely exceeds that 60s
    default, so did-fast.py was still killing itself mid-write and 0s.py saw
    empty stdout — 0l silently stayed unmarked again. The subprocess call
    must pass DIDFAST_WATCHDOG_SECS in its env, raised well past the 60s
    default (and comfortably under this call's own 120s timeout)."""
    import ast
    src = open(z.__file__).read()
    main_fn = [n for n in ast.walk(ast.parse(src))
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]

    def _has_0l(arg):
        if isinstance(arg, ast.Constant):
            return arg.value == "0l"
        if isinstance(arg, ast.List):
            return any(_has_0l(e) for e in arg.elts)
        return False

    calls = [n for n in ast.walk(main_fn) if isinstance(n, ast.Call)
             and (getattr(n.func, "attr", None) == "run" or getattr(n.func, "id", None) == "run_bounded")
             and any(_has_0l(a) for a in n.args)]
    assert calls, "expected a run_bounded(...) / subprocess.run(...) call passing \"0l\""
    call = calls[0]
    env_kw = next((kw for kw in call.keywords if kw.arg == "env"), None)
    assert env_kw is not None, "did-fast 0l call must pass env= to override DIDFAST_WATCHDOG_SECS"

    # env= may reference a local variable (env = dict(...)) rather than an
    # inline dict — resolve it to the nearest preceding assignment in main().
    env_node = env_kw.value
    if isinstance(env_node, ast.Name):
        assigns = [n for n in ast.walk(main_fn) if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == env_node.id for t in n.targets)]
        assert assigns, f"no assignment found for env variable {env_node.id!r}"
        env_node = assigns[-1].value

    env_src = ast.get_source_segment(src, env_node)
    assert "DIDFAST_WATCHDOG_SECS" in env_src

    watchdog_val = ast.literal_eval(
        [n for n in ast.walk(env_node) if isinstance(n, ast.Constant)
         and isinstance(n.value, str) and n.value.isdigit()][-1])
    timeout_kw = next(kw for kw in call.keywords if kw.arg == "timeout")
    assert int(watchdog_val) > 60, "must exceed did-fast's 60s default watchdog"
    assert int(watchdog_val) < timeout_kw.value.value, \
        "watchdog override must stay under this call's own subprocess timeout"


def test_marked_done_requires_actual_write_success():
    """The did-fast 0l subprocess always exits 0 and reports success/failure
    inside its JSON stdout — a clean subprocess return is not proof the 0n
    write succeeded. main() must parse and check 0n_write.ok before claiming
    '0l marked done', not assume success from the absence of an exception."""
    import pathlib
    src = pathlib.Path(__file__).with_name("0s.py").read_text()
    main_src = src[src.index("def main()"):]
    block_start = main_src.index('points_checked")')
    block = main_src[block_start:block_start + 3200]
    assert "0n_write" in block, "must inspect did-fast's 0n_write result, not just catch exceptions"
    assert '.get("ok")' in block
    marked_done_idx = block.index('"0l marked done"') if '"0l marked done"' in block else block.index("0l marked done")
    ok_check_idx = block.index('.get("ok")')
    assert ok_check_idx < marked_done_idx, "success message must be gated on the actual write result"


# ── 2026-10-26: "save 0s in the background ... it hung or took > 10 seconds" ──
# A slow Excel took 7-17s per few cells, so one 17-cell batch overran the
# excel-http osascript limit (osascript_timeout) and the whole save failed.

FULL = {"title": "t", "notice": "n", "thankful": "g", "win": "w", "learn": "l", "neon": "1", "help": "1",
        "body": "6", "bodynotes": "b", "ceil1": "8", "floor1": "6", "mean": "7", "proud_others": "p",
        "learn_others": "o", "ceil2": "8", "floor2": "6", "motivation": "7"}


def test_daemon_write_goes_in_chunks_and_retries_a_timeout(monkeypatch):
    calls = []

    def fake(sheet, items, date, src, fallback):
        calls.append((date, [w["col"] for w in items]))
        if len(calls) == 1:
            return {"ok": False, "error": "osascript_timeout"}   # first chunk times out once
        return {"ok": True, "row": 10, "results": items}

    monkeypatch.setattr(z.neon_excel, "batch_write", fake)
    out = z.write_answers(FULL, dt.date(2026, 10, 25))
    today_calls = [c for c in calls if c[0] == "10/25/26"]
    assert all(len(cols) <= z.WRITE_CHUNK for _, cols in today_calls)
    assert today_calls[0][1] == today_calls[1][1]                 # the timed-out chunk was retried
    assert "wrote=17" in out


def test_daemon_write_still_fails_after_a_second_timeout(monkeypatch):
    monkeypatch.setattr(z.neon_excel, "batch_write",
                        lambda *a, **k: {"ok": False, "error": "osascript_timeout"})
    try:
        z.write_answers(FULL, dt.date(2026, 10, 25))
    except RuntimeError as e:
        assert "osascript_timeout" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_detach_spawns_a_background_child_and_tells_dtd(monkeypatch, tmp_path):
    spawned = {}

    class P:
        def __init__(self, cmd, **kw):
            spawned["cmd"], spawned["kw"] = cmd, kw

    hdr = tmp_path / "hdr"
    monkeypatch.setenv("DTD_HDR_FILE", str(hdr))
    monkeypatch.setattr(z, "LOG", tmp_path / "0s.log")
    monkeypatch.setattr(z.subprocess, "Popen", P)
    z.detach({"title": "t"}, dt.date(2026, 10, 25))
    cmd = spawned["cmd"]
    assert "--from-json" in cmd and "--unlink-json" in cmd and "--report-hdr" in cmd and "2026-10-25" in cmd
    assert spawned["kw"]["start_new_session"] is True
    assert "background" in hdr.read_text()
    Path(cmd[cmd.index("--from-json") + 1]).unlink()


def test_dtd_opens_0s_with_detach():
    src = (Path(__file__).parent.parent / "did" / "dtd.sh").read_text()
    assert 'tools/0s/0s.py --detach"' in src


# --- optimistic dtd row-hide (2026-11-12: "0l ... flash before it disappears") ---

def _hide_env(monkeypatch, tmp_path):
    f = tmp_path / "removed.ids"
    monkeypatch.setenv("DTD_TASK_ID", "CARD0L")
    monkeypatch.setenv("DTD_HIDE_IDS_FILE", str(f))
    return f


def test_detach_hides_0l_card_before_forking_when_points_checked(monkeypatch, tmp_path):
    f = _hide_env(monkeypatch, tmp_path)
    seen = {}

    class P:
        def __init__(self, cmd, **kw):
            # the hide must already be on disk when the child is forked
            seen["at_fork"] = f.read_text() if f.exists() else None
            seen["cmd"] = cmd
    monkeypatch.setattr(z, "LOG", tmp_path / "0s.log")
    monkeypatch.setattr(z.subprocess, "Popen", P)
    z.detach({"title": "t", "points_checked": "1"}, dt.date(2026, 11, 11))
    assert seen["at_fork"] == "CARD0L\n"
    Path(seen["cmd"][seen["cmd"].index("--from-json") + 1]).unlink()


def test_detach_leaves_0l_card_when_points_unchecked(monkeypatch, tmp_path):
    f = _hide_env(monkeypatch, tmp_path)
    monkeypatch.setattr(z, "LOG", tmp_path / "0s.log")
    spawned = {}
    monkeypatch.setattr(z.subprocess, "Popen", lambda cmd, **kw: spawned.setdefault("cmd", cmd))
    z.detach({"title": "t", "points_checked": ""}, dt.date(2026, 11, 11))
    assert not f.exists(), "an unchecked 0l closes no card, so nothing may be hidden"
    Path(spawned["cmd"][spawned["cmd"].index("--from-json") + 1]).unlink()


def test_mark_0l_unhides_on_timeout_and_on_unclosed_card(monkeypatch, tmp_path):
    """run_bounded raises TimeoutExpired (the historical 0l failure) -- the
    RuntimeError branch never runs, so the unhide must sit in the except path
    too. And rc 0 with todoist.closed false means the card is still open."""
    import json as _j
    import subprocess as _sp
    f = _hide_env(monkeypatch, tmp_path)
    src = Path(__file__).with_name("0s.py").read_text()
    main_src = src[src.index("def main()"):]
    block = main_src[main_src.index('points_checked")'):][:3200]
    assert "except BaseException:" in block and block.count("dtd_hide.unhide_card()") >= 3
    assert "did_fast_closed(proc.stdout)" in block
    # behavioural check of the helper the block relies on
    import dtd_hide
    f.write_text("CARD0L\n")
    assert dtd_hide.did_fast_closed(_j.dumps({"results": [{"todoist": {"closed": False}}]})) is False
    assert dtd_hide.did_fast_closed(_j.dumps({"results": [{"todoist": {"closed": True}}]})) is True
    assert dtd_hide.unhide_card() is True and f.read_text() == ""
    assert isinstance(_sp.TimeoutExpired("x", 1), BaseException)


# ── dated 0l catch-up cards (2026-11-19) ────────────────────────────────────
# "those tasks should fill out the habit for the correct day if I mark them
# done": a card named `0l 11.16` stands for the 0l habit on 11/16, i.e. the
# survey about 11/15.

def _cache(tmp_path, monkeypatch, tasks, tid="T16"):
    import json
    p = tmp_path / "task-queue.json"
    p.write_text(json.dumps({"updated": "x", "today": tasks}))
    monkeypatch.setattr(z.state_paths, "TASK_QUEUE", p)
    if tid is None:
        monkeypatch.delenv("DTD_TASK_ID", raising=False)
    else:
        monkeypatch.setenv("DTD_TASK_ID", tid)


def test_enter_on_a_dated_0l_card_reviews_the_day_before_its_stamp(monkeypatch, tmp_path):
    _cache(tmp_path, monkeypatch, [{"id": "T16", "content": "0l 11.16 (8) [20]"}])
    assert z.dated_card_review_date(dt.date(2026, 11, 19)) == dt.date(2026, 11, 15)


def test_the_live_0l_card_and_no_dtd_still_review_yesterday(monkeypatch, tmp_path):
    _cache(tmp_path, monkeypatch, [{"id": "T16", "content": "0l (8) [20]"}])
    assert z.dated_card_review_date(dt.date(2026, 11, 19)) is None
    _cache(tmp_path, monkeypatch, [{"id": "T16", "content": "0l 11.16 (8) [20]"}], tid=None)
    assert z.dated_card_review_date(dt.date(2026, 11, 19)) is None
    monkeypatch.setenv("DTD_TASK_ID", "T16")
    monkeypatch.setattr(z.state_paths, "TASK_QUEUE", tmp_path / "missing.json")
    assert z.dated_card_review_date(dt.date(2026, 11, 19)) is None


def test_a_late_survey_marks_0l_on_its_own_day_not_today(monkeypatch):
    monkeypatch.setenv("DTD_TASK_ID", "T16")
    assert z.late_0l_args(dt.date(2026, 11, 15), dt.date(2026, 11, 19)) == [
        "0l 11.16", "--task-id", "T16"]
    monkeypatch.delenv("DTD_TASK_ID")
    assert z.late_0l_args(dt.date(2026, 11, 15), dt.date(2026, 11, 19)) == ["0l 11.16"]   # /0s <date>


def test_the_normal_next_day_survey_keeps_plain_did_fast_0l():
    assert z.late_0l_args(dt.date(2026, 11, 18), dt.date(2026, 11, 19)) == []
    assert z.late_0l_args(dt.date(2026, 11, 19), dt.date(2026, 11, 19)) == []


def test_late_mark_gets_the_long_timeout_and_the_form_asks_the_card():
    import inspect
    m = inspect.getsource(z.main)
    assert "str(DID_FAST), *late]" in m and "timeout=LATE_0L_TIMEOUT" in m
    assert z.LATE_0L_TIMEOUT >= 400          # 0n-backfill budgets ~330s
    assert "dated_card_review_date() or target" in m


# --- NVC (JM 2026-12-04: the daily NVC card moved into 0s, credit to the reviewed day)

def test_nvc_points_never_written_to_0s897():
    today, tomorrow = z.daemon_writes({"nvc": "5"})
    assert today == [] and tomorrow == []


def test_nvc_better_goes_to_col_AC_of_reviewed_day():
    today, _ = z.daemon_writes({"nvc_better": "listen first"})
    assert today == [{"col": "AC", "value": "listen first", "mode": "text"}]


def test_nvc_args_target_the_reviewed_day_past_ok():
    assert z.nvc_args({"nvc": "5"}, dt.date(2026, 12, 3)) == ["nvc 5 12/3", "--past-ok"]
    assert z.nvc_args({"nvc": "2.5"}, dt.date(2026, 12, 3)) == ["nvc 2.5 12/3", "--past-ok"]


def test_nvc_blank_zero_or_junk_writes_nothing():
    for v in ("", "0", "abc", "-3"):
        assert z.nvc_args({"nvc": v}, dt.date(2026, 12, 3)) == []


def test_points_checked_still_last():
    assert z.FIELDS[-1][0] == "points_checked"


def test_nvc_only_form_is_not_treated_as_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(z, "RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(z, "run_form", lambda target: {"nvc": "4"})
    calls = []

    class P:
        stdout = '{"0n_write": {"ok": true}}'
        stderr = ""

    monkeypatch.setattr(z, "run_bounded", lambda cmd, **kw: calls.append(cmd) or P())
    monkeypatch.setattr(z, "write_answers", lambda a, t: "OK")
    monkeypatch.setattr(z.sys, "argv", ["0s.py", "2026-12-03"])
    assert z.main() == 0
    assert calls and calls[0][-2:] == ["nvc 4 12/3", "--past-ok"]


def _zs():
    import importlib.util
    import sys
    spec = importlib.util.spec_from_file_location("zs_readings", Path(__file__).resolve().parent / "0s.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


def test_0l_asks_only_for_blank_caf_and_out():
    import datetime as dt
    m = _zs()

    class Book:
        def __init__(self, vals): self.vals = vals
        def date_rows(self, sheet, days, cols): return {days[0].isoformat(): dict(zip(cols, self.vals))}

    d = dt.date(2026, 12, 5)
    assert [f[0] for f in m.blank_readings(d, Book([None, 10]))] == ["caf"]
    assert m.blank_readings(d, Book([-60, 10])) == []

    class Down:
        def date_rows(self, *a): return None
    assert [f[0] for f in m.blank_readings(d, Down())] == ["caf", "out"]   # can't tell: ask
    cmds = m.reading_cmds({"caf": "-60", "out": "10"}, d)
    assert [c[1][-1] for c in cmds] == ["-60 12/5", "10 12/5"]
    assert m.reading_cmds({"caf": "", "out": "x"}, d) == []


# ── coverage header (tools/0l/coverage.py, JM 2026-12-08) ────────────────
class _FakeProc:
    def __init__(self, done=True):
        self.done = done

    def poll(self):
        return 0 if self.done else None


def _cov_report(tmp_path, monkeypatch, day, text="coverage M 12/7\ntasks→time   50%  1/2"):
    cov = z._coverage_mod()
    monkeypatch.setattr(cov, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(z, "_coverage_mod", lambda: cov)
    return cov


def test_coverage_header_never_waits_and_picks_up_the_refresh(tmp_path, monkeypatch):
    import threading
    day = dt.date(2026, 12, 7)
    cov = _cov_report(tmp_path, monkeypatch, day)
    spawned, changed = [], threading.Event()

    def spawn():
        # the "child" writes the report, as coverage.py --summary would
        r = cov.build(day, completed=[{"id": "a", "content": "x"}], entries=[])
        cov.write(r)
        spawned.append(1)
        return _FakeProc(done=True)

    state = z.start_coverage(day, on_change=changed.set, spawn=spawn, poll=0.01)
    assert spawned and state["text"]               # returned at once with something to show
    assert changed.wait(2)
    assert state["text"].startswith("coverage M 12/7")
    assert "refreshing" not in state["text"]


def test_coverage_header_shows_cache_then_marks_a_failed_refresh(tmp_path, monkeypatch):
    import threading
    day = dt.date(2026, 12, 7)
    cov = _cov_report(tmp_path, monkeypatch, day)
    p = cov.write(cov.build(day, completed=[], entries=[]))
    old = p.stat().st_mtime - 3600
    import os as _os
    _os.utime(p, (old, old))
    changed = threading.Event()
    state = z.start_coverage(day, on_change=changed.set, spawn=lambda: _FakeProc(done=True), poll=0.01)
    assert "cached" in state["text"]
    assert changed.wait(2)
    assert "refresh failed" in state["text"]


def test_coverage_header_spawn_failure_is_one_line(monkeypatch):
    def boom():
        raise OSError("no python")
    monkeypatch.delenv("COVERAGE_OFF", raising=False)
    state = z.start_coverage(dt.date(2026, 12, 7), spawn=boom)
    assert state["text"] == "coverage unavailable"


def test_coverage_header_off_switch(monkeypatch):
    monkeypatch.setenv("COVERAGE_OFF", "1")
    called = []
    assert z.start_coverage(dt.date(2026, 12, 7), spawn=lambda: called.append(1)) == {"text": ""}
    assert not called


def test_coverage_child_is_detached_and_silent(monkeypatch, tmp_path):
    """dtd runs the form with stdout/stderr on its tty: the child must not
    inherit them, and must outlive the form (its own session)."""
    seen = {}

    class P:
        def __init__(self, argv, **kw):
            seen.update(kw, argv=argv)

        def poll(self):
            return 0
    cov = _cov_report(tmp_path, monkeypatch, dt.date(2026, 12, 7))
    monkeypatch.delenv("COVERAGE_OFF", raising=False)
    monkeypatch.setattr(z.subprocess, "Popen", P)
    z.start_coverage(dt.date(2026, 12, 7), poll=0.01)
    assert seen["start_new_session"] is True
    assert seen["stdout"] is z.subprocess.DEVNULL and seen["stderr"] is z.subprocess.DEVNULL
    assert "--deadline" in seen["argv"] and "2026-12-07" in seen["argv"]
