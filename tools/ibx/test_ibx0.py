"""Regression tests for ibx0.py."""
import ast
import re
import time
from datetime import datetime, timezone
from pathlib import Path

IBX_ALL_PY = Path(__file__).parent / "ibx0.py"


def test_outlook_wait_not_gated_on_empty_inbox():
    """
    Bug: ibx blocks on 'waiting for outlook, teams...' even when fast sources
    (Gmail/iMsg/Slack) already returned items to review. Should only block
    when there are NO items to show.

    Fix: gate the wait on 'not all_items' — only block when inbox is truly empty
    and slow sources haven't finished yet.
    """
    source = IBX_ALL_PY.read_text()
    lines = source.splitlines()

    # Find the slow-source wait block (the one with slow_pending)
    for i, line in enumerate(lines):
        if "slow_pending" in line and "waiting for" in lines[min(i + 1, len(lines) - 1)]:
            context = "\n".join(lines[max(0, i - 5):i + 1])
            assert "not all_items" in context, (
                "Slow-source wait must be gated on 'not all_items' — "
                "don't block when there are already items to review"
            )
            return
    raise AssertionError("slow-source wait block not found")


# ── Response time feature tests ──────────────────────────────────────────────

def test_parse_received_at_exists():
    """_parse_received_at must be defined and handle all item types."""
    tree = ast.parse(IBX_ALL_PY.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_parse_received_at":
            source = ast.get_source_segment(IBX_ALL_PY.read_text(), node)
            assert "email" in source, "_parse_received_at must handle email type"
            assert "slack" in source, "_parse_received_at must handle slack type"
            assert "imsg" in source, "_parse_received_at must handle imsg type"
            return
    raise AssertionError("_parse_received_at function not found")


def test_print_response_stats_exists():
    """_print_response_stats must be defined and show the running day average.
    (Refactored: the running average now comes from the SQLite archive_log via
    _day_avg_response, not the old in-memory _response_times list.)"""
    tree = ast.parse(IBX_ALL_PY.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_print_response_stats":
            source = ast.get_source_segment(IBX_ALL_PY.read_text(), node)
            assert "_compute_response_min" in source, \
                "_print_response_stats must compute the response time via _compute_response_min"
            assert "_day_avg_response" in source, \
                "_print_response_stats must show the running day average via _day_avg_response"
            return
    raise AssertionError("_print_response_stats function not found")


def test_response_stats_called_after_every_reply():
    """Every do_reply call site must be followed by _print_response_stats."""
    source = IBX_ALL_PY.read_text()
    lines = source.splitlines()

    reply_sites = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        # Find do_reply calls that are NOT the function definition
        if "do_reply(item," in stripped and not stripped.startswith("def "):
            reply_sites.append(i)

    assert len(reply_sites) >= 4, f"Expected >=4 do_reply call sites, found {len(reply_sites)}"

    for line_num in reply_sites:
        # Check that _print_response_stats appears within 3 lines after do_reply
        after = "\n".join(lines[line_num:line_num + 4])
        assert "_print_response_stats" in after, (
            f"do_reply at line {line_num + 1} is not followed by _print_response_stats. "
            "Every reply must show response time stats."
        )


def test_normalize_sets_received_at():
    """All normalize functions must set received_at on the returned item."""
    source = IBX_ALL_PY.read_text()

    for func_name in ("normalize_email", "normalize_imsg", "normalize_slack"):
        assert f'"received_at"' in source or "'received_at'" in source, \
            f"{func_name} must set received_at on normalized items"

    # Check that fetch_outlook and fetch_teams also set received_at
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("fetch_outlook", "fetch_teams"):
            func_source = ast.get_source_segment(source, node)
            assert "received_at" in func_source, \
                f"{node.name} must set received_at on fetched items"


def test_response_times_tracker_exists():
    """Response times must be tracked. (Refactored from an in-memory
    _response_times list to the SQLite archive_log, whose response_min column
    records each reply's response time and persists across restarts.)"""
    source = IBX_ALL_PY.read_text()
    assert "archive_log" in source, "Module must track responses in the archive_log table"
    assert "response_min" in source, "archive_log must record response_min for replies"
    assert "_day_avg_response" in source, \
        "Must expose a running day-average over the tracked responses"


def test_response_times_persisted_to_disk():
    """Response stats must persist across restarts. (Refactored: now the on-disk
    SQLite archive_log, replacing the old _load_/_save_response_times JSON.)"""
    source = IBX_ALL_PY.read_text()
    assert "_ARCHIVE_DB_PATH" in source, \
        "archive_log must live at an on-disk path (_ARCHIVE_DB_PATH) to survive restarts"
    assert "sqlite3" in source, "persistence must use sqlite3"
    assert "_day_avg_response" in source, \
        "day average must be read back from the persisted archive_log"
    # Persistence happens when a reply/archive is logged: _log_archive writes the
    # response_min row into the on-disk archive_log.
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_log_archive":
            func_source = ast.get_source_segment(source, node)
            assert "response_min" in func_source or "archive_log" in func_source, \
                "_log_archive must persist the response time into archive_log"
            return
    raise AssertionError("_log_archive function not found")


def test_pipe_through_tracks_response_stats():
    """Pipe-through reply commands (p/P) must call _print_response_stats."""
    source = IBX_ALL_PY.read_text()
    lines = source.splitlines()

    pipe_sites = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if "pipe_through(" in stripped and not stripped.startswith("def "):
            pipe_sites.append(i)

    assert len(pipe_sites) >= 2, \
        f"Expected >=2 pipe_through call sites, found {len(pipe_sites)}"

    for line_num in pipe_sites:
        # Check that _print_response_stats appears within 6 lines after pipe_through
        after = "\n".join(lines[line_num:line_num + 7])
        assert "_print_response_stats" in after, (
            f"pipe_through at line {line_num + 1} is not followed by "
            "_print_response_stats. Pipe-through replies must track response time."
        )


# ── Single-line status feature tests ─────────────────────────────────────────

def test_fetch_functions_use_update_status():
    """fetch_emails/imsgs/slack must call _update_status, not console.print for progress."""
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)

    for func_name in ("fetch_emails", "fetch_imsgs", "fetch_slack"):
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == func_name:
                func_source = ast.get_source_segment(source, node)
                assert "_update_status" in func_source, \
                    f"{func_name} must use _update_status for progress reporting"
                break


def test_status_line_function_exists():
    """_status_line must exist and reference all source names."""
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_status_line":
            func_source = ast.get_source_segment(source, node)
            assert "_fetch_status" in func_source, \
                "_status_line must read from _fetch_status dict"
            return
    raise AssertionError("_status_line function not found")


def test_live_display_used_in_main():
    """main() must start and stop a Live display for the status line."""
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            func_source = ast.get_source_segment(source, node)
            assert "_live" in func_source, "main must use _live for status display"
            assert ".start()" in func_source, "main must start the Live display"
            assert ".stop()" in func_source, "main must stop the Live display"
            return
    raise AssertionError("main function not found")


def test_drainer_done_event_prevents_race():
    """
    Bug: after _fetch_done fires, the main thread used a 0.3s sleep hoping
    _bg_drainer would finish its final drain. If the drainer was slow, items
    sat in _bg_injected and the main thread declared 'Inbox zero' despite
    having items. Manifested as 'teams: 4 to review' followed by 'Inbox zero'.

    Fix: _bg_drainer must set a _drainer_done event after its final drain,
    and the main thread must wait on _drainer_done instead of sleeping.
    """
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)

    # _bg_drainer must set _drainer_done
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_bg_drainer":
            func_source = ast.get_source_segment(source, node)
            assert "_drainer_done.set()" in func_source, (
                "_bg_drainer must signal _drainer_done after final drain"
            )
            break
    else:
        raise AssertionError("_bg_drainer function not found")

    # main() must wait on _drainer_done, not use time.sleep for drain sync
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            func_source = ast.get_source_segment(source, node)
            assert "_drainer_done.wait(" in func_source, (
                "main must wait on _drainer_done event instead of sleeping"
            )
            return
    raise AssertionError("main function not found")


