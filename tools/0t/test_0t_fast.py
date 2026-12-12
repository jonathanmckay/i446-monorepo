"""Regression tests for 0t-fast.py."""
from __future__ import annotations

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

# Load the hyphenated module
_PATH = Path(__file__).parent / "0t-fast.py"
_SPEC = importlib.util.spec_from_file_location("zerot_fast", _PATH)
zerot_fast = importlib.util.module_from_spec(_SPEC)
sys.modules["zerot_fast"] = zerot_fast
_SPEC.loader.exec_module(zerot_fast)


def test_get_toggl_entries_memoized_across_overlapping_callers():
    """Regression (2026-09-02): compute_tag_minutes, compute_sleep_dock,
    compute_sleep, and main() each independently call gather_entries_local
    for overlapping (yesterday, today) date pairs -- up to 4 raw HTTP fetches
    of the SAME date within a single /0t run before get_toggl_entries was
    memoized. This guards the actual fix (fetch count), not just that the
    code still runs -- a regression that re-wrapped or bypassed the
    lru_cache would still pass every other test in this file since they all
    patch get_toggl_entries directly rather than the underlying shared client."""
    zerot_fast.get_toggl_entries.cache_clear()
    calls = []

    class _FakeApi:
        @staticmethod
        def get_entries(start, end, **kw):
            calls.append((start, end))
            return []

    d1 = date(2026, 8, 31)
    d2 = date(2026, 9, 1)
    with patch.object(zerot_fast, "_toggl_api", return_value=_FakeApi):
        # Simulate the 4 overlapping call sites within one /0t run.
        zerot_fast.gather_entries_local(d1, d2)   # e.g. compute_sleep
        zerot_fast.gather_entries_local(d1)       # e.g. compute_tag_minutes
        zerot_fast.gather_entries_local(d2)       # e.g. compute_sleep_dock
        zerot_fast.gather_entries_local(d1, d2)   # e.g. main()

    assert len(calls) == 2, (
        f"expected exactly 2 underlying get_entries calls (one per distinct "
        f"date: {d1}, {d2}) across 4 overlapping gather_entries_local calls, "
        f"got {len(calls)} -- get_toggl_entries is refetching instead of "
        f"reusing its memoized result"
    )
    zerot_fast.get_toggl_entries.cache_clear()


def test_mark_night_hcmc_targets_entry_day_row():
    """night hcmc minutes must be logged to the date the entry occurred
    (yesterday), not today (2026-07-24: a backfill run stamped 7/22's minutes
    onto 7/24's row). The daemon read is addressed by the ENTRY day and the
    write goes to the row that read resolved."""
    with patch.object(zerot_fast.neon_excel, "read",
                      return_value={"ok": True, "row": 180, "value": "", "formula": ""}) as rd, \
         patch.object(zerot_fast.neon_excel, "batch_write",
                      return_value={"ok": True, "row": 180, "results": [{"ok": True}]}) as bw, \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
    assert rd.call_args.kwargs["date"] == "5/6"
    assert bw.call_args.kwargs["row"] == 180
    assert out == {"write": "OK: night hcmc=35 row=180"}
    raw.assert_not_called()


def test_mark_night_hcmc_daemon_failure_reports_error_and_never_goes_raw():
    """2026-11-29: no raw script behind the daemon. Unreachable read, failed
    write, timeout or an exception → {"error": …}, nothing written."""
    down = {"ok": False, "error": "daemon_unreachable", "fallback": True}
    with patch.object(zerot_fast.neon_excel, "read", return_value={"ok": False, "fallback": True}), \
         patch.object(zerot_fast.neon_excel, "batch_write") as bw, \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
    assert "NOT written" in out["error"] and "write" not in out
    bw.assert_not_called()
    raw.assert_not_called()
    for reply in (down, {"ok": False, "timeout": True, "error": "excel-http timed out"}):
        with patch.object(zerot_fast.neon_excel, "read",
                          return_value={"ok": True, "row": 180, "value": "", "formula": ""}), \
             patch.object(zerot_fast.neon_excel, "batch_write", return_value=dict(reply)), \
             patch.object(zerot_fast, "ix_run", create=True) as raw:
            out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
        assert reply["error"] in out["error"] and "write" not in out
        raw.assert_not_called()
    with patch.object(zerot_fast.neon_excel, "read", side_effect=OSError("ssh gone")), \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
    assert "ssh gone" in out["error"]
    raw.assert_not_called()


