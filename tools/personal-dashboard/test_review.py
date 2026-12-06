"""/review, the facts table and the slice click-through (2026-12-06, JM: "I
want to use [the dashboard] mainly for retrospectives"). Offline: plain
inputs for review.py, a tmp neon.db for facts.py, monkeypatched loaders for
the Flask routes."""
import importlib.util
import json
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import facts  # noqa: E402
import review  # noqa: E402


@pytest.fixture(scope="module")
def d():
    spec = importlib.util.spec_from_file_location("dashboard_review", HERE / "dashboard.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dashboard_review"] = mod
    spec.loader.exec_module(mod)
    return mod


# ── windows ──────────────────────────────────────────────────────────────────

def test_week_is_sunday_start_and_offset_pages_back():
    sat = date(2026, 12, 5)
    w = review.window("week", 0, date(2026, 12, 6))      # a Sunday
    assert (w["start"], w["end"], w["in_progress"]) == ("2026-12-06", "2026-12-12", True)
    w = review.window("week", 1, date(2026, 12, 6))
    assert (w["start"], w["end"], w["last"]) == ("2026-11-29", sat.isoformat(), "2026-12-05")
    assert (w["prev_start"], w["prev_end"]) == ("2026-11-22", "2026-11-28")


def test_in_progress_period_compares_the_same_elapsed_span():
    w = review.window("month", 0, date(2026, 12, 6))
    assert (w["start"], w["end"], w["last"]) == ("2026-12-01", "2026-12-31", "2026-12-06")
    assert (w["prev_start"], w["prev_end"]) == ("2026-11-01", "2026-11-06")


def test_quarter_day_and_explicit_span():
    w = review.window("quarter", 1, date(2026, 12, 6))
    assert (w["start"], w["end"], w["label"]) == ("2026-07-01", "2026-09-30", "2026 Q3")
    w = review.window("day", 2, date(2026, 12, 6))
    assert w["start"] == w["end"] == "2026-12-04" and w["prev_start"] == "2026-12-03"
    w = review.window("month", 0, date(2026, 12, 6), date(2026, 11, 1), date(2026, 11, 28))
    assert (w["start"], w["end"], w["prev_start"], w["prev_end"]) == \
        ("2026-11-01", "2026-11-28", "2026-10-04", "2026-10-31")


# ── goals ────────────────────────────────────────────────────────────────────

DOC = """## 2026-11 (November)

### Weekly arc

- **Nov 29 – Dec 5** — busy week
	- i9
		- 2500分
			- 🟡 2,303分 of 2,500分 (92%) <!--1g-->
		- Award + CVP ask put to Asha in writing {120}
			- ❌ not sent <!--1g-->
	- m5c7
		- Lease shortfall diagnosed with Ian {60}
- **Dec 6 – Dec 12** — next
	- i9
		- something else
"""


def test_parse_week_attaches_verdicts_and_canonical_domains():
    g = review.parse_week(DOC.splitlines(), date(2026, 11, 29))
    assert [(x["domain"], x["text"], x["verdict"]) for x in g] == [
        ("i9", "2500分", "🟡 2,303分 of 2,500分 (92%)"),
        ("i9", "Award + CVP ask put to Asha in writing {120}", "❌ not sent"),
        ("m5x2", "Lease shortfall diagnosed with Ian {60}", None),
    ]
    assert review.parse_week(DOC.splitlines(), date(2026, 11, 22)) == []


def test_goals_for_reads_the_doc_of_each_sundays_month(tmp_path):
    seen = []

    def read(p):
        seen.append(p.name)
        return DOC.splitlines() if p.name.startswith("2026-11") else []
    g = review.goals_for("2026-11-30", "2026-12-07", read_doc=read)
    assert seen == ["2026-11-2g-1g-narrative.md", "2026-12-2g-1g-narrative.md"]
    assert len(g) == 3


# ── accomplished ─────────────────────────────────────────────────────────────