def test_final_fetch_includes_teams():
    """
    Bug: the 'final parallel fetch before declaring inbox zero' only checked
    email, imsg, slack, and outlook — Teams was missing. If all items were
    Teams messages, the final sweep would miss them entirely.

    Fix: include fetch_teams in the final fetch list.
    """
    source = IBX_ALL_PY.read_text()
    # The final parallel fetch builds a `fetchers` list and appends the teams
    # fetcher when Teams is active. (Refactored from the old "One final parallel
    # fetch" inline block.)
    assert '("teams", fetch_teams)' in source, (
        'Final parallel fetch must register the teams fetcher: ("teams", fetch_teams)'
    )


def test_wrapper_supports_force_refresh():
    """
    Bug: ibx0_wrapper.sh used 'sleep $POLL_INTERVAL' after inbox zero,
    which couldn't be interrupted. Users had to wait the full 60s or Ctrl+C.

    Fix: Use 'read -t' so any keypress forces an immediate refresh.
    """
    wrapper = Path(__file__).parent / "ibx0_wrapper.sh"
    text = wrapper.read_text()
    assert "read -t" in text, (
        "ibx0_wrapper.sh must use 'read -t' for interruptible wait, not 'sleep'"
    )
    assert "Enter to refresh" in text or "enter to refresh" in text.lower(), (
        "ibx0_wrapper.sh must tell the user they can press Enter to refresh"
    )


def test_display_card_truncates_long_lines():
    """
    Bug: When card body content had lines longer than terminal width, they
    wrapped into multiple terminal lines. This confused readline's cursor
    tracking at the input() prompt, making backspace/delete stop working.

    Fix: display_card must truncate individual lines to terminal width and
    cap total line count to prevent excessive wrapping.
    """
    source = IBX_ALL_PY.read_text()
    assert "get_terminal_size" in source or "term_width" in source, (
        "display_card must check terminal width to truncate long lines"
    )
    # Body section must limit lines
    assert "body_lines" in source or "splitlines" in source, (
        "display_card must split body into lines for truncation"
    )