def test_main_passes_yesterday_to_night_hcmc():
    """The call site must hand mark_night_hcmc the entry's day (yesterday),
    never `today` (the 2026-07-24 backfill clobber)."""
    src = _PATH.read_text()
    assert "mark_night_hcmc(night_hcmc, yesterday)" in src
    assert "mark_night_hcmc(night_hcmc, today)" not in src


def test_refresh_points_cache_delegates_to_ix_refresher():
    """Regression (2026-09-19): refresh_points_cache() used to be a second,
    private openpyxl build of .points-cache.json that scp'd its output over
    Ix's copy. It only knew the per-domain + __block__ keys, while the
    canonical refresher (tools/personal-dashboard/refresh_points_cache.py,
    run by the 30-min relay) also writes __total__/__hcb_kcal__/
    __hcbp_hcbc__/__salat__/__hcmp_min__ for the Wear OS complications — so
    every morning /0t nulled the watch's points/hcb/hcmp complications until
    the next relay run. There must be exactly one writer: /0t (no Excel save since 12-12)
    then runs that same script on Ix (over SSH when not already on Ix)."""
    from unittest.mock import MagicMock

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        r = MagicMock()
        r.returncode, r.stdout, r.stderr = 0, "read 3 days; cache now 3 days\n", ""
        return r

    with patch.object(zerot_fast, "ix_run", create=True, return_value=None) as ix_run, \
         patch.object(zerot_fast.subprocess, "run", side_effect=fake_run):
        out = zerot_fast.refresh_points_cache()

    assert ix_run.call_count == 0, "no `save workbook`: the book needs no save (2026-12-12)"
    assert len(calls) == 1
    cmd = calls[0]
    assert cmd[0] in ("ssh", "bash")
    assert any("refresh-points-cache.sh" in part for part in cmd), cmd
    assert out == "read 3 days; cache now 3 days"

    src = _PATH.read_text()
    assert "_push_points_cache_to_ix" not in src, "no second writer / scp clobber"
    assert "import openpyxl" not in src, "no private openpyxl rebuild of the cache"


def test_refresh_points_cache_raises_when_ix_refresher_fails():
    """A failed remote rebuild must surface (main() reports it as
    dashboard: ERROR), not silently return success with a stale cache."""
    from unittest.mock import MagicMock
    import pytest

    r = MagicMock()
    r.returncode, r.stdout, r.stderr = 1, "", "ERROR: can't connect to the live Neon workbook"
    with patch.object(zerot_fast, "ix_run", create=True, return_value=None), \
         patch.object(zerot_fast.subprocess, "run", return_value=r):
        with pytest.raises(RuntimeError, match="live Neon workbook"):
            zerot_fast.refresh_points_cache()


def test_marks_done_then_refreshes_dtd_cache():
    """/0t records 0t in completed-today via mark_done(), but dtd only reloads on a
    cache mtime change — so 0t-fast must run did-fast --refresh-cache after marking
    done, else 0t lingers on the dtd list (regression 2026-06-30)."""
    import ast
    src = (Path(__file__).parent / "0t-fast.py").read_text()
    main = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    body = ast.get_source_segment(src, main)
    assert '"--refresh-cache"' in body, "0t-fast main() must refresh the dtd cache"
    # and it must come AFTER mark_done() so completed-today is already written
    assert body.index("mark_done()") < body.index('"--refresh-cache"'), \
        "refresh must follow mark_done()"


# ── Sleep dock ────────────────────────────────────────────────────────────────

def _te(start_local: str, dur_min: int, project_id: int | None = None,
        desc: str = "") -> dict:
    """Synthetic Toggl entry with a PDT-offset ISO start."""
    return {"id": hash((start_local, desc)), "start": start_local + "-07:00",
            "duration": dur_min * 60, "project_id": project_id,
            "description": desc}


_Y = date(2026, 8, 9)
_S = date(2026, 8, 10)
_SLEEP = zerot_fast.SLEEP_PROJECT_ID
_HCMC = zerot_fast.HCMC_PROJECT_ID


def _dock_with(entries):
    with patch.object(zerot_fast, "gather_entries_local", return_value=entries):
        return zerot_fast.compute_sleep_dock(_Y, _S)