def _goals():
    return review.parse_week(DOC.splitlines(), date(2026, 11, 29))


def test_accomplished_groups_by_goal_and_takes_fen_from_points_facts_only():
    comps = [
        {"task_id": "A", "content": "Draft asha counter bullets (40) [40] @i9", "project": "Inbox", "day": "2026-12-01"},
        {"task_id": "B", "content": "R&E for Ben (90) [40] @i9", "project": "Inbox", "day": "2026-12-02"},
        {"task_id": "C", "content": "lease shortfall call with Ian (30) [60]", "project": "m5x2", "day": "2026-12-02"},
        {"task_id": "D", "content": "buy milk [5]", "project": "Inbox", "day": "2026-12-02"},
        {"task_id": "H", "content": "😈 -1g @-1neon", "project": "Inbox", "day": "2026-12-02"},
        {"task_id": "X", "content": "deferred: thing → 2026-12-09", "project": "Inbox", "day": "2026-12-02"},
    ]
    fs = [{"kind": "points", "task": "A", "fen": 50.0, "day": "2026-12-01"},
          {"kind": "points", "task": "A", "fen": 10.0, "day": "2026-12-01"},
          {"kind": "time", "task": "A", "minutes": 35.0, "day": "2026-12-01"},
          {"kind": "points", "task": "H", "fen": 7.0, "day": "2026-12-02"},
          {"kind": "completion", "task": "A", "fen": None, "day": "2026-12-01"}]
    a = review.accomplished(comps, fs, _goals())
    assert a["count"] == 4 and a["habits"] == {"count": 1, "fen": 7}
    by = {g["goal"]: g for g in a["groups"]}
    asha = by["Award + CVP ask put to Asha in writing {120}"]["tasks"][0]
    assert (asha["name"], asha["fen"], asha["minutes"], asha["fen_source"]) == \
        ("Draft asha counter bullets", 60, 35, "ledger")
    assert by["2500分"]["tasks"][0]["name"] == "R&E for Ben"          # domain's 分 goal
    assert by["2500分"]["tasks"][0]["fen"] == 40                       # [N], no ledger write
    assert by["Lease shortfall diagnosed with Ian {60}"]["tasks"][0]["task"] == "C"
    assert [t["task"] for t in by["other"]["tasks"]] == ["D"]
    assert a["groups"][-1]["goal"] == "other"
    assert a["fen"] == 60 + 40 + 60 + 5


def test_goal_status_counts_matched_tasks():
    goals = _goals()
    comps = [{"task_id": "A", "content": "Draft asha counter bullets [40] @i9", "project": "", "day": "x"}]
    st = review.goal_status(goals, review.accomplished(comps, [], goals))
    assert [g["tasks"] for g in st] == [0, 1, 0]


# ── time, return, balances ───────────────────────────────────────────────────

def test_time_delta_and_return_use_their_own_windows():
    w = {"start": "2026-12-01", "end": "2026-12-07", "prev_start": "2026-11-24", "prev_end": "2026-11-30"}
    cur = [{"kind": "time", "project": "i9", "minutes": 120.0, "day": "2026-12-01"},
           {"kind": "points", "project": "i9", "fen": 300.0, "day": "2026-12-01"},
           {"kind": "points", "project": "0₲", "fen": 50.0, "day": "2026-12-02"}]
    prev = [{"kind": "time", "project": "i9", "minutes": 60.0, "day": "2026-11-25"},
            {"kind": "time", "project": "i9", "minutes": 999.0, "day": "2026-12-01"},  # out of prev span
            {"kind": "points", "project": "i9", "fen": 60.0, "day": "2026-11-25"}]
    assert review.time_delta(cur, prev, w) == [{"project": "i9", "minutes": 120, "prev": 60, "delta": 60}]
    r = {x["label"]: x for x in review.returns(cur, prev, w)}
    assert (r["i9"]["rate"], r["i9"]["prev_rate"], r["i9"]["hours"]) == (150, 60, 2.0)
    assert r["0₲"]["rate"] is None


