"""lib/goal_history.py: -1g suggestions from JM's own block-goal history
(2026-12-26). Archives are built in tmp dirs; JM_1G_HISTORY_ROOTS keeps the
real vault out (lib/conftest.py)."""
import datetime as dt

import pytest

import goal_history as gh

TODAY = dt.date(2026, 12, 27)


def _day(n):
    return TODAY - dt.timedelta(days=n)


def _bo(blocks: dict) -> str:
    """Build-order text with a ## -1₲ section: {block: [(done, text)]}."""
    out = ["## 0₲", "- [ ] ", "### 以后的目标", "- [ ] old backlog {10}", "", "## -1₲", ""]
    for b, goals in blocks.items():
        out.append(f"- {b} ☀️ 😈")
        for done, t in goals:
            out.append(f"    - [{'x' if done else ' '}] {t}")
        out += ["    **Other Tasks**", "    - push ✓"]
    return "\n".join(out) + "\n"


def test_block_goals_parses_checkboxes_per_block_and_skips_blanks():
    text = _bo({"巳": [(True, "300分 「15」 {10}"), (False, "Call Cody [15] {10}")], "午": []})
    text = text.replace("- 午 ☀️ 😈\n", "- 午 ☀️ 😈\n    - [ ] \n")
    g = gh.block_goals(text)
    assert g["巳"] == [(True, "300分 「15」 {10}"), (False, "Call Cody [15] {10}")]
    assert g.get("午", []) == []
    assert "以后的目标" not in str(g)          # 0₲ backlog is not a block goal


def test_key_and_family_fold_points_marks_and_numbers():
    assert gh.goal_key("300分 「15」 {10}") == gh.goal_key("300分") == "300分"
    assert gh.goal_family(gh.goal_key("200 pts")) == gh.goal_family(gh.goal_key("250 分 {10}"))
    assert gh.display_text("Call Cody [15] {10}") == "Call Cody"
    assert gh.display_text("300分 「15」 {10}") == "300分 「15」"


def test_load_history_reads_each_archive_layout_first_root_wins(tmp_path):
    a, b = tmp_path / "v_logs", tmp_path / "archive"
    a.mkdir()
    (a / f"{_day(1):%Y.%m.%d}-build-order.md").write_text(_bo({"辰": [(True, "from v_logs")]}))
    d = b / str(_day(2).year) / f"{_day(2):%Y.%m.%d}"
    d.mkdir(parents=True)
    (d / "build-order.md").write_text(_bo({"辰": [(False, "from archive")]}))
    d1 = b / str(_day(1).year) / f"{_day(1):%Y.%m.%d}"
    d1.mkdir(parents=True)
    (d1 / "build-order.md").write_text(_bo({"辰": [(True, "shadowed")]}))
    # today's own snapshot (if any) is not history
    (a / f"{TODAY:%Y.%m.%d}-build-order.md").write_text(_bo({"辰": [(True, "today")]}))
    h = gh.load_history(TODAY, roots=[a, b])
    assert sorted(t for _, _, _, t in h) == ["from archive", "from v_logs"]


def test_load_history_honours_env_roots(tmp_path, monkeypatch):
    (tmp_path / f"{_day(3):%Y.%m.%d}-build-order.md").write_text(_bo({"酉": [(True, "hiit")]}))
    monkeypatch.setenv("JM_1G_HISTORY_ROOTS", str(tmp_path))
    assert gh.load_history(TODAY) == [(_day(3), "酉", True, "hiit")]


def test_rank_prefers_same_block_recent_and_completed_one_per_family():
    h = [
        (_day(1), "巳", True, "300分 「15」 {10}"),
        (_day(2), "巳", True, "300分 「15」 {10}"),
        (_day(3), "巳", True, "250 分 {10}"),          # same family as 300分 -> dropped
        (_day(4), "巳", True, "-1n {10}"),
        (_day(1), "巳", False, "write journal {15}"),   # never done -> below -1n
        (_day(1), "亥", True, "wake up 5:30 {15}"),     # 4 blocks away -> never
        (_day(90), "巳", True, "ancient goal {10}"),
    ]
    out = gh.rank_history(h, "巳", TODAY, k=3)
    assert [s["content"] for s in out] == ["300分 「15」", "-1n", "write journal"]
    assert {s["source"] for s in out} == {"hist"}


def test_rank_uses_adjacent_blocks_at_lower_weight_and_respects_exclude():
    h = [(_day(1), "午", True, "teach activities {10}"),
         (_day(1), "巳", True, "Prep Asha {10}"),
         (_day(1), "未", True, "three 🍉 {10}")]
    out = gh.rank_history(h, "午", TODAY, exclude={gh.goal_key("teach activities")})
    assert [s["content"] for s in out] == ["Prep Asha", "three 🍉"]


