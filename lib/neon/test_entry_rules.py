"""lib/neon/entry_rules.py: the n156 → 霓虹 rulebook parsed out of the 分 doc."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from neon import entry_rules as er  # noqa: E402

DOC = """\
# 分
## xk87
| Entry | Project | 分 |
|---|---|---|
| not a rule | xk87 | 9/m |

## n156 → 霓虹 rulebook
Prose above the table is ignored.

| Entry | Project | 分 | Set | Note |
| ----- | ------- | --- | --- | ---- |
| kids time | xk87 | 1/m | 2026-12-31 | |
| Unsure |  | 0 | 2026-12-31 | |
| `lego` | @xk87 | .5/m | | |
| lego |  | 10 | | flat when not with the kids |
| * | xk87 | 1/m | | wildcard |
| epcn | epcn | 15+1/m | | base+rate is not an answer janus takes |
| kids time | xk87 | 2/m | | duplicate |

## s897
| Entry | Project | 分 |
|---|---|---|
| after the section | | 5 |
"""


def test_only_the_rulebook_section_is_read_and_bad_rows_are_warned_about():
    rules, warnings = er.parse(DOC)
    assert [(r.entry, r.project, r.value) for r in rules] == [
        ("kids time", "xk87", "1/m"), ("unsure", "", "0"),
        ("lego", "xk87", ".5/m"), ("lego", "", "10")]
    assert len(warnings) == 3
    assert "wildcard" in warnings[0] and "N/m" in warnings[1] and "duplicate" in warnings[2]


def test_match_is_the_whole_name_ignoring_case_and_annotations():
    rules, _ = er.parse(DOC)
    assert er.match(rules, "Kids  Time (30) [20] #自然", "xk87", 84).value == "1/m"
    assert er.match(rules, "kids time at the park", "xk87", 84) is None
    assert er.match(rules, "kids time", "家", 84) is None


def test_a_row_naming_the_project_beats_the_any_project_row():
    rules, _ = er.parse(DOC)
    assert er.match(rules, "lego", "xk87", 22).value == ".5/m"
    assert er.match(rules, "lego", "", 22).value == "10"
    assert er.match(rules, "unsure", "infra", 5).value == "0"


def test_a_runaway_or_empty_entry_is_asked_not_priced():
    rules, _ = er.parse(DOC)
    assert er.match(rules, "kids time", "xk87", er.MAX_MINUTES) is not None
    assert er.match(rules, "kids time", "xk87", er.MAX_MINUTES + 1) is None
    assert er.match(rules, "kids time", "xk87", 0) is None
    assert er.match(rules, "", "xk87", 10) is None


def test_a_missing_doc_or_section_is_an_empty_rulebook(tmp_path):
    assert er.load(tmp_path / "nope.md") == ([], [])
    p = tmp_path / "fen.md"
    p.write_text("# 分\n## xk87\n| Entry | Project | 分 |\n|---|---|---|\n| x | | 1/m |\n", encoding="utf-8")
    assert er.load(p) == ([], [])


def test_label_reads_like_the_doc_row():
    rules, _ = er.parse(DOC)
    assert rules[0].label == "kids time @xk87 = 1/m"
    assert rules[1].label == "Unsure = 0"