def test_balance_delta_matches_the_0n_year_formulas():
    vals = {"2026-12-01": 20, "2026-12-02": None, "2026-12-03": 40, "2026-12-04": None}
    card = {"target": 15, "since": "2026-01-01"}
    # 12-01..12-03 all past (charged), 12-04 is today and blank (not charged)
    assert review.balance_delta(vals, card, "2026-12-01", "2026-12-07", "2026-12-04") == 60 - 45
    sal = {"target": 50, "scale": 0.5, "logged_only": True, "since": "2026-01-01"}
    assert review.balance_delta(vals, sal, "2026-12-01", "2026-12-04", "2026-12-05") == (60 - 100) / 2
    kids = {"target": 10}   # no `since`: charged from the first logged day
    early = {"2026-11-30": None, "2026-12-01": None, "2026-12-02": 25}
    assert review.balance_delta(early, kids, "2026-11-30", "2026-12-02", "2026-12-05") == 15
    assert review.balance_delta({}, card, "2026-12-01", "2026-12-02", "2026-12-05") is None


# ── slipped, words ───────────────────────────────────────────────────────────

def test_repeat_deferrals_counts_moves_in_window_minus_undos():
    a = [{"id": "T1", "day": "2026-12-01", "content": "do reachouts (110) [210]", "target": "2026-12-02"},
         {"id": "T1", "day": "2026-12-02", "content": "do reachouts (110) [210]", "target": "2026-12-03"},
         {"id": "T2", "day": "2026-12-01", "content": "x", "target": "2026-12-02"},
         {"id": "T2", "day": "2026-12-02", "content": "x", "target": "2026-12-03"},
         {"id": "T2", "undo": True},
         {"id": "T3", "day": "2026-11-01", "content": "old", "target": "2026-11-02"}]
    b = [{"id": "T1", "day": "2026-12-03", "content": "do reachouts (110) [210]", "target": "2026-12-06"},
         {"id": "T3", "day": "2026-12-03", "content": "old", "target": "2026-12-04"}]
    out = review.repeat_deferrals([a, b], "2026-11-29", "2026-12-05")
    assert out == [{"task": "T1", "name": "do reachouts", "n": 3, "target": "2026-12-06"}]


def test_missed_habits_skip_dormant_columns_and_future_days():
    rows = {"2026-11-10": {"D": 500, "E": 0}, "2026-12-01": {"D": 500, "E": 0},
            "2026-12-02": {"D": None, "E": 0}, "2026-12-03": {"D": None, "E": None}}
    out = review.missed_habits(rows, {"D": "睡觉", "E": "cpap"}, {"D": 30, "E": 20},
                               ["2026-12-01", "2026-12-02", "2026-12-03"], "2026-12-03")
    assert out == [{"habit": "睡觉", "missed": 1, "of": 2, "fen": 30}]


def _md(p, fm, body=""):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\n" + "\n".join(f"{k}: {v}" for k, v in fm.items()) + "\n---\n" + body)


