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