def test_fast_source_wait_breaks_on_items():
    """
    Bug: The fast-source wait loop (up to 8s) only broke when ALL three fast
    sources (email, imsg, slack) had reported. If a slow source like Teams
    returned items first, the user still had to wait up to 8s before seeing
    any card.

    Fix: Also break out of the wait loop when _incoming queue has items,
    so the first card is shown as soon as ANY source returns results.
    """
    source = IBX_ALL_PY.read_text()
    lines = source.splitlines()

    for i, line in enumerate(lines):
        if "fast_deadline" in line and "time.time() + " in line:
            # Find the while loop that follows
            block = "\n".join(lines[i:i + 10])
            assert "_incoming.empty()" in block or "_incoming" in block, (
                "Fast-source wait loop must break when items are already "
                "queued in _incoming, not just when all fast sources finish"
            )
            return
    raise AssertionError("fast_deadline wait loop not found in main()")


def test_drainer_wait_is_nonblocking():
    """
    Bug: _drainer_done.wait(timeout=5) blocked for up to 5 additional seconds
    after the fast-source wait, even when items were already drained and ready.
    Combined with the 8s fast-source wait, users waited ~13s before seeing
    the first card.

    Fix: Use a near-zero timeout (≤0.5s). The main loop already handles
    late-arriving items via _bg_injected injection.
    """
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            func_source = ast.get_source_segment(source, node)
            # Find _drainer_done.wait calls and check timeout values
            import re
            waits = re.findall(r'_drainer_done\.wait\(timeout=(\d+(?:\.\d+)?)\)', func_source)
            assert waits, "_drainer_done.wait() call not found in main()"
            for t in waits:
                assert float(t) <= 0.5, (
                    f"_drainer_done.wait timeout is {t}s — must be ≤0.5s "
                    "to avoid blocking card display. Late items are handled "
                    "by the main loop's _bg_injected injection."
                )
            return
    raise AssertionError("main() function not found")


def test_background_injection_after_input_not_before_card():
    """
    Bug: Background item arrivals and poll messages were printed at the TOP
    of the main loop, between card display iterations. This interrupted the
    card the user was reading — e.g. printing "+ 2 item(s) arrived in
    background" in the middle of reading a Teams DM.

    Fix: Move background injection and poll message printing to AFTER
    user_input = input("> "), so the card + prompt are shown uninterrupted.
    Background items are silently queued until the user acts.
    """
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            func_source = ast.get_source_segment(source, node)
            lines = func_source.splitlines()

            # Find the main card loop's input(">") and "arrived in background" print
            input_line = None
            arrived_line = None
            for i, line in enumerate(lines):
                if ('read_command("> ")' in line or 'input("> ")' in line) and input_line is None:
                    input_line = i
                if "arrived in background" in line:
                    arrived_line = i

            assert input_line is not None, "input prompt not found in main()"
            assert arrived_line is not None, "background arrival print not found in main()"

            assert arrived_line > input_line, (
                f"Background arrival message (line {arrived_line}) must come AFTER "
                f"input prompt (line {input_line}), not before card display. "
                "Printing during card view interrupts the user."
            )
            return
    raise AssertionError("main() function not found")


def test_response_stats_uses_dashboard_clamp():
    """Bug: /ibx '⏱ Response time' didn't match the project blocking dashboard.

    The dashboard clamps via comms_response_clamp.clamp_response_hours_unix
    (resets at PST midnight, caps at 24h). ibx0 used a raw `now - received`
    delta. _print_response_stats must call the same clamp so the numbers align.
    """
    source = IBX_ALL_PY.read_text()
    tree = ast.parse(source)
    # The clamp now lives in _compute_response_min (called by _print_response_stats),
    # so the displayed minutes use the same clamp as the dashboard.
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_compute_response_min":
            func_source = ast.get_source_segment(source, node)
            assert "clamp_response_hours_unix" in func_source, (
                "_compute_response_min must apply clamp_response_hours_unix "
                "from comms_response_clamp so /ibx numbers match the "
                "project blocking dashboard"
            )
            return
    raise AssertionError("_compute_response_min function not found")


def test_clamp_imported_from_dashboard():
    """ibx0 must import the clamp helper from personal-dashboard's
    comms_response_clamp module (single source of truth)."""
    source = IBX_ALL_PY.read_text()
    assert "comms_response_clamp" in source, (
        "ibx0 must import from comms_response_clamp (shared with dashboard)"
    )
    assert "clamp_response_hours_unix" in source, (
        "ibx0 must import clamp_response_hours_unix"
    )


# ── Slack resolution polling ────────────────────────────────────────────────

