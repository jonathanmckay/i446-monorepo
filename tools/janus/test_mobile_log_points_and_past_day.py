"""2026-10-26 iOS janus requests:
- the log toast says what 分 went where (did-fast results → "credits"),
- a logged row's right column shows the 分 credited (timeline logged_points),
- swipes work on previous days (log / edit / split / delete / fill carry the
  viewed date; did-fast gets M/D + --past-ok).
Toggl and did-fast are always mocked."""
import datetime as dt
import json

from test_mobile import _entry, jm  # noqa: F401


def _fake_did(jm, monkeypatch, results, seen=None):
    def fake_run(cmd, **kw):
        if seen is not None:
            seen.append(cmd)
        class P:
            returncode = 0
            stdout = json.dumps({"results": results})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)


def _past(jm, days=2):
    return dt.datetime.now(jm.TZ).date() - dt.timedelta(days=days)


def _raw_on(jm, day, sh, sm, eh, em, eid=7, desc="work"):
    st = dt.datetime.combine(day, dt.time(sh, sm), jm.TZ)
    en = dt.datetime.combine(day, dt.time(eh, em), jm.TZ)
    return {"id": eid, "description": desc, "start": st.isoformat(), "stop": en.isoformat(),
            "duration": int((en - st).total_seconds()), "project_id": None, "tags": []}


# ── credits ──────────────────────────────────────────────────────────────
def test_credits_merge_columns_and_curly_0g(jm):
    c = jm._credits({"results": [
        {"name": "gym", "step": "todoist", "0fen": {"col": "W", "points": 12}, "curly_q": 5},
        {"name": "extra", "step": "variable", "0fen": {"col": "W", "points": 3, "bonus": 2}},
        {"name": "build", "step": "build_order", "0fen": {"col": "Z", "points": 4}},
    ]})
    assert c == [{"col": "hcb", "points": 17}, {"col": "0g", "points": 5}, {"col": "Z", "points": 4}]


def test_credits_hcbi_routes_and_bare_0n(jm, monkeypatch):
    monkeypatch.setattr(jm, "_habit_rate_points", lambda name, m: 2 * m if name == "hiit" else None)
    c = jm._credits({"results": [
        {"name": "run", "step": "variable", "hcbi": {"col": "Y", "pts": 30}},
        {"name": "hiit", "step": "0n", "value": 20},
        {"name": "新闻", "step": "0n", "value": 25},
        {"name": "skipme", "step": "skipped"},
    ]})
    assert c == [{"col": "hcb", "points": 30}, {"col": "hiit", "points": 40}, {"col": "新闻", "points": 25}]


def test_credits_empty_on_garbage(jm):
    assert jm._credits(None) == [] and jm._credits({"results": ["x", {}]}) == []


# ── log → toast + logged points ─────────────────────────────────────────
def test_log_returns_credits_and_points_and_timeline_shows_them(jm, monkeypatch):
    _fake_did(jm, monkeypatch, [{"name": "bball", "step": "variable",
                                 "0fen": {"col": "W", "points": 12}, "curly_q": 5}])
    d = jm.app.test_client().post("/api/log", json={"id": "1", "desc": "bball", "minutes": 12,
                                                    "project": "hcb"}).get_json()
    assert d["ok"] and d["credits"] == [{"col": "hcb", "points": 12}, {"col": "0g", "points": 5}]
    assert d["points"] == 17
    e = _entry(jm, 6, 0, 6, 12, desc="bball", code="hcb", eid="1")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    row = next(r for r in jm.build_timeline(lite=True)["rows"] if r["type"] == "entry")
    assert row["logged"] and row["logged_points"] == 17


def test_log_without_credits_falls_back_to_minutes(jm, monkeypatch):
    _fake_did(jm, monkeypatch, [{"name": "x", "step": "variable"}])
    r = jm.log_entry("2", "bball", 33, "")
    assert r["credits"] == [] and r["points"] == 33


def test_logged_row_without_sidecar_uses_would_be_credit(jm, monkeypatch):
    jm._ledger_add(dt.datetime.now(jm.TZ).date(), "1", "old note")
    e = _entry(jm, 6, 0, 6, 20, desc="reading", code="hcmc", eid="1")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    row = next(r for r in jm.build_timeline(lite=True)["rows"] if r["type"] == "entry")
    assert row["logged_points"] == 20 and row["preview_points"] is None