def test_dock_abandoned_attempt_does_not_count():
    """Real night 2026-08-08→09: fall asleep 21:00 abandoned (youtube after),
    second attempt 22:00 chains into 睡觉 22:30. Bedtime = 22:00, dock 0."""
    r = _dock_with([
        _te("2026-08-09T21:00:00", 15, _HCMC, "fall asleep"),
        _te("2026-08-09T21:15:00", 45, None, "youtube"),
        _te("2026-08-09T22:00:00", 30, _HCMC, "fall asleep"),
        _te("2026-08-09T22:30:00", 89, _SLEEP, "睡觉"),
    ])
    assert r["basis"] == "fall asleep"
    assert r["late_minutes"] == 0
    assert r["dock"] == 0


def test_dock_abandoned_only_attempt_falls_back_to_sleep_start():
    """fall asleep 21:30, up again, 睡觉 23:45 with no second attempt:
    the 21:30 attempt must NOT suppress the dock."""
    r = _dock_with([
        _te("2026-08-09T21:30:00", 15, _HCMC, "fall asleep"),
        _te("2026-08-09T23:45:00", 14, _SLEEP, "睡觉"),
    ])
    assert r["basis"] == "睡觉"
    assert r["late_minutes"] == 105
    assert r["dock"] == 26.25


def test_dock_chains_through_multiple_fall_asleeps():
    r = _dock_with([
        _te("2026-08-09T22:10:00", 20, _HCMC, "fall asleep"),
        _te("2026-08-09T22:30:00", 30, _HCMC, "fall asleep"),
        _te("2026-08-09T23:00:00", 59, _SLEEP, "睡觉"),
    ])
    assert r["bedtime"].endswith("22:10")
    assert r["late_minutes"] == 10


def test_dock_cross_midnight_is_capped():
    r = _dock_with([_te("2026-08-10T00:30:00", 300, _SLEEP, "睡觉")])
    assert r["late_minutes"] == 150
    assert r["dock"] == 30.0   # 150 * 0.25 = 37.5, capped


def test_dock_midnight_wakeup_fall_asleep_ignored():
    """A 3am re-fall-asleep after a night waking must not become the bedtime."""
    r = _dock_with([
        _te("2026-08-09T21:30:00", 30, _HCMC, "fall asleep"),
        _te("2026-08-09T22:00:00", 119, _SLEEP, "睡觉"),
        _te("2026-08-10T03:00:00", 20, _HCMC, "fall asleep"),
        _te("2026-08-10T03:20:00", 200, _SLEEP, "睡觉"),
    ])
    assert r["bedtime"].endswith("21:30")
    assert r["dock"] == 0


def test_dock_in_bed_before_22_is_zero():
    r = _dock_with([_te("2026-08-09T21:15:00", 400, _SLEEP, "睡觉")])
    assert r["late_minutes"] == 0
    assert r["dock"] == 0


def test_early_bedtime_before_20_counts_as_night_sleep():
    """Regression 2026-10-11: 睡觉 19:45-23:59 + 00:00-05:47 logged only the
    post-midnight half (347 min) and docked 30分 for a 'midnight' bedtime,
    because the night window required entries to START at >=20:00."""
    entries = [
        _te("2026-08-09T19:45:00", 254, _SLEEP, "睡觉"),
        _te("2026-08-10T00:00:00", 347, _SLEEP, "睡觉"),
    ]
    r = _dock_with(entries)
    assert r["bedtime"].endswith("19:45")
    assert r["late_minutes"] == 0 and r["dock"] == 0
    with patch.object(zerot_fast, "gather_entries_local", return_value=entries):
        assert zerot_fast.compute_sleep(_Y, _S) == 601


def test_evening_nap_ending_before_20_is_not_night_sleep():
    entries = [
        _te("2026-08-09T17:00:00", 45, _SLEEP, "睡觉"),
        _te("2026-08-09T22:00:00", 480, _SLEEP, "睡觉"),
    ]
    with patch.object(zerot_fast, "gather_entries_local", return_value=entries):
        assert zerot_fast.compute_sleep(_Y, _S) == 480
    assert _dock_with(entries)["bedtime"].endswith("22:00")


def test_dock_no_entries_returns_none():
    assert _dock_with([_te("2026-08-09T21:00:00", 30, None, "reading")]) is None


def test_dock_daytime_nap_not_a_bedtime():
    """A 12:50pm weekend nap chain is outside the <14:00 guard only by luck of
    hour; the first-睡觉-of-night rule keeps the real bedtime authoritative."""
    r = _dock_with([
        _te("2026-08-09T22:30:00", 60, _SLEEP, "睡觉"),
        _te("2026-08-10T12:50:00", 10, _HCMC, "fall asleep"),
        _te("2026-08-10T13:00:00", 40, _SLEEP, "睡觉"),
    ])
    assert r["bedtime"].endswith("22:30")