def test_email_uid_uses_rfc_message_id():
    """
    Bug: same email delivered to multiple accounts (or appearing as multiple
    Gmail messages in one account) showed up twice because _item_uid used the
    Gmail API message ID, which differs per copy. RFC Message-ID is the same
    for all copies of the same email.

    Fix: _item_uid for emails must prefer RFC Message-ID (email['message_id'])
    over the Gmail API ID, so duplicate copies are recognized as the same item.
    """
    source = IBX_ALL_PY.read_text()
    # Find _item_uid function body
    fn_start = source.index("def _item_uid(")
    fn_end = source.index("\ndef ", fn_start + 1)
    fn_body = source[fn_start:fn_end]
    assert "message_id" in fn_body, (
        "_item_uid must use RFC Message-ID for email dedup, not just Gmail API ID"
    )


def test_notify_sent_plays_sound_and_shows_indicator():
    """
    Bug: only iMessage played a sound on send. Other channels (Gmail, Slack,
    Teams, Outlook) gave no audible or visual feedback after replying.

    Fix: _notify_sent() plays a system sound and prints an envelope indicator.
    All reply confirmation paths must call it instead of bare console.print.
    """
    source = IBX_ALL_PY.read_text()
    assert "def _notify_sent(" in source, (
        "_notify_sent helper must exist"
    )
    assert "afplay" in source[source.index("def _notify_sent("):source.index("\ndef ", source.index("def _notify_sent(") + 1)], (
        "_notify_sent must play a system sound via afplay"
    )
    # No remaining bare "Sent + done" prints (all should use _notify_sent)
    assert 'console.print("[green]Sent + done.' not in source, (
        "All send confirmations must use _notify_sent(), not bare console.print"
    )


def test_poll_resolved_checks_slack():
    """
    Bug: _poll_resolved and check_resolved_now only checked email and imsg,
    never Slack. Archived Slack threads reappeared on every background fetch
    because they were never added to the resolved set.

    Fix: both functions must check Slack read state (last_read vs latest_ts).
    """
    source = IBX_ALL_PY.read_text()

    # _poll_resolved must handle slack
    poll_fn_start = source.index("def _poll_resolved(")
    poll_fn_end = source.index("\ndef ", poll_fn_start + 1)
    poll_body = source[poll_fn_start:poll_fn_end]
    assert '"slack"' in poll_body, (
        "_poll_resolved must check Slack items for resolution"
    )
    assert "last_read" in poll_body, (
        "_poll_resolved Slack check must compare last_read timestamp"
    )

    # check_resolved_now must handle slack
    check_fn_start = source.index("def check_resolved_now(")
    check_fn_end = source.index("\ndef ", check_fn_start + 1)
    check_body = source[check_fn_start:check_fn_end]
    assert '"slack"' in check_body, (
        "check_resolved_now must check Slack items for resolution"
    )
    assert "last_read" in check_body, (
        "check_resolved_now Slack check must compare last_read timestamp"
    )


# --- Per-habit inbox counts + auto-close (2026-11-12) -------------------------
# Replaces the first-inbox-zero-of-day batch close. JM: badge each inbox card in
# dtd with its pending count and close it only after a SUCCESSFUL ping returned
# zero. Rubber-duck rules: the queue is windowed to the previous block, so a
# bare zero at 00:05 is meaningless -> headless/timer runs never close.

def _exec_autoclose_ns(tmp_path, calls, hour=10, tty=True, env=None):
    """Extract the auto-close helpers from ibx0.py and exec them with stubs."""
    import ast as _ast
    src = IBX_ALL_PY.read_text()
    tree = _ast.parse(src)
    keep = {"_autoclose_allowed", "_autodone_today", "_write_autodone",
            "_autoclose_habits", "_publish_snapshot", "_AUTOCLOSE_EARLIEST_HOUR"}
    nodes = [n for n in tree.body
             if (isinstance(n, _ast.FunctionDef) and n.name in keep)
             or (isinstance(n, _ast.Assign)
                 and any(isinstance(t, _ast.Name) and t.id in keep for t in n.targets))]
    assert {getattr(n, "name", "") for n in nodes} >= keep - {"_AUTOCLOSE_EARLIEST_HOUR"}
    code = compile(_ast.Module(body=nodes, type_ignores=[]), str(IBX_ALL_PY), "exec")

    import inbox_counts as ic
    import json, threading, datetime as _dt

    class _Proc:
        returncode = 0; stdout = "ok"; stderr = ""

    class _Sub:
        DEVNULL = -3
        @staticmethod
        def run(cmd, **kw):
            calls.append(("run", tuple(cmd))); return _Proc()
        @staticmethod
        def Popen(cmd, **kw):
            calls.append(("popen", tuple(cmd)))

    class _Thread:  # run synchronously so tests can assert right away
        def __init__(self, target=None, daemon=None): self._t = target
        def start(self): self._t()

    class _Stdin:
        def isatty(self): return tty

    class _Now:
        @staticmethod
        def now():
            return _dt.datetime(2026, 11, 12, hour, 5)

    ns = {
        "Path": Path, "datetime": _Now, "json": json, "os": type("os", (), {"environ": env or {}}),
        "sys": type("sys", (), {"stdin": _Stdin()}), "subprocess": _Sub,
        "threading": type("th", (), {"Thread": _Thread, "Event": threading.Event}),
        "console": type("c", (), {"print": staticmethod(lambda *a, **k: None)})(),
        "_ic": ic, "OSError": OSError, "FileNotFoundError": FileNotFoundError,
        "_item_uid": lambda it: it.get("uid"),
        "_latest_cycle": {"ok": {}}, "_snap_dirty": threading.Event(),
    }
    exec(code, ns)
    ns["_DID_FAST"] = tmp_path / "did-fast.py"
    ns["_AUTODONE_JSON"] = tmp_path / ".autodone.json"
    ns["_LEGACY_AUTODONE"] = tmp_path / ".last-autodone-date"
    return ns