def test_unlogged_row_has_no_logged_points(jm, monkeypatch):
    e = _entry(jm, 6, 0, 6, 20, eid="1")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    row = next(r for r in jm.build_timeline(lite=True)["rows"] if r["type"] == "entry")
    assert "logged_points" not in row


# ── past days ────────────────────────────────────────────────────────────
def test_past_day_log_appends_date_and_past_ok_and_ledgers_that_day(jm, monkeypatch):
    seen = []
    _fake_did(jm, monkeypatch, [{"name": "bball", "step": "variable",
                                 "0fen": {"col": "U", "points": 40}}], seen)
    day = _past(jm)
    d = jm.app.test_client().post("/api/log", json={"id": "9", "desc": "bball", "minutes": 40,
                                                    "project": "hcmc", "date": day.isoformat()}).get_json()
    assert d["ok"]
    assert seen[0][-1] == f"bball 40 @hcmc {day.month}/{day.day}"
    assert "--past-ok" in seen[0][:-1]
    assert "9" in jm._ledger(day) and "9" not in jm._ledger(dt.datetime.now(jm.TZ).date())
    assert jm._logged_points(day)["9"]["points"] == 40


def test_today_date_is_treated_as_today(jm, monkeypatch):
    seen = []
    _fake_did(jm, monkeypatch, [{"name": "x", "step": "variable"}], seen)
    today = dt.datetime.now(jm.TZ).date()
    jm.app.test_client().post("/api/log", json={"id": "3", "desc": "bball", "minutes": 5,
                                                "date": today.isoformat()})
    assert seen[0][-1] == "bball 5" and "--past-ok" not in seen[0]


def test_past_day_delete_split_edit_use_the_viewed_day(jm, monkeypatch):
    day = _past(jm)
    e = _raw_on(jm, day, 9, 0, 9, 40)
    windows = []
    def get_entries(**kw):
        windows.append(kw["start_date"])
        return [e]
    monkeypatch.setattr(jm.toggl_api, "get_entries", get_entries)
    monkeypatch.setattr(jm.toggl_api, "delete_entry", lambda eid: True)
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a, **k: {"id": 8})
    upd = []
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: upd.append(f))
    monkeypatch.setattr(jm.toggl_api, "trim_range", lambda *a, **k: None)
    c = jm.app.test_client()
    # Without the date the entry isn't on today → refused, nothing deleted.
    assert not c.post("/api/delete", json={"id": "7"}).get_json()["ok"]
    assert c.post("/api/split", json={"id": "7", "mode": "top", "date": day.isoformat()}).get_json()["ok"]
    r = c.post("/api/edit", json={"id": "7", "desc": "work", "start": "09:05", "end": "09:40",
                                  "project": "", "date": day.isoformat()}).get_json()
    assert r["ok"]
    assert upd[-1]["start"].startswith(day.isoformat() + "T09:05")
    assert c.post("/api/delete", json={"id": "7", "date": day.isoformat()}).get_json()["ok"]
    assert windows[-1] == (day - dt.timedelta(days=1)).isoformat()


def test_past_day_refuses_logged_entry_delete(jm, monkeypatch):
    day = _past(jm)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [_raw_on(jm, day, 9, 0, 9, 40)])
    jm._ledger_add(day, "7", "credited")
    d = jm.app.test_client().post("/api/delete", json={"id": "7", "date": day.isoformat()}).get_json()
    assert not d["ok"] and "logged" in d["error"]


def test_past_day_fill_creates_entry_on_that_day_and_refuses_ongoing(jm, monkeypatch):
    day = _past(jm)
    seen = {}
    monkeypatch.setattr(jm.toggl_api, "create_entry",
                        lambda desc, st, en, dur, project_id=None, tags=None: seen.update(st=st) or {"id": 1})
    assert jm.fill_gap("x", "10:00", "10:30", day=day)["ok"]
    assert seen["st"].startswith(day.isoformat() + "T10:00")
    assert not jm.fill_gap("x", "10:00", "", day=day)["ok"]


def test_past_day_event_log_carries_date(jm, monkeypatch):
    seen = []
    _fake_did(jm, monkeypatch, [{"name": "Standup", "step": "variable",
                                 "0fen": {"col": "R", "points": 30}}], seen)
    day = _past(jm)
    mk = lambda h, m: dt.datetime.combine(day, dt.time(h, m), jm.TZ).isoformat()
    r = jm.convert_event("Standup", mk(9, 0), mk(9, 30), "i9", True, day=day)
    assert r["ok"] and r["credits"] == [{"col": "i9", "points": 30}]
    assert seen[0][-1].endswith(f" {day.month}/{day.day}") and "--past-ok" in seen[0]