def test_dock_write_goes_through_neon_excel_not_osascript():
    """0分 writes are banned from raw AppleScript; the dock must use
    lib/neon/excel (daemon + ledger)."""
    src = _PATH.read_text()
    dock_fn = src.split("def write_sleep_dock", 1)[1].split("\ndef ", 1)[0]
    assert "neon_excel.batch_append" in dock_fn
    assert "ix_run" not in dock_fn


def test_dock_write_fails_closed_when_ledger_unreachable():
    with patch.object(zerot_fast, "_dock_already_logged", return_value=None), \
         patch.object(zerot_fast.neon_excel, "batch_append") as mock_append:
        r = zerot_fast.write_sleep_dock(7.5, _Y)
    assert "error" in r
    mock_append.assert_not_called()


def test_dock_write_skips_when_already_in_ledger():
    with patch.object(zerot_fast, "_dock_already_logged", return_value=True), \
         patch.object(zerot_fast.neon_excel, "batch_append") as mock_append:
        r = zerot_fast.write_sleep_dock(7.5, _Y)
    assert "skipped" in r["write"]
    mock_append.assert_not_called()


def test_dock_write_appends_negative_term():
    with patch.object(zerot_fast, "_dock_already_logged", return_value=False), \
         patch.object(zerot_fast.neon_excel, "batch_append",
                      return_value={"ok": True, "results": [{"ok": True, "value": "139.0"}]}) as mock_append:
        r = zerot_fast.write_sleep_dock(7.5, _Y)
    assert "-7.5" in r["write"] and r["hcb_after"] == "139.0"
    kwargs = mock_append.call_args.kwargs
    # One keyed append: a rerun while the first is still queued is dropped by
    # the daemon (the ledger guard cannot see a queued dock).
    assert mock_append.call_args.args == ("0分", [{"col": "W", "value": "-7.5",
                                                  "idem": f"0t-dock:{_Y.isoformat()}"}])
    assert kwargs["date"] == "8/9"
    assert kwargs["src"] == "0t sleep-dock"


# ── Media audit ───────────────────────────────────────────────────────────────

import importlib.util as _ilu

_MA_PATH = Path(__file__).parent / "media_audit.py"
_MA_SPEC = _ilu.spec_from_file_location("media_audit_test", _MA_PATH)
ma = _ilu.module_from_spec(_MA_SPEC)
_MA_SPEC.loader.exec_module(ma)

from datetime import datetime, timedelta, timezone as _tz


def _aw_ev(start_utc: str, dur_s: int, **data) -> dict:
    return {"timestamp": start_utc, "duration": dur_s, "data": data}


def test_classify_media_titles():
    assert ma._classify("Google Chrome — MKBHD - YouTube") == "YouTube"
    assert ma._classify("Audible") == "Audible"
    assert ma._classify("Obsidian — notes.md") is None


def test_overlap_clips_to_active_intervals():
    t0 = datetime(2026, 8, 9, 20, 0, tzinfo=_tz.utc)
    active = [(t0, t0 + timedelta(minutes=10))]
    ev = (t0 + timedelta(minutes=5), t0 + timedelta(minutes=30))
    assert ma._overlap_seconds(ev, active) == 300  # only 5 min overlap


def test_media_audit_flags_large_gap():
    with patch.object(ma, "media_minutes_from_aw", return_value={"YouTube": 85.0}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 8, 9), [], lambda e: None)
    assert r["passive_total_min"] == 85
    assert r["toggl_media_min"] == 0
    assert r["flagged"] is True
    # Unreadable Screen Time is silent (2026-10-19): no note.
    assert not any("Screen Time" in n for n in r.get("notes", []))


def test_media_audit_no_flag_when_toggl_covers_it():
    entries = [{"project_id": 109932707, "duration": 80 * 60, "start": "x"}]
    ldt = lambda e: datetime(2026, 8, 9, 12, 0, tzinfo=ma.LOCAL_TZ)
    with patch.object(ma, "media_minutes_from_aw", return_value={"YouTube": 85.0}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 8, 9), entries, ldt)
    assert r["toggl_media_min"] == 80
    assert r["flagged"] is False