def _snap(**habits):
    return {"habits": {h: {"count": c, "ok": ok} for h, (c, ok) in habits.items()}}


def test_autoclose_closes_only_ok_and_empty_habits_once(tmp_path):
    calls = []
    ns = _exec_autoclose_ns(tmp_path, calls)
    todo = ns["_autoclose_habits"](_snap(**{
        "ibx m5x2": (0, True), "slack m5x2": (0, True),
        "ibx i9": (0, False),      # ping failed: never closed
        "ibx s897": (2, True),     # still pending
    }))
    assert sorted(todo) == ["ibx m5x2", "slack m5x2"]
    runs = [c for c in calls if c[0] == "run"]
    assert len(runs) == 1 and runs[0][1][-1] == "ibx m5x2, slack m5x2"
    assert any(c[0] == "popen" and "--refresh-cache" in c[1] for c in calls)
    # same day, same zero: no second did-fast
    calls.clear()
    assert ns["_autoclose_habits"](_snap(**{"ibx m5x2": (0, True)})) == []
    assert not calls


def test_legacy_ibx0_date_file_means_all_done(tmp_path):
    calls = []
    ns = _exec_autoclose_ns(tmp_path, calls)
    ns["_LEGACY_AUTODONE"].write_text("2026-11-12\n")
    assert ns["_autoclose_habits"](_snap(**{"ibx m5x2": (0, True)})) == []
    assert not calls


def test_failed_did_fast_releases_the_claim_for_a_retry(tmp_path):
    calls = []
    ns = _exec_autoclose_ns(tmp_path, calls)
    class _Bad:
        returncode = 1; stdout = ""; stderr = "boom"
    ns["subprocess"].run = staticmethod(lambda cmd, **kw: (calls.append(("run", tuple(cmd))), _Bad())[1])
    ns["_autoclose_habits"](_snap(**{"ibx m5x2": (0, True)}))
    assert "ibx m5x2" not in ns["_autodone_today"]()


def test_no_autoclose_for_timer_reruns_headless_or_before_mao(tmp_path):
    for kw in ({"env": {"IBX_AUTORUN": "1"}}, {"tty": False}, {"hour": 2}):
        calls = []
        ns = _exec_autoclose_ns(tmp_path, calls, **kw)
        assert ns["_autoclose_habits"](_snap(**{"ibx m5x2": (0, True)})) == [], kw
        assert not calls, kw
    assert _exec_autoclose_ns(tmp_path, [], hour=4)["_autoclose_allowed"]()


def test_publish_snapshot_counts_live_queue_once_per_cycle(tmp_path, monkeypatch):
    import inbox_counts as ic
    monkeypatch.setattr(ic, "Z_IBX", tmp_path / "z_ibx")
    calls = []
    ns = _exec_autoclose_ns(tmp_path, calls)
    ns["_latest_cycle"]["ok"] = {"gmail:m5c7": True, "gmail:gmail": True, "imsg": True}
    pending = [{"uid": 1, "type": "email", "_data": {"email": {"_account": "m5c7"}}},
               {"uid": 1, "type": "email", "_data": {"email": {"_account": "m5c7"}}}]  # dup uid
    assert ns["_publish_snapshot"](pending) is None            # nothing new fetched yet
    ns["_snap_dirty"].set()
    snap = ns["_publish_snapshot"](pending)
    assert snap["habits"]["ibx m5x2"] == {"count": 1, "ok": True}
    assert snap["habits"]["ibx s897"] == {"count": 0, "ok": True, "badge_count": 0, "badge_ok": True}
    assert list((tmp_path / "z_ibx").glob("inbox-counts-*.json"))
    # ibx s897 was proven empty -> closed; ibx m5x2 still pending -> not
    runs = [c for c in calls if c[0] == "run"]
    assert runs and runs[0][1][-1] == "ibx s897"
    assert not ns["_snap_dirty"].is_set()                        # consumed