def test_parse_day(jm):
    today = dt.datetime.now(jm.TZ).date()
    assert jm._parse_day(None) is None and jm._parse_day("junk") is None
    assert jm._parse_day(today.isoformat()) is None
    assert jm._parse_day((today - dt.timedelta(days=1)).isoformat()) == today - dt.timedelta(days=1)


def test_task_done_in_dtd_marks_its_timer_entry_logged_with_points(tmp_path, monkeypatch):
    """JM 2026-10-26: set 0g in the timer, mark it done in dtd → janus shows
    the entry as logged with its 分 on the right, not minutes."""
    import datetime as _dt, json
    import mobile as m
    today = _dt.datetime.now(m._tz()).date()
    ct = tmp_path / "completed-today.json"
    ct.write_text(json.dumps({"date": today.isoformat(), "names": ["0g", "write memo"],
                              "points": {"write memo": 30}}))
    monkeypatch.setattr(m, "COMPLETED_TODAY", ct)
    import neon.rates as nr
    monkeypatch.setattr(nr, "zero_n_done_points", lambda h: 17 if h == "0g" else None)
    assert m._dtd_done_points(today) == {"0g": 17, "write memo": 30}
    monkeypatch.setattr(m, "_dtd_done_points", lambda d: {"0g": 17})
    t0 = _dt.datetime.combine(today, _dt.time(0, 5), m._tz())
    def ent(i, mins):
        s = t0 + _dt.timedelta(minutes=i * 20)
        return {"id": i, "desc": "0g", "project": "g245", "color": "#fff", "tags": [],
                "start": s, "end": s + _dt.timedelta(minutes=mins), "running": False}
    monkeypatch.setattr(m, "_fetch_today", lambda *a, **k: [ent(1, 5), ent(2, 4)])
    monkeypatch.setattr(m, "_ledger", lambda d: {})
    monkeypatch.setattr(m, "_logged_points", lambda d: {})
    tl = m.build_timeline(lite=True)
    rows = {r["id"]: r for r in tl["rows"] if r.get("type") == "entry"}
    assert rows[2]["logged"] and rows[2]["logged_points"] == 17 and rows[2]["done_in"] == "dtd"
    assert not rows[1]["logged"]   # only the latest same-name entry is claimed


def test_done_claim_is_the_entry_the_completion_fell_in():
    # 2026-11-05: one completion, one row, same rule on every client.
    import janus_done as jd
    rows = [(1, "1 hcb", 100, 200), (2, "other", 200, 300), (3, "1 hcb", 400, 500)]
    claim = lambda at, logged=(): jd.done_entry_claims(rows, {"1 hcb": at}, set(logged), str.lower)
    assert claim(150) == {"1 hcb": "1"}          # inside the first session
    assert claim(450) == {"1 hcb": "3"}
    assert claim(300) == {"1 hcb": "1"}          # closed after the timer stopped
    assert claim(50) == {"1 hcb": "1"}           # entries typed in after the fact
    assert claim(None) == {"1 hcb": "3"}         # no time recorded: the latest
    assert claim(150, {"3"}) == {}               # already logged by janus



# ── CLI parity (JM 2026-11-07: "the log to work like it does in cli") ────
def _cli_file(jm, day, data):
    (jm.STATE_DIR / f"janus-entry-points-{day.isoformat()}.json").write_text(json.dumps(data))


def test_terminal_janus_record_shows_on_its_row(jm, monkeypatch):
    """A row the terminal logged before lib/entry_points.py existed has its
    分 only in janus-entry-points-<day>.json; the CLI shows it, so must we."""
    day = _past(jm)
    _cli_file(jm, day, {"7": 210})
    monkeypatch.setattr(jm, "_fetch_today", lambda d=None: [
        {**_entry(jm, 8, 0, 9, 0, desc="interview prep", eid="7"),
         "start": dt.datetime.combine(day, dt.time(8, 0), jm.TZ),
         "end": dt.datetime.combine(day, dt.time(9, 0), jm.TZ)}])
    row = next(r for r in jm.build_timeline(lite=True, day=day)["rows"] if r["type"] == "entry")
    assert row["logged"] and row["logged_points"] == 210 and row["preview_points"] is None