def test_media_audit_merges_sources_by_max_not_sum():
    with patch.object(ma, "media_minutes_from_aw", return_value={"YouTube": 60.0}), \
         patch.object(ma, "media_minutes_from_screentime", return_value={"YouTube": 45.0, "Audible": 30.0}):
        r = ma.media_audit(date(2026, 8, 9), [], lambda e: None)
    assert r["passive"]["YouTube"] == 60.0   # max, not 105
    assert r["passive"]["Audible"] == 30.0
    assert r["passive_total_min"] == 90


def test_junk_sites_highlights_time_logged_under_credit_tag():
    """2026-10-10: Verge/Techmeme/Reddit time belongs in hcmc #1 (junk); an
    hcmc #-1 entry covering it earns 媒分 it shouldn't, so /0t highlights it."""
    entries = [{"project_id": 109932707, "duration": 30 * 60, "tags": ["-1"]}]
    ldt = lambda e: datetime(2026, 10, 9, 21, 13, tzinfo=ma.LOCAL_TZ)
    with patch.object(ma, "media_minutes_from_aw", return_value={"The Verge": 9.0, "Techmeme": 3.0}), \
         patch.object(ma, "media_minutes_from_aw_web", return_value={"Reddit": 0.7}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 10, 9), entries, ldt)
    j = r["junk_sites"]
    assert j["highlight"] is True
    assert j["logged_as_junk_min"] == 0          # the #-1 entry doesn't count
    assert j["unlogged_min"] == 13
    assert "hcmc #1" in j["message"] and "The Verge 9m" in j["message"]
    assert r["flagged"] is False                 # the old gap check missed it


def test_economist_is_its_own_category_not_junk():
    with patch.object(ma, "media_minutes_from_aw", return_value={"Economist": 3.9, "The Verge": 1.2}), \
         patch.object(ma, "media_minutes_from_aw_web", return_value={}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 10, 10), [], lambda e: None)
    assert r["categories"] == {"economist": 3.9, "junk": 1.2}
    assert r["junk_sites"]["passive_min"] == 1
    assert "Economist" not in r["junk_sites"]["message"]
    assert r["passive_total_min"] == 5          # still in the overall gap check


def test_junk_sites_counts_positive_tags_and_stays_quiet_when_empty():
    entries = [{"project_id": 108359992, "duration": 20 * 60, "tags": ["2"]}]
    ldt = lambda e: datetime(2026, 10, 9, 12, 0, tzinfo=ma.LOCAL_TZ)
    with patch.object(ma, "media_minutes_from_aw", return_value={"YouTube": 15.0}), \
         patch.object(ma, "media_minutes_from_aw_web", return_value={}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 10, 9), entries, ldt)
    assert r["junk_sites"]["logged_as_junk_min"] == 20
    assert r["junk_sites"]["unlogged_min"] == 0
    with patch.object(ma, "media_minutes_from_aw", return_value={}), \
         patch.object(ma, "media_minutes_from_aw_web", return_value={}), \
         patch.object(ma, "media_minutes_from_screentime", return_value=None):
        r = ma.media_audit(date(2026, 10, 9), [], ldt)
    assert r["junk_sites"]["highlight"] is False and "message" not in r["junk_sites"]


def test_mark_done_skips_did_fast_when_0t_already_completed_today():
    """Regression guard for the 2026-09-24 dtd background-hook feature: dtd
    now backgrounds `0t-fast.py` right after ITS OWN did-fast completion of
    the 0t card, so mark_done() runs SECOND, with 0t already recorded in
    completed-today.json. did-fast's Todoist re-close guard (Step 6,
    done_today) does NOT protect the 0n write (Step 4) or the 0分 points
    append (Step 5) -- those run earlier and have no idempotency check, and
    0分's append is an additive formula, so a second did-fast call would
    double-credit points. mark_done() must detect the duplicate itself and
    never invoke did-fast at all in that case."""
    with patch.object(zerot_fast.mc, "is_duplicate_today", return_value="0t") as dup, \
         patch.object(zerot_fast.subprocess, "run") as run:
        result = zerot_fast.mark_done()
    dup.assert_called_once_with("0t")
    run.assert_not_called()
    assert "skipped" in result
    assert "error" not in result


def test_mark_done_calls_did_fast_when_0t_not_yet_completed():
    """The normal path (0t-fast.py run standalone, e.g. via cron/manual /0t,
    with 0t not already closed) must still call did-fast."""
    fake_proc = type("P", (), {"returncode": 0, "stdout": '{"results": []}', "stderr": ""})()
    with patch.object(zerot_fast.mc, "is_duplicate_today", return_value=None), \
         patch.object(zerot_fast.subprocess, "run", return_value=fake_proc) as run:
        result = zerot_fast.mark_done()
    run.assert_called_once()
    assert result == {"results": []}


