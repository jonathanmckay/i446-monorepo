import datetime as dt

import unpointed as u


def _row(i, start, end, **kw):
    r = {"type": "entry", "id": str(i), "desc": f"e{i}", "start": start, "end": end,
         "minutes": 10, "project": "i9", "tags": [], "logged": False, "running": False}
    r.update(kw)
    return r


def test_cutoff_is_the_start_of_the_current_two_hour_block():
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 15, 47), None) == "14:00"
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 14, 0), None) == "14:00"
    assert u.cutoff_for(dt.datetime(2026, 12, 25, 1, 30), None) == "00:00"


def test_a_past_day_is_taken_whole():
    now = dt.datetime(2026, 12, 25, 15, 47)
    assert u.cutoff_for(now, dt.date(2026, 12, 24)) == "24:00"
    assert u.cutoff_for(now, dt.date(2026, 12, 25)) == "14:00"


def test_only_finished_unlogged_entries_before_the_cutoff_are_owed():
    rows = [
        _row(1, "09:30", "10:25"),
        _row(2, "10:25", "10:50", logged=True),          # janus already logged it
        _row(3, "13:14", "13:54"),
        _row(4, "13:54", "14:09"),                       # ends inside the current block
        _row(5, "14:10", "", running=True),
        _row(6, "00:00", "07:40", project="睡觉"),        # /0t owns sleep
        {"type": "gap", "start": "10:50", "end": "11:22"},
        {"type": "meeting", "id": "m1", "start": "09:00", "end": "09:30"},
    ]
    assert [e["id"] for e in u.select(rows, "14:00")] == ["1", "3"]


def test_an_id_on_the_shared_ledger_is_not_owed_even_if_the_server_view_is_stale():
    rows = [_row(1, "09:30", "10:25"), _row(2, "10:25", "10:50")]
    assert [e["id"] for e in u.select(rows, "14:00", logged_ids={"1"})] == ["2"]


def test_a_sweep_fill_is_flagged_so_it_is_asked_about_not_priced():
    rows = [_row(1, "09:30", "09:33", tags=["😈"]), _row(2, "09:33", "10:25", tags=["家"])]
    got = u.select(rows, "14:00")
    assert [(e["id"], e["fill"]) for e in got] == [("1", True), ("2", False)]


def test_a_zero_minute_marker_is_not_owed():
    assert u.select([_row(1, "10:50", "10:50", minutes=0)], "14:00") == []


def test_an_entry_that_ran_past_midnight_is_not_this_days():
    assert u.select([_row(1, "23:40", "00:20")], "24:00") == []


def test_day_is_none_for_today_so_the_server_keeps_crossed_off_detection():
    today = dt.date(2026, 12, 25)
    assert u._day(None, today) is None
    assert u._day("2026-12-25", today) is None
    assert u._day("2026-12-24", today) == dt.date(2026, 12, 24)


# ── sweep: the headless /-1l (2026-12-26) prices what needs no answer ──

def _e(i, **kw):
    e = {"id": str(i), "desc": f"e{i}", "start": "09:00", "end": "09:30", "minutes": 30,
         "project": "i9", "tags": [], "fill": False}
    e.update(kw)
    return e


def test_sweep_prices_what_it_can_and_leaves_the_rest_for_jm():
    replies = {"1": {"ok": True, "points": 30}, "2": {"ok": True, "needs_points": True},
               "3": {"ok": True, "needs_kid": True}, "4": {"ok": True, "already": True},
               "5": {"ok": False, "error": "stale"}}
    asked = []

    def log(e):
        asked.append(e["id"])
        return replies[e["id"]]
    out = u.sweep([_e(1), _e(2), _e(3), _e(4), _e(5), _e(6, fill=True, tags=["😈"])], log)
    assert [p["points"] for p in out["priced"]] == [30]
    assert [(n["id"], n["why"]) for n in out["needs"]] == [("2", "points"), ("3", "kid"), ("6", "fill")]
    assert out["already"] == 1 and [f["id"] for f in out["failed"]] == ["5"]
    assert "6" not in asked                      # a 😈 fill is never priced unasked
    assert out["left"] == 4


def test_sweep_survives_a_log_call_that_raises():
    def log(e):
        raise OSError("connection reset")
    out = u.sweep([_e(1)], log)
    assert out["ok"] and out["failed"][0]["error"] == "connection reset"


def test_card_closes_only_today_in_hours_with_nothing_left():
    noon = dt.datetime(2026, 12, 26, 12, 5)
    assert u.may_close_card(noon, None, 0)
    assert not u.may_close_card(noon, None, 2)                       # something still unpriced
    assert not u.may_close_card(noon, dt.date(2026, 12, 25), 0)      # a past day has no card
    assert not u.may_close_card(dt.datetime(2026, 12, 26, 23, 0), None, 0)


def test_day_argument_takes_the_forms_the_skills_take():
    today = dt.date(2026, 12, 26)
    assert u._day("yesterday", today) == dt.date(2026, 12, 25)
    assert u._day("12/24", today) == dt.date(2026, 12, 24)
    assert u._day("today", today) is None and u._day("2026-12-26", today) is None