def test_shared_ledger_beats_and_tombstones_the_terminal_record(jm, tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRY_POINTS_DIR", str(tmp_path / "shared"))
    day = dt.date(2026, 11, 4)
    _cli_file(jm, day, {"7": 30, "8": 18})
    jm.entry_points.record(day, {"7": 45, "8": None})
    ledger, pts = jm._logged_view(day)
    assert pts["7"]["points"] == 45
    assert "8" not in ledger and "8" not in pts


def test_recorded_zero_on_per_minute_habit_is_priced_from_minutes(jm, monkeypatch):
    """did-fast reports 0 for o314 (the sheet credits it); the CLI shows the
    minutes' worth, not [0] (bug 2026-11-03)."""
    today = dt.datetime.now(jm.TZ).date()
    jm._ledger_add(today, "1", "logged")
    jm._logged_points_add(today, "1", 0, [])
    e = _entry(jm, 6, 0, 7, 9, desc="o314", code="hcm", eid="1")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    row = next(r for r in jm.build_timeline(lite=True)["rows"] if r["type"] == "entry")
    assert row["logged_points"] == 69


def test_recorded_zero_on_flat_task_stays_zero(jm, monkeypatch):
    today = dt.datetime.now(jm.TZ).date()
    jm._ledger_add(today, "1", "logged")
    jm._logged_points_add(today, "1", 0, [])
    e = _entry(jm, 6, 0, 6, 30, desc="call mom", code="家", eid="1")
    monkeypatch.setattr(jm, "_fetch_today", lambda: [e])
    row = next(r for r in jm.build_timeline(lite=True)["rows"] if r["type"] == "entry")
    assert row["logged_points"] == 0


def test_credits_hcbp_xk87_bonus_counts_both_hcb_and_xk87(jm):
    # did-fast 2026-12-06: an @hcbp #xk87 ride reports its own points under
    # "hcbi" and the 1分/min xk87 bonus under "0fen"; the toast shows both.
    c = jm._credits({"results": [
        {"name": "bike ride", "step": "variable", "hcbi": {"col": "Y", "pts": 30},
         "0fen": {"col": "X", "points": 60}},
    ]})
    pts = {x["col"]: x["points"] for x in c}
    assert pts.get("hcb") == 30 and sum(pts.values()) == 90


# ── an entry auto-sleep ended is not a session (2026-12-14) ───────────────
def test_log_entry_refuses_an_entry_auto_sleep_ended(jm, monkeypatch, tmp_path):
    """12/12: a 冥想 timer started on the phone and never stopped was cut at
    22:00 by auto-sleep, then credited as 217 minutes."""
    day = _past(jm)
    raw = _raw_on(jm, day, 18, 22, 22, 0, eid=7, desc="冥想")
    monkeypatch.setenv("STALE_CUTS_DIR", str(tmp_path))
    jm.stale_cuts.record(7, dt.datetime.combine(day, dt.time(22, 0), jm.TZ), "冥想")
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **kw: [raw])
    seen = []
    _fake_did(jm, monkeypatch, [], seen)
    r = jm.log_entry("7", "冥想", 217, "hcm", day=day)
    assert r["ok"] is False and "never stopped" in r["error"]
    assert not seen                                   # did-fast never ran
    # retimed to its real end: no longer refused
    raw["stop"] = dt.datetime.combine(day, dt.time(18, 30), jm.TZ).isoformat()
    assert jm._stale_cut_refusal("7", "冥想", day) == ""


# 2026-12-16: a log that carries the entry's own range names that entry, so
# did-fast rewrites it in place (one Toggl PUT, same id) instead of deleting
# and recreating it. No range (lookup failed, running, overnight): no flag.
def test_log_with_the_entrys_range_names_the_entry_to_replace(jm, monkeypatch):
    seen = []
    _fake_did(jm, monkeypatch, [{"name": "bball", "step": "variable"}], seen)
    monkeypatch.setattr(jm, "_entry_range_and_tags", lambda eid, day: ("0600-0612", []))
    jm.log_entry("41", "bball", 12, "hcb")
    i = seen[0].index("--replace-entry")
    assert seen[0][i + 1] == "41" and "0600-0612" in seen[0][-1]
    monkeypatch.setattr(jm, "_entry_range_and_tags", lambda eid, day: (None, []))
    jm.log_entry("42", "bball", 12, "hcb")
    assert "--replace-entry" not in seen[1]
