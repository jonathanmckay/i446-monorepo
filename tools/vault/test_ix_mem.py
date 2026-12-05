#!/usr/bin/env python3
"""ix-memory: sampler parsing (ps/top/jetsam), 7-day summary, and the vault_health finding."""
import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec); sys.modules[name] = mod
    spec.loader.exec_module(mod); return mod


PS = """47751     1 Mon Nov  2 03:00:03 2026     /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
47790 47751 Mon Nov  2 03:00:04 2026     /Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Versions/1/Helpers/Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer) --type=renderer
51000 50990 Tue Nov  3 01:00:00 2026     /Users/mckay/Library/Caches/ms-playwright/chromium-1/chrome-mac/Chromium.app/Contents/MacOS/Chromium --user-data-dir=/Users/mckay/.config/m5x2/appfolio_browser_state --remote-debugging-pipe
52000 1 Tue Nov  3 02:00:00 2026     /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/tmp/login-xyz
53000 1 Tue Nov  3 02:00:00 2026     /usr/bin/grep Google Chrome
"""


def test_parse_browsers_keeps_mains_only_and_reads_user_data_dir():
    m = _load("ix_mem_sample", "ix_mem_sample.py")
    bs = m.parse_browsers(PS)
    assert [(b["pid"], b["exe"], b["udd"]) for b in bs] == [
        (47751, "Google Chrome", "default"),
        (51000, "Chromium", "/Users/mckay/.config/m5x2/appfolio_browser_state"),
        (52000, "Google Chrome", "/tmp/login-xyz")]


def test_parse_top_sums_chrome_footprint_across_helpers():
    m = _load("ix_mem_sample", "ix_mem_sample.py")
    out = "PID    MEM   COMMAND\n1  2.5G+ Google Chrome He\n2  512M  Google Chrome\n3  100M- node\n4  900K  zsh\n"
    mb, n, top = m.parse_top(out)
    assert (mb, n) == (3072, 2) and top[0] == ["Google Chrome", 3072] and top[1] == ["node", 100]


def test_summary_flags_restart_extra_instance_jetsam_and_ignores_old(tmp_path, monkeypatch):
    m = _load("ix_mem_sample", "ix_mem_sample.py")
    monkeypatch.setattr(m, "_run", lambda cmd: "")
    now = dt.datetime(2026, 11, 7, 4, 40).astimezone()
    main = lambda pid, st: {"pid": pid, "ppid": 1, "start": st, "exe": "Google Chrome", "udd": "default"}
    rows = [
        {"ts": "2026-10-20T10:00:00-07:00", "browsers": [main(1, "Mon Oct 19 09:00:00 2026")], "chrome_mb": 20000},
        {"ts": "2026-11-05T10:00:00-08:00", "browsers": [main(2, "Wed Oct 28 09:00:00 2026")], "chrome_mb": 800,
         "swap_mb": 7500, "swap_total_mb": 8192, "boot": 1},
        {"ts": "2026-11-05T10:15:00-08:00", "chrome_mb": 7000, "top": [["Google Chrome", 7000]], "boot": 1,
         "browsers": [main(3, "Thu Nov  5 10:10:00 2026"),
                      {"pid": 9, "ppid": 4, "start": "x", "exe": "Google Chrome", "udd": "/tmp/login-xyz"}]},
    ]
    log = tmp_path / "ix-mem.jsonl"; log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    diag = tmp_path / "diag"; diag.mkdir()
    ips = {"memoryStatus": {"pageSize": 16384}, "largestProcess": "R",
           "processes": [{"name": "R", "rpages": 65536}, {"name": "R", "rpages": 65536}, {"name": "node", "rpages": 10},
                         {"name": "daemond", "rpages": 1280, "reason": "per-process-limit"}, {"name": "idle", "reason": None}]}
    ips_path = diag / "JetsamEvent-2026-11-05-100500.ips"
    ips_path.write_text('{"bug_type":"298"}\n' + json.dumps(ips))
    at = dt.datetime.fromisoformat("2026-11-05T10:05:00-08:00").timestamp()
    os.utime(ips_path, (at, at))
    rows[1]["free_pct"] = 68; rows[2]["free_pct"] = None       # nearest reading wins; None is skipped
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    sm = m.summarize(now, log, diag)
    rep = sm["reports"][0]
    assert rep["killed"] == [{"name": "daemond", "reason": "per-process-limit", "mb": 20}]
    assert rep["free_pct"] == 68 and rep["free_at"].startswith("2026-11-05T10:00")
    os.utime(ips_path, (at + 7200, at + 7200))                  # no sample within 30 min: no free reading
    assert "free_pct" not in m.summarize(now, log, diag)["reports"][0]
    assert sm["samples"] == 2 and sm["chrome_restarts"] == ["Thu Nov  5 10:10:00 2026"]
    assert list(sm["extra_browsers"]) == ["Google Chrome udd=/tmp/login-xyz"]
    assert sm["chrome_peak_mb"] == 7000 and sm["swap_peak_pct"] == 92
    assert sm["reports"][0]["kind"] == "jetsam" and sm["reports"][0]["top"] == "R 2.0 GB ×2"