def test_rank_latest_phrasing_is_displayed():
    h = [(_day(5), "辰", True, "300分 {15}"), (_day(1), "辰", True, "300分 「15」 {10}")]
    assert gh.rank_history(h, "辰", TODAY)[0]["content"] == "300分 「15」"


def test_carry_takes_latest_unchecked_earlier_today_first():
    h = [(_day(1), "酉", False, "Schedule things {10}"),
         (_day(5), "酉", False, "too old {10}")]
    live = _bo({"午": [(False, "1st hci {10}")], "申": [(False, "later block {10}")]})
    assert gh.carry_goal(h, live, "未", TODAY)["content"] == "1st hci"
    assert gh.carry_goal(h, "", "未", TODAY) == {"content": "Schedule things", "source": "carry", "domain": ""}
    assert gh.carry_goal(h, "", "未", TODAY, exclude={gh.goal_key("Schedule things")}) is None


def test_pool_orders_0g_then_hist_then_carry_and_skips_present_goals():
    h = [(_day(1), "申", True, "200分 「10」 {10}"),
         (_day(2), "申", True, "Call Cody {10}"),
         (_day(1), "酉", False, "Schedule things {10}")]
    text = ("## 0₲\n- [ ] Good interviews, then rest {40}\n\n"
            + _bo({"申": [(False, "Call Cody {10}")]}).split("\n", 3)[3])
    pool = gh.block_pool(text, "申", today=TODAY, history=h, skip=set())
    assert [(s["source"], s["content"]) for s in pool] == [
        ("0g", "Good interviews, then rest"),
        ("hist", "200分 「10」"),
        ("carry", "Schedule things"),
    ]
    assert gh.block_prefill(text, "申", today=TODAY, history=h, skip=set()) == "Good interviews, then rest"


def test_pool_without_0g_ghost_is_top_hist_and_caps_at_four():
    h = [(_day(1), "辰", True, f"goal {c} {{10}}") for c in "abcdef"]
    pool = gh.block_pool("", "辰", today=TODAY, history=h, skip=set())
    assert len(pool) == gh.POOL_MAX
    assert pool[0]["source"] == "hist"


def test_pool_drops_twice_rejected_goals_in_reject_store_format():
    """The reject store holds nb._goal_key strings ("200分 「10」"); a
    rejected hist ghost must not come back."""
    import neon_blocks as nb
    h = [(_day(1), "午", True, "200分 「10」 {10}"), (_day(1), "午", True, "-1n {10}")]
    skip = {nb._goal_key("200分 「10」")}
    pool = gh.block_pool("", "午", today=TODAY, history=h, skip=skip)
    assert [s["content"] for s in pool] == ["-1n"]


def test_pool_never_raises(monkeypatch):
    monkeypatch.setattr(gh, "load_history", lambda *a, **k: 1 / 0)
    assert gh.block_pool("", "午", today=TODAY, skip=set()) == []
    assert gh.block_prefill("", "午", today=TODAY, skip=set()) is None


POOL = [{"content": "200分 「10」", "source": "hist"},
        {"content": "-1n", "source": "hist"},
        {"content": "set up everybody for fun, social", "source": "carry"}]


@pytest.mark.parametrize("out,ghost,want", [
    # untouched ghost -> item 1, bulleted
    (["", "", ""], True, (["- 200分 「10」", "", ""], [1], [], None)),
    # a bare digit takes that item on any line; commas survive via the bullet
    (["x", "3", ""], False, (["x", "- set up everybody for fun, social", ""], [3], ["x"], "200分 「10」")),
    # "1" typed over the ghost line is acceptance, not rejection
    (["1", "2", ""], False, (["- 200分 「10」", "- -1n", ""], [1, 2], [], None)),
    # "10" is a goal, and an out-of-range digit is text
    (["10", "7", ""], False, (["10", "7", ""], [], ["10", "7"], "200分 「10」")),
    # typing the item's text counts as its pick and is kept as typed
    (["-1n {10}", "", ""], False, (["-1n {10}", "", ""], [2], [], "200分 「10」")),
    # the same item twice is kept once
    (["", "1", ""], True, (["- 200分 「10」", "", ""], [1], [], None)),
    # dismissed ghost, blank save -> rejection, nothing written
    (["", "", ""], False, (["", "", ""], [], [], "200分 「10」")),
])
def test_resolve_lines(out, ghost, want):
    assert gh.resolve_lines(out, POOL, ghost) == want


def test_resolve_lines_empty_pool_passes_text_through():
    assert gh.resolve_lines(["2", "a", ""], [], True) == (["2", "a", ""], [], ["2", "a"], None)
