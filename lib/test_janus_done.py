"""lib/janus_done.py — the /done points rule shared by desktop janus and
mobile janus (web + iOS). JM 2026-10-28."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import janus_done as jd  # noqa: E402


class DF:
    ALIASES = {"hit": "hiit"}
    VARIABLE_0N = {"hiit", "xk22"}
    VARIABLE_DOMAIN = {"bball": ("hcbp", "W")}


def test_classify_order_task_then_time_then_credited_then_ask():
    assert jd.classify(task_points=30, time_based=True, crossed_off=True) == "task"
    assert jd.classify(task_points=None, time_based=True, crossed_off=True) == "time"
    assert jd.classify(task_points=None, time_based=False, crossed_off=True) == "credited"
    assert jd.classify(task_points=None, time_based=False, crossed_off=False) == "ask"


def test_is_time_based_habits_aliases_and_categories():
    habit = {"冥想"}.__contains__
    assert jd.is_time_based("冥想", is_habit=habit, df=DF)
    assert jd.is_time_based("hit", is_habit=habit, df=DF)
    assert jd.is_time_based("bball", is_habit=habit, df=DF)
    assert not jd.is_time_based("xcore", is_habit=habit, df=DF)
    assert not jd.is_time_based("", is_habit=habit, df=DF)


def test_points_from_answer():
    assert jd.points_from_answer("40", 18) == 40
    assert jd.points_from_answer(".5/m", 18) == 9
    assert jd.points_from_answer("2/min", 18) == 36
    assert jd.points_from_answer("", 18) == 0
    assert jd.points_from_answer(None, 18) == 0
    assert jd.points_from_answer("lots", 18) is None


def test_entry_block_is_the_block_the_entry_ended_in():
    import datetime as dt
    d = dt.date(2026, 11, 1)
    t = lambda h, m: dt.datetime.combine(d, dt.time(h, m))  # noqa: E731
    assert jd.entry_blocks(t(9, 18), t(12, 41)) == ["巳", "午", "未"]
    assert jd.entry_block(t(9, 18), t(12, 41)) == "未"      # ended in 未, not the 午 majority
    assert jd.entry_block(t(9, 30), t(10, 0)) == "巳"        # last minute 09:59
    assert jd.entry_block(t(8, 30), t(8, 30)) == "巳"        # zero-length: start block
    assert jd.SPLIT_MIN_POINTS == 100


def test_is_rate_answer():
    assert jd.is_rate_answer(".5/m") and jd.is_rate_answer("2/min")
    assert not jd.is_rate_answer("40") and not jd.is_rate_answer("") and not jd.is_rate_answer(None)


def test_second_same_name_session_is_not_crossed_off_by_its_own_points_log():
    """JM 2026-11-01: three interview prep entries, only the first earned 分.
    The first /done ("ask" path) records the name with no Todoist id; that
    must not read as "crossed off", or every later session gets "credited"."""
    norm = lambda s: " ".join(s.split()).lower()
    logged = {"names": ["interview prep"], "points": {"interview prep": 406}, "ids": {}}
    assert not jd.crossed_off(logged, "Interview prep", norm)
    dtd = {"names": ["call steve"], "ids": {"call steve": "6abc"}}
    assert jd.crossed_off(dtd, "call steve", norm)
    assert not jd.crossed_off(dtd, "", norm)


def test_did_points_sums_every_credit():
    assert jd.did_points({"0fen": {"points": 30, "bonus": 5, "extra": [{"col": "R", "points": 10}]}}) == 45
    assert jd.did_points({"hcbi": {"col": "Y", "pts": 36}}) == 36
    assert jd.did_points({"variable_1n": True, "variable_value": 12}) == 12
    assert jd.did_points({"step": "0n"}) == 0


def test_entry_points_by_id_follows_recreated_toggl_entries():
    out = {"results": [
        {"0fen": {"points": 60}, "toggl": {"ok": True, "ids": [11]}},
        {"0fen": {"points": 360}, "toggl": {"ok": True, "ids": [12]}},
        {"step": "0n", "hcbi": {"pts": 5}},                  # habit-tag extra
        {"step": "refused", "reason": "too big"},
    ]}
    assert jd.entry_points_by_id(out, [99]) == {"11": 65, "12": 360}
    # nothing recreated: the row's own entry gets the points
    assert jd.entry_points_by_id({"results": [{"0fen": {"points": 420}}]}, [99]) == {"99": 420}
    assert jd.entry_points_by_id({"results": []}, []) == {}


def test_did_points_prices_kid_time_minutes():
    """2026-11-07: "math" 16:30-16:56 #xk20 wrote 26 to 0n!AJ (0分!X via
    0n!AZ, 1分/min), but janus recorded [0]: did_points priced step-0n
    results only through ZERO_N_MULTIPLIERS, which has no xk20/xk22/xk26."""
    for kid in ("xk20", "xk22", "xk26"):
        r = {"name": kid, "step": "0n", "value": 26, "col": 36}
        assert jd.did_points(r) == 26
    # the variable "math" result on the kid route carries no 0fen of its own
    assert jd.did_points({"name": "math", "step": "variable", "value": None}) == 0


def test_untagged_teaching_session_needs_a_kid():
    """JM 2026-11-07: math / english / 中文 route by #xk20/#xk22/#xk26, or
    janus asks which kid."""
    assert jd.needs_kid("math", "xk87", [])
    assert jd.needs_kid("中文 (25)", None, ["-2"])
    assert jd.needs_kid("English", "xk87", None)
    assert not jd.needs_kid("math", "xk87", ["xk20"])
    assert not jd.needs_kid("math", "xk22", [])
    assert not jd.needs_kid("lego", "xk87", [])
    assert not jd.needs_kid("goodnight math & lights out", "xk87", [])


def test_kid_from_answer():
    assert jd.kid_from_answer("20") == "xk20"
    assert jd.kid_from_answer(" Ren ") == "xk22"
    assert jd.kid_from_answer("#xk26") == "xk26"
    assert jd.kid_from_answer("a") == "xk26"
    assert jd.kid_from_answer("40") is None
    assert jd.kid_from_answer("") is None
    assert jd.kid_from_answer(None) is None


def test_kid_nickname_entry_routes_to_that_kid():
    """JM 2026-11-07: an untagged "熙熙" entry is Rori's time (xk26)."""
    assert jd.kid_route("xk87", [], "熙熙") == ("xk26", [])
    assert jd.kid_route(None, ["-2"], "熙熙 (15)") == ("xk26", ["-2"])
    assert jd.kid_route("xk87", ["xk20"], "熙熙") == ("xk20", [])   # explicit tag wins
    assert jd.kid_route("i9", [], "熙熙") == ("i9", [])             # other project: untouched
    assert jd.kid_route("xk87", [], "lego") == ("xk87", [])