def test_words_find_journal_meetings_and_reviews(tmp_path):
    _md(tmp_path / "o314/2026/a.md", {"title": "In window", "date": "2026-12-02"})
    _md(tmp_path / "o314/2026/b.md", {"title": "Before", "date": "2026-11-02"})
    _md(tmp_path / "o314/2026/2026.md", {"title": "Year", "date": "2026-12-02"})
    _md(tmp_path / "d357/12.1/2026.12.03-r203-weekly.md", {"title": "r203 weekly"})
    (tmp_path / "d357/12.1/2026.11.03-old.md").write_text("x")
    _md(tmp_path / "rv/2026-12.1-1s.md", {"title": "Week 12.1", "week": "2026-11-29 – 2026-12-05"})
    _md(tmp_path / "rv/2026-11-2s.md", {"title": "Nov", "month": "2026-11-01 – 2026-11-28 (4 weeks)"})
    _md(tmp_path / "rv/2026-11-2n.md", {"title": "Nov 2n", "date": "2026-11-30"})
    j = review.journal_entries("2026-11-29", "2026-12-05", tmp_path / "o314")
    assert [x["title"] for x in j] == ["In window"]
    m = review.meetings("2026-11-29", "2026-12-05", (tmp_path / "d357", tmp_path / "d358"))
    assert [(x["day"], x["title"]) for x in m] == [("2026-12-03", "r203 weekly")]
    r = review.review_docs("2026-11-29", "2026-12-05", tmp_path / "rv")
    assert sorted(x["name"] for x in r) == ["2026-11-2n", "2026-12.1-1s"]
    assert review.zero_s({"2026-12-02": {"E": "Title", "H": None, "G": "", "I": "learned"}}) == \
        [{"day": "2026-12-02", "title": "Title", "gratitude": "", "win": "", "learning": "learned"}]


# ── detail (click-through) ───────────────────────────────────────────────────

def test_detail_matches_the_charts_bucket_and_group_rules():
    import events
    fs = [{"kind": "points", "day": "2026-12-05", "ts": "2026-12-05T08:30:00", "project": "i9",
           "surface": "CLI (Ix)", "via": "did-fast", "fen": 5},
          {"kind": "points", "day": "2026-12-05", "ts": None, "project": "i9",
           "surface": "auto", "via": "unattributed", "fen": 3},      # no time of day: not in a block
          {"kind": "points", "day": "2026-12-05", "ts": "2026-12-05T08:40:00", "project": "m5",
           "surface": "CLI (Ix)", "via": None, "fen": 2},
          {"kind": "time", "day": "2026-12-05", "ts": "2026-12-05T08:30:00-08:00", "project": "i9",
           "surface": "CLI (Ix)", "via": None, "minutes": 30}]
    blk = review.detail(fs, "points", "block", "2026-12-05 巳", "project", "i9", {}, events.bucket_of)
    assert [f["fen"] for f in blk] == [5]
    day = review.detail(fs, "points", "day", "2026-12-05", "project", "i9", {}, events.bucket_of)
    assert sorted(f["fen"] for f in day) == [3, 5]
    tool = review.detail(fs, "points", "day", "2026-12-05", "tool", "?", {}, events.bucket_of)
    assert [f["project"] for f in tool] == ["m5"]
    flt = review.detail(fs, "points", "day", "2026-12-05", "source", "CLI (Ix)",
                        {"project": ["m5"]}, events.bucket_of)
    assert [f["fen"] for f in flt] == [2]


# ── facts table ──────────────────────────────────────────────────────────────

def _fact(day, kind="points", **kw):
    return {"day": day, "kind": kind, "ts": None, "task": kw.get("task"), "name": None,
            "project": "i9", "surface": "CLI (Ix)", "via": None, "minutes": None,
            "fen": kw.get("fen", 1.0), "ref": None, "cause": None, "count": 1}