def test_mark_night_hcmc_daemon_path_keeps_manual_value_and_writes_number():
    """Primary path (2026-10-19): read via the daemon; a manual value wins,
    an empty cell gets the detected minutes as a NUMBER via /batch_write."""
    writes = []
    with patch.object(zerot_fast.neon_excel, "read",
                      return_value={"ok": True, "row": 180, "col": "P", "value": "20.0", "formula": "20"}), \
         patch.object(zerot_fast, "ix_run", create=True) as ix_run:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
    assert out == {"write": "SKIPPED: manual value 20.0 kept, row=180"}
    assert ix_run.call_count == 0

    def fake_bw(sheet, items, **kw):
        writes.append((sheet, items, kw))
        return {"ok": True, "row": 180, "results": [{"ok": True, "col": "P", "value": "35"}]}
    with patch.object(zerot_fast.neon_excel, "read",
                      return_value={"ok": True, "row": 180, "col": "P", "value": "", "formula": ""}), \
         patch.object(zerot_fast.neon_excel, "batch_write", side_effect=fake_bw), \
         patch.object(zerot_fast, "ix_run", create=True) as ix_run:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 5, 6))
    assert out == {"write": "OK: night hcmc=35 row=180"}
    assert writes == [("0n", [{"col": "P", "value": 35}], {"row": 180, "src": "0t night hcmc 2026-05-06", "fallback": False})]
    assert ix_run.call_count == 0


def test_write_sleep_daemon_only_no_raw_fallback():
    calls = []

    def fake_bw(sheet, items, **kw):
        calls.append((sheet, items, kw))
        return {"ok": True, "row": 293, "results": [{"ok": True, "col": "D", "value": "493.0"}]}
    with patch.object(zerot_fast.neon_excel, "batch_write", side_effect=fake_bw), \
         patch.object(zerot_fast, "ix_run", create=True) as ix_run:
        assert zerot_fast.write_sleep(493, date(2026, 10, 19)) == "OK: sleep=493.0 row=293"
    assert calls == [("0n", [{"col": "D", "value": 493}], {"date": "10/19", "src": "0t sleep", "fallback": False})]
    assert ix_run.call_count == 0

    import pytest
    with patch.object(zerot_fast.neon_excel, "batch_write",
                      return_value={"ok": False, "error": "daemon_unreachable", "fallback": True}), \
         patch.object(zerot_fast, "ix_run", create=True) as ix_run:
        with pytest.raises(RuntimeError, match="sleep NOT written.*daemon_unreachable"):
            zerot_fast.write_sleep(493, date(2026, 10, 19))
    assert ix_run.call_count == 0, "no raw script behind the daemon (2026-11-29)"


def _main_with(monkeypatch, capsys, argv, local_today=date(2026, 11, 6)):
    monkeypatch.setattr(sys, "argv", ["0t-fast.py", *argv])
    monkeypatch.setattr(zerot_fast.daytime, "today", lambda: local_today)
    calls = []
    monkeypatch.setattr(zerot_fast, "time_checksum",
                        lambda d, interactive, ok_long=False: calls.append((d, interactive)) or {"ok": True})
    monkeypatch.setattr(zerot_fast, "release_claim", lambda: None)
    for name in ("compute_sleep", "write_sleep", "mark_done", "compute_sleep_dock"):
        monkeypatch.setattr(zerot_fast, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError(name + " must not run")))
    zerot_fast.main()
    return calls, capsys.readouterr().out


def test_check_writes_nothing(monkeypatch, capsys):
    calls, out = _main_with(monkeypatch, capsys, ["--check", "2026-11-05"])
    assert calls == [(date(2026, 11, 5), True)] and '"mode": "check"' in out


def test_past_date_is_read_only_and_names_the_credit_path(monkeypatch, capsys):
    calls, out = _main_with(monkeypatch, capsys, ["2026-11-03"])
    assert calls == [(date(2026, 11, 3), True)] and "/0n 0t 2026-11-03" in out


def test_session_flag_alone_is_a_full_run():
    assert zerot_fast.parse_args(["--session"], date(2026, 11, 6)) == (None, False, True, False)


def test_session_flag_with_yesterday_is_still_full():
    assert zerot_fast.parse_args(["--session", "2026-11-05"], date(2026, 11, 6)) == (
        date(2026, 11, 5), False, True, False)