def test_did_points_prices_the_nvc_cell():
    """NVC's 0n cell holds 分 (JM 2026-12-03: done = 3, or what he types)."""
    assert jd.did_points({"step": "0n", "name": "NVC", "value": 3}) == 3
    assert jd.did_points({"step": "0n", "name": "nvc", "value": 5}) == 5


def test_did_points_prices_the_ontime_cell():
    """ontime (2026-12-12): the 0n cell holds 分, 20 on time or 15 late."""
    assert jd.did_points({"step": "0n", "name": "ontime", "value": 20}) == 20


def test_zhongwen_needs_theo_or_ren():
    """JM 2026-12-28: "we should make it so that 中文 requires a tag of xk20,
    xk22". Tag or project code, either kid; nothing else satisfies it. Since
    2026-12-29 a miss is a warning and a question, not a refusal."""
    assert jd.zhongwen_kid_from_answer("20") == "xk20" and jd.zhongwen_kid_from_answer("Ren") == "xk22"
    assert jd.zhongwen_kid_from_answer("26") is None and jd.zhongwen_kid_from_answer("lego") is None
    assert jd.ZHONGWEN_MARK_RE.search(f"Started: 中文 [id:5] {jd.ZHONGWEN_MARK} [kid:5]").group(1) == "5"
    assert jd.zhongwen_missing_kid("中文", "xk87", [])
    assert jd.zhongwen_missing_kid("中文", "", None)
    assert jd.zhongwen_missing_kid("中文 (30) [5]", "xk87", ["-1"])
    assert jd.zhongwen_missing_kid("中文", "xk87", ["xk26"])        # Rori is not a 中文 kid
    assert not jd.zhongwen_missing_kid("中文", "xk87", ["xk20"])
    assert not jd.zhongwen_missing_kid("中文", "xk87", ["#XK22", "-1"])
    assert not jd.zhongwen_missing_kid("中文", "xk22", [])           # typed as @xk22
    # Only the entry named exactly 中文.
    assert not jd.zhongwen_missing_kid("中文课 prep", "i9", [])
    assert not jd.zhongwen_missing_kid("math", "xk87", [])
    assert not jd.zhongwen_missing_kid("轩轩中文", "xk87", [])
