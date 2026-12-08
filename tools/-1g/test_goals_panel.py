"""Active-goals panel on the -1g / 0g forms (2026-12-01)."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("form", Path(__file__).with_name("-1g-form.py"))
form = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(form)

BO = """## -1₲
- 巳
    - [ ] x {10}
## 0₲
  - [x] done one {40} @i9
  - [ ] open one {20}
- [ ] flush open {15}

### 以后的目标
- [ ] later {15}
"""


def test_open_zerog_goals_reads_indented_and_stops_at_subsection():
    assert form.open_zerog_goals(BO) == ["open one {20}", "flush open {15}"]


def test_clean_1g_keeps_bonus_drops_minutes_and_value():
    c = "😈 1g: Buyout elected by Tue 12-04 with signed offer in hand (15) {200} [30]"
    assert form._clean_1g(c) == "Buyout elected by Tue 12-04 with signed offer in hand {200}"


def test_panel_minus1g_shows_both_daily_shows_only_1g():
    m1 = form.goals_panel_lines(False, ["a {20}"], ["b {60}"])
    assert m1 == [" 0₲", "   · a {20}", " 1₲", "   · b {60}"]
    d = form.goals_panel_lines(True, ["a {20}"], ["b {60}"])
    assert d == [" 1₲", "   · b {60}"]
    assert form.goals_panel_lines(True, [], None) == [" 1₲", "   …"]


def test_goal_colors_by_code_label_and_prefix_never_keywords():
    pal = {"i9": "#2979ff", "m5x2": "#d50032", "xk87": "#fd6c1d"}
    assert form.goal_domain("ship it @i9 {10}", (), pal) == "i9"
    assert form.goal_domain("turns vs budget", ["m5x2"], pal) == "m5x2"
    assert form.goal_domain("Theo math @xk20", (), pal) == "xk87"
    assert form.goal_domain("current rent review", (), pal) is None


def test_panel_fragments_color_goals_and_dark_colors_are_lifted():
    pal = {"m5x2": "#d50032"}
    fr = form.goals_panel_fragments(False, ["a @m5x2 {20}"], [["b {60}", "m5x2"], ["c", None]], pal)
    assert ("fg:#d50032", "   · a @m5x2 {20}\n") in fr
    assert ("fg:#d50032", "   · b {60}\n") in fr
    assert fr[-1] == ("", "   · c")
    assert form._lift("#0d3b66") != "#0d3b66"
    assert form._lift("#00e676") == "#00e676"
    assert form._palette().get("i9")


def test_panel_word_wraps_with_hanging_indent_and_skips_blank_placeholders():
    fr = form.goals_panel_fragments(True, [], [["alpha beta gamma delta epsilon", None]], {}, width=22)
    assert fr[-1][1] == "   · alpha beta gamma\n     delta epsilon"
    assert form.open_zerog_goals("## 0₲\n- [ ] \n- [ ] real {15}\n") == ["real {15}"]
