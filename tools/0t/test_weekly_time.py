"""weekly_time.plan_week: the day-close backstop for per-minute 1n+ week cells
(JM 2026-12-06). Regression for 2026-12-05: a 209m "cais event" on s897 was
closed as a Todoist task (分 paid) but the 1n+ s897 cell for 12.1 stayed at 2."""
import ast
import datetime as dt
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
_SPEC = importlib.util.spec_from_file_location("weekly_time", Path(__file__).parent / "weekly_time.py")
wt = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wt)

CODES = {1: "s897", 2: "家", 3: "xk88"}
H = {h["header"]: h for h in wt.HABITS}
SUN = dt.date(2026, 11, 29)
D = [SUN + dt.timedelta(days=i) for i in range(7)]


def e(i, mins, pid=1, tags=(), start="T10"):
    return {"id": i, "duration": mins * 60, "project_id": pid, "tags": list(tags), "start": start}


def plan(habit, by_day, cell=0, floor=0, logged=None, paid=None):
    logged = {d: set(map(str, ids)) for d, ids in (logged or {}).items()}
    return wt.plan_week(H[habit], by_day, cell, floor, logged, set() if paid is None else paid, CODES.get)


def test_closed_task_fills_the_cell_but_pays_nothing():
    # 12-05: cais event 209m logged (task closed, 分 paid); the cell read 2
    p = plan("s897", {D[6]: [e(1, 209)]}, cell=2, logged={D[6]: [1]})
    assert p["toggl"] == 209 and p["add"] == 207
    assert p["credits"] == {} and p["record"] == {}


def test_fresh_minutes_pay_on_their_own_day_capped_at_the_delta_oldest_first():
    # cell 30 came from a /did with no entry; 3 unlogged entries total 100m
    p = plan("s897", {D[1]: [e(1, 40)], D[3]: [e(2, 35)], D[5]: [e(3, 25)]}, cell=30)
    assert p["add"] == 70
    assert p["credits"] == {D[1]: 40, D[3]: 30}
    assert p["record"] == {D[1]: {"1": 40}, D[3]: {"2": 30}, D[5]: {"3": 0}}


def test_logged_minutes_take_the_cap_before_nothing_else():
    # logged 60 + fresh 20, cell 0: add 80, 分 only for the fresh 20
    p = plan("family", {D[0]: [e(1, 60, pid=2)], D[2]: [e(2, 20, pid=2)]}, logged={D[0]: [1]})
    assert p["add"] == 80 and p["credits"] == {D[2]: 20}


def test_never_lowers_and_rerun_adds_nothing():
    p = plan("s897", {D[0]: [e(1, 50)]}, cell=80)
    assert p["add"] == 0 and p["credits"] == {} and p["record"] == {D[0]: {"1": 0}}
    p = plan("s897", {D[0]: [e(1, 50)]}, cell=50, logged={D[0]: [1]})
    assert p["add"] == 0 and p["record"] == {}


def test_queued_write_floor_blocks_a_second_add_from_a_stale_read():
    p = plan("s897", {D[0]: [e(1, 50)]}, cell=0, floor=50, logged={D[0]: [1]})
    assert p["add"] == 0


def test_relax_by_tag_any_project_including_fangsong():
    p = plan("relax {60}", {D[0]: [e(1, 30, pid=3, tags=["relax"]), e(2, 20, pid=3, tags=["放松"]),
                                   e(3, 45, pid=3)]})
    assert p["toggl"] == 50 and p["credits"] == {D[0]: 50}


def test_yewxie_pays_four_thirds_a_minute_but_the_cell_holds_minutes():
    p = plan("业写", {D[0]: [e(1, 60, pid=3, tags=["业写"])]})
    assert p["add"] == 60 and p["credits"] == {D[0]: 80}


def test_an_entry_pays_once_across_habits():
    paid = set()
    both = {D[0]: [e(1, 30, pid=2, tags=["relax"])]}
    fam = plan("family", both, paid=paid)
    rel = plan("relax {60}", both, paid=paid)
    assert fam["credits"] == {D[0]: 30}
    assert rel["add"] == 30 and rel["credits"] == {}      # cell still gets the minutes


def test_running_timer_and_other_projects_ignored():
    p = plan("s897", {D[0]: [e(1, 20), {"id": 2, "duration": -1, "project_id": 1, "tags": []},
                             e(3, 40, pid=2)]})
    assert p["toggl"] == 20