def test_miss_in_check_mode_exits_3_with_blocks_on_stderr(monkeypatch, capsys):
    import pytest
    miss = {"date": "2026-11-05", "status": "checked", "ok": False, "missing_min": 8,
            "gaps": [{"id": 1, "start": "09:00", "end": "09:08", "minutes": 8, "fill": "x",
                      "code": "i9", "confidence": "low", "after": "", "before": ""}],
            "long_entries": []}
    monkeypatch.setattr(sys, "argv", ["0t-fast.py", "--check", "2026-11-05"])
    monkeypatch.setattr(zerot_fast.daytime, "today", lambda: date(2026, 11, 6))
    monkeypatch.setattr(zerot_fast, "time_checksum", lambda d, interactive, ok_long=False: miss)
    monkeypatch.setattr(zerot_fast, "release_claim", lambda: None)
    with pytest.raises(SystemExit) as e:
        zerot_fast.main()
    assert e.value.code == zerot_fast.CHECKSUM_MISS_EXIT
    assert "#1 09:00–09:08 8m" in capsys.readouterr().err


def test_checksum_that_could_not_run_is_not_a_miss():
    assert zerot_fast.checksum_exit("FAILED: boom") == 0
    assert zerot_fast.checksum_exit({"status": "no data", "ok": None}) == 0


def test_a_hole_outranks_a_warning():
    assert zerot_fast.checksum_exit({"ok": False, "needs_override": True}) == 3
    assert zerot_fast.checksum_exit({"ok": True, "needs_override": True}) == 4
    assert zerot_fast.checksum_exit({"ok": True, "needs_override": False}) == 0


def test_ok_long_never_falls_into_the_full_run():
    assert zerot_fast.parse_args(["--ok-long", "2026-11-05"], date(2026, 11, 6)) == (
        date(2026, 11, 5), True, False, False)


def test_ok_long_needs_a_date(monkeypatch, capsys):
    import pytest
    with pytest.raises(SystemExit) as e:
        _main_with(monkeypatch, capsys, ["--ok-long"])
    assert e.value.code == zerot_fast.USAGE_EXIT


def test_bad_date_exits_2_not_the_fallback(monkeypatch, capsys):
    import pytest
    with pytest.raises(SystemExit) as e:
        _main_with(monkeypatch, capsys, ["--ok-long", "11/5"])
    assert e.value.code == zerot_fast.USAGE_EXIT
    assert "isn't a date" in capsys.readouterr().err


def test_override_that_could_not_save_exits_2(monkeypatch, capsys):
    import pytest
    monkeypatch.setattr(sys, "argv", ["0t-fast.py", "--ok-long", "2026-11-05"])
    monkeypatch.setattr(zerot_fast.daytime, "today", lambda: date(2026, 11, 6))
    monkeypatch.setattr(zerot_fast, "time_checksum", lambda d, interactive, ok_long=False: "FAILED: disk")
    monkeypatch.setattr(zerot_fast, "release_claim", lambda: None)
    with pytest.raises(SystemExit) as e:
        zerot_fast.main()
    assert e.value.code == zerot_fast.USAGE_EXIT


def test_render_crash_is_contained(monkeypatch, capsys):
    monkeypatch.setattr(zerot_fast, "_checksum_mod", lambda: (_ for _ in ()).throw(OSError("x")))
    zerot_fast.print_checksum({"ok": False})
    assert "couldn't render" in capsys.readouterr().err


def test_unfinished_day_is_refused(monkeypatch, capsys):
    import pytest
    with pytest.raises(SystemExit) as e:
        _main_with(monkeypatch, capsys, ["2026-11-06"])
    assert e.value.code == zerot_fast.USAGE_EXIT
    assert "isn't over" in capsys.readouterr().err


# ── queued writes are accepted, never rewritten raw (2026-11-25) ─────────────

_QUEUED = {"ok": False, "queued": True, "rid": "r1", "error": "queued: ..."}


def test_write_sleep_accepts_a_queued_write_without_the_raw_script():
    with patch.object(zerot_fast.neon_excel, "batch_write", return_value=dict(_QUEUED)) as bw, \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.write_sleep(431, date(2026, 11, 25))
    assert out.startswith("QUEUED: sleep=431")
    raw.assert_not_called()
    assert bw.call_args.kwargs["fallback"] is False        # the client must not write on its own