def test_old_batch_close_is_gone_and_counts_mode_never_closes():
    src = IBX_ALL_PY.read_text()
    assert "_mark_ibx0_habits_if_first_today" not in src
    assert "_IBX0_HABITS" not in src
    i = src.index("def headless_counts(")
    body = src[i:src.index('if __name__ == "__main__":', i)]
    assert "_autoclose_habits" not in body and "_publish_snapshot" not in body
    assert "write_snapshot" in body and 'os.environ["IBX_HEADLESS"] = "1"' in body


def test_unchanged_snapshot_is_rewritten_well_before_badge_expiry():
    """JM 2026-12-04: ibx s897 at zero showed nothing in CLI dtd. An unchanged
    snapshot was rewritten only at 9 min old, so with the 5 min launchd tick
    it could reach 14 min, and Syncthing lag pushed it past the 15 min badge
    expiry on Straylight. Worst case now: threshold + one tick + 2 min sync."""
    import plistlib
    import inbox_counts as ic
    src = IBX_ALL_PY.read_text()
    i = src.index("def headless_counts(")
    assert "prev_age < UNCHANGED_REWRITE_S" in src[i:src.index("\ndef ", i + 1)]
    m = re.search(r"^UNCHANGED_REWRITE_S = (\d+)", src, re.M)
    plist = Path(__file__).resolve().parents[2] / "scripts" / "launchd" / "com.jm.ibx-counts.plist"
    tick = plistlib.loads(plist.read_bytes())["StartInterval"] if plist.exists() else 300
    assert int(m.group(1)) + tick + 120 < ic.MAX_AGE_S


def test_fetchers_report_per_channel_success():
    src = IBX_ALL_PY.read_text()
    def body(name):
        i = src.index(f"def {name}(")
        return src[i:src.index("\ndef ", i + 1)]
    em = body("fetch_emails")
    assert '_chan_flags[f"gmail:{name}"] = True' in em and '_chan_flags[f"gmail:{name}"] = False' in em
    im = body("fetch_imsgs")
    assert '_chan_flags["imsg"] = True' in im and '_chan_flags["imsg"] = False' in im
    sl = body("fetch_slack")
    assert '_chan_flags[f"slack:{workspace}"] = True' in sl and '_chan_flags[f"slack:{workspace}"] = False' in sl
    # Outlook/Teams: [] is also the dead-Agency answer, so only the sentinel counts
    assert 'getattr(_outlook, "last_fetch_ok", None) is True' in body("fetch_outlook")
    assert 'getattr(_teams, "last_fetch_ok", None) is True' in body("fetch_teams")
    for mod in ("outlook_agency.py", "teams_agency.py"):
        m = (IBX_ALL_PY.parent / mod).read_text()
        assert "last_fetch_ok = False" in m and "    last_fetch_ok = True" in m


def test_cycle_trusts_only_sources_that_returned_in_time():
    src = IBX_ALL_PY.read_text()
    i = src.index("def _fetch_cycle(")
    body = src[i:src.index("\ndef ", i + 1)]
    assert "returned.add(name)" in body and "fut.result(timeout=max(0.0, deadline - _time.monotonic()))" in body
    j = src.index("def _cycle_channel_ok(")
    cb = src[j:src.index("\ndef ", j + 1)]
    assert "for src in returned_sources:" in cb and "_chan_flags.get(ch)" in cb
    # the background loop and the initial drainer both hand the cycle to the main thread
    assert src.count("_snap_dirty.set()") >= 2
    assert "_latest_cycle[\"ok\"] = _cycle_channel_ok(_returned_init)" in src


def test_wrapper_marks_timer_reruns():
    w = (IBX_ALL_PY.parent / "ibx0_wrapper.sh").read_text()
    assert 'IBX_AUTORUN="$AUTORUN" python3 "$SCRIPT"' in w
    assert "AUTORUN=1" in w and 'AUTORUN=""' in w


# ── Regression: archived iMessage threads must not be re-injected by the ──
# ── background fetch (2026-06-06: archived iMessages reappearing in /inbound) ──

def _load_drop_stale_imsg(processed_map):
    """Extract _drop_stale_imsg from ibx0.py and exec it with a stub _imsg."""
    import ast as _ast
    tree = _ast.parse(IBX_ALL_PY.read_text())
    fn = next(n for n in _ast.walk(tree)
              if isinstance(n, _ast.FunctionDef) and n.name == "_drop_stale_imsg")
    code = _ast.get_source_segment(IBX_ALL_PY.read_text(), fn)

    class _StubImsg:
        @staticmethod
        def load_processed():
            return processed_map

    ns = {"_imsg": _StubImsg}
    exec(code, ns)
    return ns["_drop_stale_imsg"]


def _imsg_item(chat_identifier, latest_apple_ts):
    return {"type": "imsg",
            "_data": {"thread": {"chat_identifier": chat_identifier,
                                 "latest_apple_ts": latest_apple_ts}}}


def test_bg_drain_drops_archived_imsg_thread():
    """A staged copy fetched BEFORE the user archived the thread must be
    dropped at drain time (its latest ts <= processed watermark)."""
    drop = _load_drop_stale_imsg({"+15551234567": 1000})
    stale = _imsg_item("+15551234567", 1000)   # snapshot from before archive
    out = drop([stale])
    assert out == [], "archived thread copy must not re-enter the queue"