def test_facts_cache_rebuilds_only_stale_days(tmp_path):
    db = tmp_path / "neon.db"
    calls = []

    def loader(lo, hi):
        calls.append((lo, hi))
        return [_fact(dd, fen=10.0) for dd in review.days_between(lo, hi)]
    rows, info = facts.ensure("2026-11-01", "2026-11-03", loader, today="2026-12-06", path=db)
    assert calls == [("2026-11-01", "2026-11-03")] and len(rows) == 3 and info["rebuilt"] == 3
    assert rows[0]["source"] == "CLI (Ix)"           # events.py's name for surface
    rows, info = facts.ensure("2026-11-01", "2026-11-04", loader, today="2026-12-06", path=db)
    assert calls[-1] == ("2026-11-04", "2026-11-04") and len(rows) == 4
    rows, info = facts.ensure("2026-11-01", "2026-11-04", loader, today="2026-12-06", path=db)
    assert len(calls) == 2 and info["rebuilt"] == 0
    # future days are never built
    rows, _ = facts.ensure("2026-12-05", "2026-12-10", loader, today="2026-12-06", path=db)
    assert calls[-1] == ("2026-12-05", "2026-12-06")
    # only its own tables
    names = {r[0] for r in sqlite3.connect(db).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert names == {"facts", "facts_days"}


def test_facts_recent_days_expire_and_a_locked_db_serves_the_loaded_rows(tmp_path, monkeypatch):
    db = tmp_path / "neon.db"
    n = {"v": 1.0}

    def loader(lo, hi):
        return [_fact(dd, fen=n["v"]) for dd in review.days_between(lo, hi)]
    facts.ensure("2026-12-05", "2026-12-06", loader, today="2026-12-06", path=db)
    n["v"] = 2.0
    monkeypatch.setattr(facts, "RECENT_TTL", -1.0)
    rows, _ = facts.ensure("2026-12-05", "2026-12-06", loader, today="2026-12-06", path=db)
    assert [r["fen"] for r in rows] == [2.0, 2.0]

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(facts, "write", locked)
    n["v"] = 3.0
    rows, info = facts.ensure("2026-12-05", "2026-12-06", loader, today="2026-12-06", path=db)
    assert [r["fen"] for r in rows] == [3.0, 3.0] and info["cached"] is False


# ── routes ───────────────────────────────────────────────────────────────────

def _fake_facts():
    return [
        {"day": "2026-12-01", "kind": "completion", "ts": "2026-12-01T09:00:00-08:00", "task": "A",
         "name": "Draft asha counter bullets [40] @i9", "project": "Inbox", "surface": None, "via": None,
         "minutes": None, "fen": None, "ref": "c1", "cause": None, "count": 1, "source": None},
        {"day": "2026-12-01", "kind": "points", "ts": "2026-12-01T09:00:01", "task": "A",
         "name": "Draft asha counter bullets", "project": "i9", "surface": "CLI (Ix)", "via": "did-fast",
         "minutes": None, "fen": 40.0, "ref": None, "cause": None, "count": 1, "source": "CLI (Ix)"},
        {"day": "2026-12-01", "kind": "time", "ts": "2026-12-01T08:00:00-08:00", "task": "A",
         "name": "asha bullets", "project": "i9", "surface": "CLI (Ix)", "via": "mcp-toggl",
         "minutes": 50.0, "fen": None, "ref": "999", "cause": None, "count": 1, "source": "CLI (Ix)"},
    ]


def test_api_review_assembles_every_section(d, monkeypatch):
    monkeypatch.setattr(d, "load_facts", lambda s, e, kinds=None: [
        f for f in _fake_facts() if s <= f["day"] <= e and (not kinds or f["kind"] in kinds)])
    monkeypatch.setattr(d.review, "goals_for", lambda s, e: _goals())
    monkeypatch.setattr(d, "_review_balances", lambda w: ([{"label": "o314", "delta": 12.0, "color": None}],
                                                           ["hcb:io skipped"]))
    monkeypatch.setattr(d, "_review_slipped", lambda w, g: {"deferred": [], "habits": [], "idle_goals": []})
    monkeypatch.setattr(d, "_review_words", lambda w: {"zero_s": [], "journal": [], "meetings": [], "reviews": []})
    monkeypatch.setattr(d, "date", type("D", (date,), {"today": classmethod(lambda c: date(2026, 12, 6))}))
    d._REVIEW_CACHE.clear()
    with d.app.test_client() as c:
        j = c.get("/api/review?period=week&offset=1").get_json()
        assert c.get("/api/review?period=year").status_code == 400
    assert j["window"]["start"] == "2026-11-29"
    g = {x["goal"]: x for x in j["accomplished"]["groups"]}
    t = g["Award + CVP ask put to Asha in writing {120}"]["tasks"][0]
    assert (t["fen"], t["minutes"]) == (40, 50)
    assert j["fen"] == 40 and j["minutes"] == 50
    assert j["time"][0]["project"] == "i9" and j["balances"][0]["delta"] == 12.0
    assert "hcb:io skipped" in j["notes"]


def test_api_slice_detail_lists_the_events_behind_a_segment(d, monkeypatch):
    monkeypatch.setattr(d, "load_facts", lambda s, e, kinds=None: [
        f for f in _fake_facts() if s <= f["day"] <= e])
    with d.app.test_client() as c:
        j = c.get("/api/slice/detail?metric=points&grain=week&bucket=2026-11-29&group_by=project&key=i9").get_json()
        assert (j["n"], j["total"], j["unit"], j["start"], j["end"]) == (1, 40.0, "分", "2026-11-29", "2026-12-05")
        assert j["rows"][0]["name"] == "Draft asha counter bullets" and j["rows"][0]["via"] == "did-fast"
        j = c.get("/api/slice/detail?metric=points&task=A&start=2026-12-01&end=2026-12-01").get_json()
        assert sorted(r["kind"] for r in j["rows"]) == ["completion", "points", "time"] and j["total"] == 40.0
        assert c.get("/api/slice/detail?metric=points&grain=day").status_code == 400
        assert c.get("/api/slice/detail?metric=bogus&bucket=2026-12-01").status_code == 400


def test_review_page_and_main_page_wiring(d):
    with d.app.test_client() as c:
        html = c.get("/review").get_data(as_text=True)
        main = c.get("/").get_data(as_text=True)
        sl = c.get("/slice?embed=1").get_data(as_text=True)
    head, body = html.split("</head>", 1)
    assert "function cachedJSON" in head and "|review)" in head
    assert not re.search(r"""fetch\(['"`]/api""", body)
    assert "cachedJSON('/api/review?'" in body and "/api/slice/detail?" in body
    for sec in ("Accomplished", "Goals", "Time", "Balances", "Slipped", "Words", "Return"):
        assert sec in body, sec
    assert '<a class="nav-link" href="/review">REVIEW</a>' in main
    i = main.index("System health")
    assert i < main.index('id="tasksChart"') and i < main.index('id="neonEditsChart"') \
        and i < main.index('id="emailChart"') < main.index('id="coverageSummary"')
    assert main.index('id="timeChart"') < i
    edits = main[main.rindex('<div class="card"', 0, main.index('id="neonEditsLabel"')):main.index('id="neonEditsLabel"')]
    assert "display:none" not in edits
    assert "showDetail(" in sl and "cachedJSON('/api/slice/detail?'" in sl


def test_api_coverage_is_computed_in_the_background(d, monkeypatch):
    import types
    fake = types.ModuleType("task_coverage")
    fake.measure = lambda: {"points": {"surface known": 0.99}, "minutes": {}, "start": "a", "end": "b",
                            "points_total": 1, "minutes_total": 1, "short": []}
    monkeypatch.setitem(sys.modules, "task_coverage", fake)
    d._COVERAGE.update(ts=0.0, payload=None, running=False)
    with d.app.test_client() as c:
        first = c.get("/api/coverage").get_json()
        for t in list(__import__("threading").enumerate()):
            if t.name == "coverage":
                t.join(5)
        second = c.get("/api/coverage").get_json()
    assert first == {"pending": True} or "points" in first
    assert second["points"]["surface known"] == 0.99


def test_jmmonth_is_the_4_4_5_label_month():
    from datetime import date
    import review
    w = review.window("jmmonth", 1, date(2026, 12, 6))
    assert (w["start"], w["end"]) == ("2026-11-01", "2026-11-28")   # what /2s reviews
    w0 = review.window("jmmonth", 0, date(2026, 12, 6))
    assert (w0["start"], w0["end"]) == ("2026-11-29", "2027-01-02")  # December: 5 weeks