def test_weeks_for_splits_a_sweep_across_sunday():
    weeks = wt.weeks_for(dt.date(2026, 12, 7), 3)    # Sat 12-05, Sun 12-06, Mon 12-07
    assert [s for s, _ in weeks] == [SUN, dt.date(2026, 12, 6)]
    assert weeks[0][1] == D and weeks[1][1] == [dt.date(2026, 12, 6), dt.date(2026, 12, 7)]


def _did_fast_dict(name):
    tree = ast.parse((ROOT / "tools/did/did-fast.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == name:
            return eval(compile(ast.Expression(node.value), name, "eval"), {"__builtins__": {}})
    raise AssertionError(f"{name} not in did-fast.py")


def test_rates_and_tags_match_did_fast():
    rates = _did_fast_dict("VARIABLE_1N_RATES")
    for h in wt.HABITS:
        assert h.get("rate", 1.0) == rates.get(h["header"], 1.0)
    tag_habits = _did_fast_dict("TAG_1N_HABITS")
    for tag, habit in tag_habits.items():
        header = "relax {60}" if habit == "relax" else habit
        assert tag in H[header]["tags"]


# ── s+hcbp: a companion habit (JM 2026-12-29) ───────────────────────────────
# Two ski days with the kids were logged through the "1 kids nature" card, so
# did-fast's s+hcbp companion never fired: the week had 697 logged minutes of
# exercise with a person tag and the cell read 207.
HC = {1: "s897", 2: "家", 3: "xk88", 4: "hcbp", 5: "xk87"}


def comp(by_day, cell=0, floor=0, logged=None):
    logged = {d: set(map(str, ids)) for d, ids in (logged or {}).items()}
    return wt.plan_companion(H["s+hcbp"], by_day, cell, floor, logged, HC.get)


def test_companion_tops_up_logged_social_exercise_newest_day_first():
    by_day = {D[0]: [e(1, 310, pid=4, tags=("xk20", "自然")), e(2, 27, pid=4, tags=("xk87", "家"))],
              D[1]: [e(3, 60, pid=4, tags=("xk22",)), e(4, 120, pid=4, tags=("xk20",)),
                     e(5, 180, pid=4, tags=("xk20",))]}
    p = comp(by_day, cell=207, logged={D[0]: [1, 2], D[1]: [3, 4, 5]})
    assert p["toggl"] == 697 and p["add"] == 490
    assert p["credits"] == {D[1]: 360, D[0]: 130} and sum(p["credits"].values()) == 490
    assert p["record"] == {}          # the entries' own points are not touched


def test_companion_ignores_unlogged_entries_so_a_later_swipe_cannot_double_pay():
    by_day = {D[0]: [e(1, 60, pid=4, tags=("xk88",))]}
    assert comp(by_day)["add"] == 0
    assert comp(by_day, logged={D[0]: [1]})["add"] == 60


def test_companion_needs_the_project_and_a_person_tag():
    by_day = {D[0]: [e(1, 40, pid=4),                       # hcbp alone
                     e(2, 40, pid=4, tags=("xk87", "自然")),  # xk87 is not a person tag
                     e(3, 40, pid=5, tags=("xk20",)),        # a person tag off hcbp
                     e(4, 40, pid=4, tags=("家",))]}
    p = comp(by_day, logged={D[0]: [1, 2, 3, 4]})
    assert p["toggl"] == 40 and p["credits"] == {D[0]: 40}


def test_companion_never_lowers_and_respects_the_queued_write_floor():
    by_day = {D[0]: [e(1, 50, pid=4, tags=("s897",))]}
    assert comp(by_day, cell=80, logged={D[0]: [1]})["add"] == 0
    assert comp(by_day, cell=0, floor=50, logged={D[0]: [1]})["add"] == 0


def test_project_habits_still_match_on_project_alone():
    assert wt.matches(H["s897"], e(1, 10, pid=1), CODES.get)
    assert wt.matches(H["family"], e(1, 10, pid=2, tags=("xk87",)), CODES.get)
    assert not wt.matches(H["relax {60}"], e(1, 10, pid=2), CODES.get)


def test_companion_project_and_tags_match_did_fast():
    tree = ast.parse((ROOT / "tools/did/did-fast.py").read_text(encoding="utf-8"))
    vals = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", "") in ("SOCIAL_HCBP_PROJECT", "SOCIAL_HCBP_TAGS",
                                                            "SOCIAL_HCBP_HABIT"):
            vals[node.targets[0].id] = ast.literal_eval(node.value)
    h = H[vals["SOCIAL_HCBP_HABIT"]]
    assert h["companion"] and h["project"] == vals["SOCIAL_HCBP_PROJECT"]
    assert set(h["tags"]) == vals["SOCIAL_HCBP_TAGS"]