def test_ix_memory_finding_quiet_week_is_ok_and_events_are_review_items():
    vh = _load("vault_health", "vault_health.py")
    now = dt.datetime(2026, 11, 7, 4, 40, tzinfo=vh.TZ)
    quiet = {"last": "2026-11-07T04:30:00-08:00", "top": [["claude.exe", 5000]], "automation_browsers": {"Chromium udd=x": {"n": 1}}}
    f = vh.ix_memory_finding(quiet, now)
    assert f.status == "ok" and not f.review
    bad = dict(quiet, reports=[{"kind": "jetsam", "at": "2026-11-04T10:00", "top": "R 23.6 GB ×17"}],
               chrome_restarts=["Thu Nov  5 10:10:00 2026"], boots_in_window=[1793800000],
               extra_browsers={"Google Chrome udd=/tmp/l": {"n": 2, "first": "2026-11-05T10:15", "ppid": 4}})
    f = vh.ix_memory_finding(bad, now)
    assert f.status == "fail" and f.review and f.summary == "4 memory event(s) this week"
    assert any("23.6 GB" in d for d in f.detail) and any("rebooted" in d for d in f.detail)


def test_ix_memory_finding_flags_stale_sampler():
    vh = _load("vault_health", "vault_health.py")
    f = vh.ix_memory_finding({"last": None}, dt.datetime(2026, 11, 7, tzinfo=vh.TZ))
    assert f.status == "warn" and "sampler stale" in f.detail[0]


def test_jetsam_line_names_what_was_killed_and_why():
    vh = _load("vault_health", "vault_health.py")
    base = {"kind": "jetsam", "at": "2026-11-21T03:04-08:00", "top": "Python 1.4 GB ×18"}
    assert vh._jetsam_line(base) == "jetsam 2026-11-21T03:04: Python 1.4 GB ×18"            # old summary shape
    own = dict(base, killed=[{"name": "knowledgeconstructiond", "reason": "per-process-limit", "mb": 17}],
               free_pct=68, free_at="2026-11-21T03:00:00-08:00")
    line = vh._jetsam_line(own)
    assert line == ("jetsam 2026-11-21T03:04: killed knowledgeconstructiond "
                    "(over its own limit, not system pressure); 68% memory free at 03:00")
    assert "Python" not in line
    assert vh._jetsam_line(dict(own, free_pct=None)).endswith("not system pressure)")
    pressure = dict(base, top="Google Chrome He 23.6 GB ×17", free_pct=68, free_at="2026-11-21T03:00:00-08:00",
                    killed=[{"name": n, "reason": r, "mb": 1} for n, r in
                            [("a", "vm-pageshortage"), ("a", "vm-pageshortage"), ("b", "per-process-limit"),
                             ("c", "vm-pageshortage"), ("d", "vm-pageshortage")]])
    line = vh._jetsam_line(pressure)
    assert line == ("jetsam 2026-11-21T03:04: killed a, b, c +1 more (vm-pageshortage, over its own limit); "
                    "largest group Google Chrome He 23.6 GB ×17")
    assert "free" not in line
    f = vh.ix_memory_finding({"last": "2026-11-07T04:30:00-08:00", "reports": [own]},
                             dt.datetime(2026, 11, 7, 4, 40, tzinfo=vh.TZ))
    # 2026-12-05: a daemon over its own limit is listed but does not fail the week.
    assert f.status == "ok" and not f.review and f.detail[0] == "(not counted) " + vh._jetsam_line(own)
    f = vh.ix_memory_finding({"last": "2026-11-07T04:30:00-08:00", "reports": [pressure]},
                             dt.datetime(2026, 11, 7, 4, 40, tzinfo=vh.TZ))
    assert f.status == "fail" and f.summary == "1 memory event(s) this week"


def test_swap_scored_on_gb_used_and_peak_names_its_tabs():
    vh = _load("vault_health", "vault_health.py")
    now = dt.datetime(2026, 12, 5, 7, 10, tzinfo=vh.TZ)
    base = {"last": "2026-12-05T07:00:00-08:00"}
    # 95% of a 3 GB swap file is 2.9 GB out: not an event.
    assert vh.ix_memory_finding(dict(base, swap_peak_pct=95, swap_peak_mb=2900), now).status == "ok"
    f = vh.ix_memory_finding(dict(base, swap_peak_mb=9000), now)
    assert f.status == "warn" and "swap peaked 8.8 GB used" in f.detail
    f = vh.ix_memory_finding(dict(base, chrome_peak_mb=8630, chrome_peak_at="2026-11-29T18:00:00-08:00",
                                  chrome_peak_tabs=["app.diagrams.net", "localhost:5558"], chrome_now_mb=508,
                                  chrome_calm_since="2026-11-30T17:00:00-08:00"), now)
    assert f.summary == "1 memory event(s) this week"
    assert "tabs open at the peak (2): app.diagrams.net, localhost:5558" in f.detail
    assert "Chrome now 0.5 GB, under 2 GB since 2026-11-30T17:00" in f.detail


def test_tabs_are_trimmed_to_host_and_path_and_calm_run_is_found():
    m = _load("ix_mem_sample", "ix_mem_sample.py")
    out = "https://app.diagrams.net/#G13lL3%23x, https://mail.google.com/mail/u/0/?tab=rm#inbox, http://localhost:5558/a,b\n"
    assert m.parse_tabs(out) == ["app.diagrams.net", "mail.google.com/mail/u/0", "localhost:5558/a,b"]
    s = [{"ts": "a", "chrome_mb": 500}, {"ts": "b", "chrome_mb": 8000}, {"ts": "c", "chrome_mb": 600}, {"ts": "d", "chrome_mb": 500}]
    assert m._calm_since(s) == "c" and m._calm_since(s[:2]) is None