def test_bg_drain_keeps_genuinely_new_messages():
    """New inbound after the archive (ts > watermark) must still surface."""
    drop = _load_drop_stale_imsg({"+15551234567": 1000})
    fresh = _imsg_item("+15551234567", 2000)
    assert drop([fresh]) == [fresh]


def test_bg_drain_keeps_unseen_threads_and_other_types():
    drop = _load_drop_stale_imsg({})
    unseen = _imsg_item("+15559999999", 500)
    email = {"type": "email", "_data": {"email": {"id": "x"}}}
    assert drop([unseen, email]) == [unseen, email]


def test_drain_sites_apply_stale_filter():
    """Both mid-session bg_injected drains must route staged items through
    _drop_stale_imsg before re-injecting into the queue."""
    src = IBX_ALL_PY.read_text()
    # Drains now route through _drop_suppressed (stale-imsg + day-skips)
    assert src.count("_drop_suppressed(staged)") >= 2, (
        "both bg_injected drain sites must filter staged items through "
        "_drop_suppressed"
    )
    assert "_drop_day_skipped(_drop_stale_imsg(items))" in src, (
        "_drop_suppressed must compose the stale-imsg and day-skip filters"
    )


# ── Regression: skips must persist across sessions for one day ──
# (2026-06-06: same Family thread shown 4x in one day — the 's' skip list
# was in-memory per session, so every new inbound session re-surfaced it.)

def _load_day_skip_fns(tmp_path, today="2026-06-06"):
    """Exec the day-skip helpers from ibx0.py with stubbed deps."""
    import ast as _ast, json as _json
    src = IBX_ALL_PY.read_text()
    tree = _ast.parse(src)
    code = []
    for n in _ast.walk(tree):
        if isinstance(n, _ast.FunctionDef) and n.name in (
                "_load_day_skips", "_save_day_skip", "_drop_day_skipped"):
            code.append(_ast.get_source_segment(src, n))
    assert len(code) == 3, "day-skip helpers missing from ibx0.py"

    class _FakeDate:
        @staticmethod
        def today():
            class _D:
                def isoformat(self):
                    return today
            return _D()

    import datetime as _dt
    ns = {
        "json": _json,
        "Path": Path,
        "_DAY_SKIPS_FILE": tmp_path / "day-skips.json",
        "_item_uid": lambda it: ("imsg", it["_data"]["thread"]["chat_identifier"])
                     if it["type"] == "imsg" else (it["type"], it.get("id", "x")),
    }
    exec("\n\n".join(code), ns)
    # Patch date.today inside the functions via module datetime
    return ns


def _imsg_card(ident, ts):
    return {"type": "imsg",
            "_data": {"thread": {"chat_identifier": ident, "latest_apple_ts": ts}}}


def test_day_skip_suppresses_across_sessions(tmp_path):
    ns = _load_day_skip_fns(tmp_path)
    fam = _imsg_card("chat313", 1000)
    ns["_save_day_skip"](fam)                       # session 1 skips it
    # session 2: same thread, same latest ts → suppressed
    assert ns["_drop_day_skipped"]([_imsg_card("chat313", 1000)]) == []


def test_day_skip_newer_message_resurfaces(tmp_path):
    ns = _load_day_skip_fns(tmp_path)
    ns["_save_day_skip"](_imsg_card("chat313", 1000))
    fresh = _imsg_card("chat313", 2000)             # genuinely new inbound
    assert ns["_drop_day_skipped"]([fresh]) == [fresh]


def test_day_skip_resets_on_new_day(tmp_path):
    import json as _json
    ns = _load_day_skip_fns(tmp_path)
    # Write skips dated yesterday directly
    (tmp_path / "day-skips.json").write_text(_json.dumps(
        {"date": "2026-06-05", "skips": {str(("imsg", "chat313")): 1000}}))
    item = _imsg_card("chat313", 1000)
    assert ns["_drop_day_skipped"]([item]) == [item], \
        "yesterday's skips must not suppress today"


def test_unskipped_items_untouched(tmp_path):
    ns = _load_day_skip_fns(tmp_path)
    ns["_save_day_skip"](_imsg_card("chat313", 1000))
    other = _imsg_card("chat999", 500)
    email = {"type": "email", "id": "e1", "_data": {}}
    assert ns["_drop_day_skipped"]([other, email]) == [other, email]


def test_skipped_cycle_respects_day_skips():
    """Regression (2026-06-06, 5th Family sighting): the end-of-queue
    'Cycling through skipped' must filter through _drop_day_skipped so
    's'-skipped items don't re-show in the same session."""
    src = IBX_ALL_PY.read_text()
    cycle_idx = src.index("Cycling through")
    # The day-skip filter must be applied to `skipped` shortly before the cycle
    window = src[max(0, cycle_idx - 600):cycle_idx]
    assert "skipped = _drop_day_skipped(skipped)" in window, (
        "the skipped-cycle must drop day-skipped items before re-showing"
    )