def test_write_sleep_raises_and_writes_nothing_when_the_daemon_fails():
    import pytest
    for reply in ({"ok": False, "error": "daemon_unreachable", "fallback": True},
                  {"ok": False, "timeout": True, "error": "excel-http timed out"},
                  {"ok": False, "error": "date_not_found"}):
        with patch.object(zerot_fast.neon_excel, "batch_write", return_value=dict(reply)), \
             patch.object(zerot_fast, "ix_run", create=True) as raw:
            with pytest.raises(RuntimeError, match="sleep NOT written"):
                zerot_fast.write_sleep(431, date(2026, 11, 25))
        raw.assert_not_called()
    with patch.object(zerot_fast.neon_excel, "batch_write", side_effect=OSError("ssh gone")), \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        with pytest.raises(RuntimeError, match="ssh gone"):
            zerot_fast.write_sleep(431, date(2026, 11, 25))
    raw.assert_not_called()


def test_no_raw_neon_cell_write_left_in_0t_fast():
    """No AppleScript left at all (2026-12-12): writes go to the book through
    the daemon, and the book needs no `save workbook`."""
    src = _PATH.read_text()
    assert "set value of" not in src
    assert "ix_run" not in src and "ix-osa" not in src and 'save workbook "' not in src
    assert not hasattr(zerot_fast, "ix_run")


def test_dock_write_treats_a_queued_append_as_written():
    with patch.object(zerot_fast, "_dock_already_logged", return_value=False), \
         patch.object(zerot_fast.neon_excel, "batch_append", return_value=dict(_QUEUED)):
        r = zerot_fast.write_sleep_dock(7.5, _Y)
    assert "error" not in r and r["write"].startswith("QUEUED: -7.5")


def test_mark_night_hcmc_queued_write_and_refused_read_do_not_go_raw():
    with patch.object(zerot_fast.neon_excel, "read",
                      return_value={"ok": True, "row": 329, "value": "", "formula": ""}), \
         patch.object(zerot_fast.neon_excel, "batch_write", return_value=dict(_QUEUED)) as bw, \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 11, 24))
    assert out == {"write": "QUEUED: night hcmc=35 row=329"}
    assert bw.call_args.kwargs["fallback"] is False
    raw.assert_not_called()
    with patch.object(zerot_fast.neon_excel, "read",
                      return_value={"ok": False, "error": "queue_pending", "pending": 2}), \
         patch.object(zerot_fast.neon_excel, "batch_write") as bw, \
         patch.object(zerot_fast, "ix_run", create=True) as raw:
        out = zerot_fast.mark_night_hcmc(35, date(2026, 11, 24))
    assert out["write"].startswith("SKIPPED: Neon writes are queued")
    bw.assert_not_called()
    raw.assert_not_called()


# --- 2026-12-02: 0t double-closed across hosts (Straylight close, Ix re-close
# 6s later from a not-yet-synced completed-today), so the daily recurrence
# drifted to 12/04 and 12/03's 0t card vanished.

def test_mark_done_skips_when_spawning_did_fast_already_closed_0t(monkeypatch):
    monkeypatch.setenv("ZEROT_ALREADY_CLOSED", "1")
    with patch.object(zerot_fast.subprocess, "run") as run:
        out = zerot_fast.mark_done()
    run.assert_not_called()
    assert "skipped" in out


def test_mark_done_skips_when_todoist_says_0t_closed_on_another_host(monkeypatch):
    monkeypatch.delenv("ZEROT_ALREADY_CLOSED", raising=False)
    with patch.object(zerot_fast.mc, "is_duplicate_today", return_value=None), \
         patch.object(zerot_fast, "_todoist_says_done", return_value=True), \
         patch.object(zerot_fast.subprocess, "run") as run:
        out = zerot_fast.mark_done()
    run.assert_not_called()
    assert "skipped" in out


def test_mark_done_still_closes_when_todoist_cannot_tell(monkeypatch):
    monkeypatch.delenv("ZEROT_ALREADY_CLOSED", raising=False)
    fake = type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()
    with patch.object(zerot_fast.mc, "is_duplicate_today", return_value=None), \
         patch.object(zerot_fast, "_todoist_says_done", return_value=None), \
         patch.object(zerot_fast.subprocess, "run", return_value=fake) as run:
        zerot_fast.mark_done()
    run.assert_called_once()


def test_did_fast_run_0t_spawn_flags_0t_already_closed():
    src = (Path(__file__).parents[1] / "did" / "did-fast.py").read_text()
    line = next(l for l in src.splitlines() if l.strip().startswith("_run0t = "))
    assert "ZEROT_ALREADY_CLOSED=1" in line and "run_0t.sh" in line