# ── 0 for the entry, but its domain tags still pay (2026-12-26) ──

def test_zero_goes_through_the_log_route_when_domain_tags_stack():
    movie = {"project": "hcmc", "tags": ["xk87", "家", "s897", "-1"]}
    assert u.stacking_tags(movie) == ["xk87", "家", "s897"]
    assert u.stacking_tags({"project": "i9", "tags": ["-2", "😈"]}) == []      # plain zero
    assert u.stacking_tags({"project": "s897", "tags": ["s897"]}) == []       # its own domain


def test_did_fast_and_unpointed_agree_on_the_stacking_tags():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "df_stack", Path(u.__file__).resolve().parents[1] / "did" / "did-fast.py")
    df = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["df_stack"] = df              # dataclasses look the module up by name
    spec.loader.exec_module(df)
    assert u.STACKING_TAGS == set(df.DOMAIN_TAG_HABITS) | {df.XK87_TAG}


def test_companions_top_up_runs_for_today_in_progress_or_a_named_past_day():
    # s+hcbp counts logged entries only, so today is allowed (JM 2026-12-29)
    today = u.companions_cmd(None)
    assert today[-3:] == ["--weekly-time", "--companions", "--today"]
    assert today[1].endswith("tools/0t/0t-fast.py")
    assert u.companions_cmd(dt.date(2026, 12, 28))[-3:] == ["--weekly-time", "--companions", "2026-12-28"]


# ── the n156 → 霓虹 rulebook answers what janus would ask (2026-12-31) ──

def _rules(text):
    from neon import entry_rules
    return entry_rules.parse("## n156 → 霓虹 rulebook\n| Entry | Project | 分 |\n|---|---|---|\n" + text)[0]


def _apply(row, reply, rules):
    calls = []
    out = u.apply_rules(row, reply,
                        lambda r, pts: calls.append(("post", r["id"], pts)) or {"ok": True, "points": 84},
                        lambda r: calls.append(("zero", r["id"])) or {"ok": True, "points": 0, "zero": True},
                        rules)
    return out, calls


def test_a_named_entry_is_answered_from_the_rulebook_instead_of_asked():
    rules = _rules("| kids time | xk87 | 1/m |\n| unsure | | 0 |\n")
    ask = {"ok": True, "needs_points": True}
    out, calls = _apply(_e(1, desc="kids time", project="xk87", minutes=84), ask, rules)
    assert calls == [("post", "1", "1/m")] and out["points"] == 84
    assert out["rule"] == "kids time @xk87 = 1/m"
    out, calls = _apply(_e(2, desc="unsure", project="infra", minutes=5), ask, rules)
    assert calls == [("zero", "2")] and out["zero"] and out["rule"] == "unsure = 0"


def test_the_rulebook_never_touches_a_reply_that_is_not_a_plain_ask():
    rules = _rules("| kids time | xk87 | 1/m |\n")
    row = _e(1, desc="kids time", project="xk87", minutes=84)
    for reply in ({"ok": True, "points": 30}, {"ok": True, "already": True},
                  {"ok": True, "needs_kid": True}, {"ok": False, "error": "stale"}):
        out, calls = _apply(row, reply, rules)
        assert out is reply and calls == []


def test_a_fill_a_runaway_timer_and_an_unnamed_entry_are_still_asked():
    rules = _rules("| kids time | xk87 | 1/m |\n")
    ask = {"ok": True, "needs_points": True}
    for row in (_e(1, desc="kids time", project="xk87", minutes=1, tags=["😈"]),
                _e(2, desc="kids time", project="xk87", minutes=480),
                _e(3, desc="park", project="xk87", minutes=40)):
        out, calls = _apply(row, ask, rules)
        assert out is ask and calls == []


def test_sweep_counts_a_rule_priced_entry_as_priced_and_names_the_rule():
    rules = _rules("| kids time | xk87 | 1/m |\n")

    def log(e):
        return u.apply_rules(e, {"ok": True, "needs_points": True},
                             lambda r, pts: {"ok": True, "points": 30},
                             lambda r: {"ok": True, "points": 0, "zero": True}, rules)
    out = u.sweep([_e(1, desc="kids time", project="xk87"), _e(2, desc="park", project="xk87")], log)
    assert out["priced"][0]["rule"] == "kids time @xk87 = 1/m" and out["priced"][0]["points"] == 30
    assert [n["id"] for n in out["needs"]] == ["2"]


def test_log_body_keeps_the_shapes_the_server_was_already_sent():
    row = {"id": 7, "desc": "movie", "minutes": 90, "project": "hcmc", "tags": ["家"]}
    assert u.log_body(row, None) == {"id": "7", "desc": "movie", "minutes": 90, "project": "hcmc",
                                     "tags": ["家"], "kid_ask": True}
    past = u.log_body(row, dt.date(2026, 12, 30), points="0", kid_ask=False)
    assert past["date"] == "2026-12-30" and past["points"] == "0" and "kid_ask" not in past
    assert u.log_body(row, None, kid="20")["kid"] == "20"