# ── Block-window message filter ───────────────────────────────────────────────

class _FakeTwoN:
    """Stand-in for the -2n module exposing the block API ibx0 relies on."""
    BLOCKS = [
        ("卯", "04:00", "05:59"), ("辰", "06:00", "07:59"),
        ("巳", "08:00", "09:59"), ("午", "10:00", "11:59"),
        ("未", "12:00", "13:59"), ("申", "14:00", "15:59"),
        ("酉", "16:00", "17:59"), ("戌", "18:00", "19:59"),
        ("亥", "20:00", "21:59"),
    ]
    def __init__(self, now):
        self._now = now
    def get_current_block(self):
        idx = max(0, min(8, (self._now.hour - 4) // 2))
        n, s, e = self.BLOCKS[idx]
        return idx, n, s, e
    def get_previous_block(self):
        idx, _, _, _ = self.get_current_block()
        pi = max(0, idx - 1)
        n, s, e = self.BLOCKS[pi]
        return pi, n, s, e


def _window(now):
    import ibx0
    ibx0._two_n = _FakeTwoN(now)
    return datetime.fromtimestamp(ibx0._block_window_start(now))


def test_block_window_uses_previous_block_start():
    """Outside 卯/辰, the window anchors to the *previous* block's start."""
    assert _window(datetime(2026, 6, 28, 14, 30)) == datetime(2026, 6, 28, 12, 0)  # 申 → 未
    assert _window(datetime(2026, 6, 28, 9, 15)) == datetime(2026, 6, 28, 6, 0)    # 巳 → 辰
    assert _window(datetime(2026, 6, 28, 23, 0)) == datetime(2026, 6, 28, 18, 0)   # 亥 → 戌


def test_block_window_morning_extends_to_yesterday_8pm():
    """In 卯/辰 (and the overnight clamp to 卯) the window reaches back to
    yesterday 20:00 to sweep the overnight backlog."""
    assert _window(datetime(2026, 6, 28, 6, 30)) == datetime(2026, 6, 27, 20, 0)   # 辰
    assert _window(datetime(2026, 6, 28, 5, 10)) == datetime(2026, 6, 27, 20, 0)   # 卯
    assert _window(datetime(2026, 6, 28, 2, 0)) == datetime(2026, 6, 27, 20, 0)    # clamp→卯


def test_drop_outside_block_keeps_in_window_and_unknown():
    """Items at/after window_start are kept; unparseable timestamps (0.0) are
    kept on purpose; older items are dropped."""
    import ibx0
    ws = datetime(2026, 6, 28, 12, 0).timestamp()
    items = [
        {"received_at": datetime(2026, 6, 28, 13, 0).timestamp()},  # in window
        {"received_at": datetime(2026, 6, 28, 11, 0).timestamp()},  # too old
        {"received_at": 0.0},                                        # unknown → keep
    ]
    kept = ibx0._drop_outside_block(items, ws)
    assert len(kept) == 2
    assert {"received_at": datetime(2026, 6, 28, 11, 0).timestamp()} not in kept


def test_drop_outside_block_no_window_is_noop():
    """A 0.0 window_start (block info unavailable) disables filtering."""
    import ibx0
    items = [{"received_at": 1.0}, {"received_at": 0.0}]
    assert ibx0._drop_outside_block(items, 0.0) == items


def test_fetch_cycle_does_not_wait_for_a_hung_source(monkeypatch):
    """2026-12-12: `with ThreadPoolExecutor` joined every fetcher on the way
    out, so a Slack fetch that hung past the timeout held --counts until its
    150 s alarm killed it (exit 3, no snapshot, ibxm5x2-auto step_failed 31
    times in a week). Headless cycles pass wait=False: the cycle returns at
    the timeout with the sources that answered, and --counts leaves through
    os._exit so the stuck thread is never joined."""
    import threading, time
    import ibx0
    release = threading.Event()
    monkeypatch.setattr(ibx0, "fetch_emails", lambda skip_triage=True: ["mail"])
    monkeypatch.setattr(ibx0, "fetch_imsgs", lambda: [])
    monkeypatch.setattr(ibx0, "fetch_slack", lambda: release.wait(30) and [])
    monkeypatch.setattr(ibx0, "_outlook_active", lambda: False)
    monkeypatch.setattr(ibx0, "_teams_active", lambda: False)
    t0 = time.monotonic()
    try:
        items, returned = ibx0._fetch_cycle(timeout=0.3, wait=False)
    finally:
        took = time.monotonic() - t0
        release.set()
    assert took < 5 and returned == {"email", "imsg"} and items == ["mail"]
    src = IBX_ALL_PY.read_text()
    assert "_fetch_cycle(skip_triage=True, timeout=timeout, wait=False)" in src
    main = src[src.index('if "--counts" in sys.argv[1:]:'):]
    assert "os._exit(0)" in main[:500]
