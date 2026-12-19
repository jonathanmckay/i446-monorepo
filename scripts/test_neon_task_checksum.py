#!/usr/bin/env python3
"""Tests for neon-task-checksum.py (pure logic; no Excel/Todoist/ssh).

Feature 2026-07-26: the 1st-hci disappearance showed the only daily-card
checker lived inside the dead -2n loop and nothing checked weeklies at all.
The checksum derives weekly expectations straight from the 1n+ sheet and is
scheduled on Ix via launchd (com.jm.neon-task-checksum).
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, _HERE / fname)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cs():
    return _load("ntc", "neon-task-checksum.py")


# ── norm_name ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("AoS (15) [15]", "aos"),
    ("relax (60)", "relax"),
    ("relax {60}", "relax"),
    ("family (120) [1/m]", "family"),
    ("😈 1st hci (15) [15]", "1st hci"),
    ("1 kids nature (120) [1/m] [30]", "1 kids nature"),
    ("长o314", "长o314"),
])
def test_norm_name(cs, raw, expected):
    assert cs.norm_name(raw) == expected


# ── 1n+ expectation parsing ──────────────────────────────────────────────────

ROW1 = ["1s", "AoS", "长冥想", "一起饭", "∑", ""]
ROW2 = ["20.0", "15.0", "60.0", "90.0", "1027.0", ""]
ROW3 = ["1.0", "7.0", "6.0", "7.0", "", ""]
ROW5 = ["45.0", "15+1/m", ".5/m", "15+1/m", "", ""]


def test_parse_1n_expectations(cs):
    exp = cs.parse_1n_expectations(ROW1, ROW2, ROW3, ROW5)
    assert [e["header"] for e in exp] == ["1s", "AoS", "长冥想", "一起饭"]
    assert exp[0] == {"header": "1s", "time": 20, "day": 1, "pts": 45, "rate": None}
    assert exp[1]["pts"] is None and exp[1]["rate"] == "15+1/m"
    # ∑ (no day) and blank tail dropped


# ── weekly matching ──────────────────────────────────────────────────────────

def _exp(cs):
    return cs.parse_1n_expectations(ROW1, ROW2, ROW3, ROW5)


def test_match_weekly_aliases_and_annotations(cs):
    present, missing = cs.match_weekly(_exp(cs), [
        "1s (20) [45]",
        "AoS (15) [15]",            # case-insensitive vs header "AoS"
        "long o314 (30) [10]",      # alias — irrelevant here, not expected
        "一起饭 (90)",
    ])
    assert [e["header"] for e in missing] == ["长冥想"]
    assert len(present) == 3


def test_match_weekly_relax_alias(cs):
    # Header "relax {60}" ↔ card "relax (60)" via the relax alias
    exp = cs.parse_1n_expectations(["relax {60}"], ["60.0"], ["7.0"], ["1/m"])
    present, missing = cs.match_weekly(exp, ["relax (60)"])
    assert not missing


# ── weekday warnings ─────────────────────────────────────────────────────────

def test_weekday_warning_for_wrong_day(cs):
    exp = cs.parse_1n_expectations(["AoS"], ["15.0"], ["7.0"], ["15.0"])
    warns = cs.weekday_warnings(exp, [{"content": "AoS (15) [15]",
                                       "due_string": "every Sunday"}])
    assert len(warns) == 1 and "saturday" in warns[0]


def test_no_warning_when_day_matches_or_monthly(cs):
    exp = cs.parse_1n_expectations(["AoS", "2 hci"], ["15.0", "15.0"],
                                   ["7.0", "6.0"], ["15.0", "15.0"])
    warns = cs.weekday_warnings(exp, [
        {"content": "AoS (15) [15]", "due_string": "every Saturday"},
        {"content": "2 hci (15) [15]", "due_string": "every month"},
    ])
    assert warns == []


# ── create payloads ──────────────────────────────────────────────────────────

def test_weekly_create_payload_fixed_points(cs):
    e = {"header": "1 s897", "time": 25, "day": 4, "pts": 30, "rate": None}
    body = cs.weekly_create_payload(e)
    assert body["content"] == "1 s897 (25) [30]"
    assert body["due_string"] == "every Wednesday"
    assert body["labels"] == ["1neon", "s897"]
    assert "😈" not in body["content"]


def test_weekly_create_payload_rate_has_no_points(cs):
    e = {"header": "长冥想", "time": 60, "day": 6, "pts": None, "rate": ".5/m"}
    body = cs.weekly_create_payload(e)
    assert body["content"] == "长冥想 (60)"


def test_weekly_create_payload_strips_curly_from_name(cs):
    # {N} in a card name triggers the 0g bonus write on completion
    e = {"header": "relax {60}", "time": 60, "day": 7, "pts": None, "rate": "1/m"}
    assert cs.weekly_create_payload(e)["content"] == "relax (60)"


# ── manifest drift ───────────────────────────────────────────────────────────

def test_manifest_drift(cs):
    manifest = {"habits": {"a": {"match": "1st hci"}, "b": {"match": "gone col"}}}
    assert cs.manifest_drift(manifest, ["1st hci", "2nd hci"]) == ["b"]


# ── sync with did-fast (source of truth for aliases) ─────────────────────────

def test_aliases_match_did_fast(cs):
    df = _load("df_sync", str(Path.home()
               / "i446-monorepo/tools/did/did-fast.py"))
    assert cs.ALIASES == df.ONENEON_ALIASES, (
        "neon-task-checksum's ALIASES copy drifted from did-fast's "
        "ONENEON_ALIASES — sync them")


# ── validator creates clean names (the 😈 mis-route fix) ─────────────────────

def test_validate_daily_habits_creates_clean_names():
    vdh = _load("vdh_sync", "validate-daily-habits.py")
    body = vdh.recreate_payload({"content": "1st hci (15) [15]",
                                 "due_string": "every day",
                                 "labels": ["0neon", "hci"], "priority": 2})
    assert body["content"] == "1st hci (15) [15]"
    assert "😈" not in body["content"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ─── recreate_guard / find_duplicates (2026-07-28) ──────────────────────────
# User report: "dtd does not show things like 1 f694 ... but they are showing
# up on my todoist list." The strays were checksum-recreated cards: a
# rate-limited empty/partial 1neon fetch declared the whole sheet missing and
# --fix recreated it wholesale (2026-07-25 23:38Z: 13 cards in 7 seconds).

def test_recreate_guard_blocks_empty_fetch(cs):
    reason = cs.recreate_guard("weekly", 0, 36, 36)
    assert reason and "0 open tasks" in reason


def test_recreate_guard_blocks_mass_missing(cs):
    reason = cs.recreate_guard("weekly", 22, 36, 14)  # ~40% missing
    assert reason and "API flake" in reason


def test_recreate_guard_allows_the_legitimate_case(cs):
    assert cs.recreate_guard("weekly", 35, 36, 1) is None
    assert cs.recreate_guard("weekly", 34, 36, 2) is None
    assert cs.recreate_guard("daily", 30, 33, 0) is None


def test_recreate_guard_small_sheet_edges(cs):
    # 3 of 5 missing → blocked (>2 and >30%); 2 of 5 → allowed (never block
    # the 1-2 rotted-card case this script exists for).
    assert cs.recreate_guard("weekly", 2, 5, 3) is not None
    assert cs.recreate_guard("weekly", 3, 5, 2) is None


def test_recreate_guard_empty_expectations_never_blocks(cs):
    assert cs.recreate_guard("weekly", 0, 0, 0) is None


def test_find_duplicates_reports_normalized_name_carried_twice(cs):
    contents = ["1 groceries (15) [20]", "1 groceries (15) [20]",
                "1 hpm (60) [60]"]
    # ALIASES maps "1 groceries" → the bare "groceries" header.
    assert cs.find_duplicates(contents) == ["groceries"]


def test_find_duplicates_counts_alias_variants_as_one_name(cs):
    # "一起吃" aliases to "一起饭" — two cards, one habit → duplicate.
    contents = ["一起饭 (90)", "一起吃 (90)"]
    assert cs.find_duplicates(contents) == [cs.norm_name("一起饭")]


# ─── points_mismatches (2026-07-28) ──────────────────────────────────────────
# Regression: "1 xk87" sheet row 5 said [45]; the live card silently drifted
# to [20] and nothing noticed for weeks — match_weekly only checks existence
# (norm_name strips [N]/(N)/{N} entirely before comparing).

def test_points_mismatch_flagged(cs):
    exp = cs.parse_1n_expectations(["1 xk87"], ["20.0"], ["3.0"], ["45.0"])
    warns = cs.points_mismatches(exp, [{"content": "1 xk87 (20) [20]"}])
    assert len(warns) == 1
    assert "[45]" in warns[0] and "[20]" in warns[0] and "1 xk87" in warns[0]


def test_points_match_no_warning(cs):
    exp = cs.parse_1n_expectations(["1 xk87"], ["20.0"], ["3.0"], ["45.0"])
    warns = cs.points_mismatches(exp, [{"content": "1 xk87 (20) [45]"}])
    assert warns == []


def test_points_mismatch_skips_variable_rate_columns(cs):
    # row 5 is a rate formula (pts is None) → nothing to compare against.
    exp = cs.parse_1n_expectations(["长冥想"], ["60.0"], ["6.0"], [".5/m"])
    warns = cs.points_mismatches(exp, [{"content": "长冥想 (60) [15]"}])
    assert warns == []


def test_points_mismatch_uses_aliases(cs):
    # Card carries the alias name ("1 groceries"), header is the bare form.
    exp = cs.parse_1n_expectations(["groceries"], ["30.0"], ["5.0"], ["15.0"])
    warns = cs.points_mismatches(exp, [{"content": "1 groceries (30) [10]"}])
    assert len(warns) == 1 and "groceries" in warns[0]


def test_points_mismatch_wired_into_main(cs):
    """Structural: main() must compute, report, and alert on points_mismatches
    (same treatment as weekday_warnings), not just weekday drift."""
    import inspect
    src = inspect.getsource(cs)
    assert "pts_warnings = points_mismatches(expected, weekly_tasks)" in src
    assert '"points_mismatches": pts_warnings' in src
    assert 'emit_alert("weekly_points_mismatch", w)' in src


# ─── daily_points_mismatches (2026-09-25) ────────────────────────────────────
# Regression: "1st hci" 0n row 2 (⊖分, the credit the sheet pays) said 26 while
# the card and manifest had said [15] since the manifest was seeded 2026-06-14;
# 8 more daily cards were off the same way. Only weekly 1n+ points were ever
# compared against the sheet.

_MANIFEST_2 = {"habits": {
    "1st-hci": {"match": "1st hci", "content": "1st hci (15) [26]"},
    "2nd-hci": {"match": "2nd hci", "content": "2nd hci (15) [15]"},
    "cpap": {"match": "CPAP", "content": "CPAP (15) [20]"},
    "hiit": {"match": "hiit", "content": "hiit (10) [23]"},
    "xk20": {"match": "xk20", "content": "xk20 (30) [35]"},
}}
_PTS_2 = {"1st hci": 26, "2nd hci": 7, "cpap": 20, "hiit": 7, "wake up": 6}


def test_daily_points_card_drift_flagged(cs):
    warns = cs.daily_points_mismatches(
        _PTS_2, _MANIFEST_2, [{"content": "1st hci (15) [15]"}])
    assert len(warns) == 2  # manifest 2nd hci [15]≠7, card 1st hci [15]≠26
    assert any("1st hci" in w and "[26]" in w and "card has [15]" in w for w in warns)
    assert any("2nd hci" in w and "[7]" in w and "manifest has [15]" in w for w in warns)


def test_daily_points_match_no_warning(cs):
    warns = cs.daily_points_mismatches(
        _PTS_2, {"habits": {"cpap": _MANIFEST_2["habits"]["cpap"]}},
        [{"content": "CPAP (15) [20]"}, {"content": "😈 CPAP (15) [20]"}])
    assert warns == []


def test_daily_points_skips_variable_and_blank_columns(cs):
    # hiit is VARIABLE_0N (timer-priced, card [N] nominal); xk20 has no row 2.
    warns = cs.daily_points_mismatches(
        _PTS_2, {"habits": {k: _MANIFEST_2["habits"][k] for k in ("hiit", "xk20")}},
        [{"content": "hiit (10) [23]"}, {"content": "xk20 (30) [35]"}])
    assert warns == []


def test_parse_0n_points_keeps_column_alignment(cs):
    # Blank header cells between habits must not shift row-2 values.
    pts = cs.parse_0n_points("睡觉\t\tcpap\twake up \t1st hci\t",
                             "30\t\t20\t6\t26\t")
    assert pts == {"睡觉": 30, "cpap": 20, "wake up": 6, "1st hci": 26}


def test_variable_0n_matches_did_fast(cs):
    df = _load("df_sync2", str(Path.home() / "i446-monorepo/tools/did/did-fast.py"))
    assert cs.VARIABLE_0N == df.VARIABLE_0N, (
        "neon-task-checksum's VARIABLE_0N copy drifted from did-fast's — sync them")


def test_daily_points_wired_into_main(cs):
    import inspect
    src = inspect.getsource(cs)
    assert "daily_pts_warnings = daily_points_mismatches(pts_0n, manifest, daily_tasks)" in src
    assert '"points_mismatches": daily_pts_warnings' in src
    assert 'emit_alert("daily_points_mismatch", w)' in src


# ─── daily NA-suppression (2026-07-28) ───────────────────────────────────────
# Regression: "cleared out 1st hci from dtd... but I see it here again." This
# script re-implements validate-daily-habits.py's missing/recreate logic (its
# own main() already checks na_today() before recreating) but had skipped the
# na_today() filter entirely, so a habit deleted from dtd today (ctrl-x ->
# explicit 0 + NA marker) got silently resurrected by --fix — including via
# the unattended 04:15 launchd run, with no user action involved at all.

def test_main_filters_na_habits_before_recreating(cs):
    """Structural: na_today() must gate `missing` BEFORE the --fix recreate
    loop runs, not just get computed and ignored."""
    import inspect
    src = inspect.getsource(cs.main)
    i_missing = src.index("missing = vdh.compute_missing(")
    i_na = src.index("na_today()", i_missing)
    i_filter = src.index("missing = [k for k in missing if k not in skipped_na]", i_na)
    i_fix_loop = src.index("if args.fix and not skip_daily:", i_filter)
    assert i_missing < i_na < i_filter < i_fix_loop, (
        "na_today() must filter `missing` before the recreate loop, "
        "same as validate-daily-habits.py's own main()")


def test_main_reports_skipped_na_habits(cs):
    import inspect
    src = inspect.getsource(cs.main)
    assert '"skipped_na": skipped_na' in src


def test_driver_gates_fix_on_guard(cs):
    """Structural: both --fix recreate loops must be gated on the guard, and
    a skip must be alerted — never a silent no-op."""
    import inspect
    src = inspect.getsource(cs)
    assert src.count("recreate_guard(") >= 3  # def + daily + weekly call sites
    assert "args.fix and not skip_daily" in src
    assert "args.fix and not skip_weekly" in src
    assert 'emit_alert("checksum_recreate_skipped"' in src
    assert 'emit_alert("weekly_habit_duplicate"' in src


def test_no_card_habits_are_never_expected_or_recreated(cs):
    """一起饭 lives on the calendar; deleting its card must stick (2026-10-05)."""
    import ast
    assert "一起饭" in cs.NO_CARD
    # the scheduling card "schedule 社+hcbp" is the recurring one (JM 2026-12-19)
    assert "s+hcbp" in cs.NO_CARD
    assert cs.norm_name("s+hcbp ") in {cs.norm_name(h) for h in cs.NO_CARD}  # sheet header has a trailing space
    src = (_HERE / "neon-task-checksum.py").read_text()
    main = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert "NO_CARD" in ast.unparse(main), "main() must drop NO_CARD from weekly expectations"


# --- hcbi Daily Dozen zero-fill (2026-11-03) ---------------------------------
def _row(day_text, vals):
    # B (date), C (weekday), D, then E..R
    return [day_text, "M", "1.0"] + vals


def test_dozen_blanks_past_rows_only(cs):
    from datetime import date
    full = ["1.0"] * 14
    holey = ["", "0.0", "", "1.0", "1.0", "1.0", "1.0", "1.0", "1.0", "1.0", "1.0", "70.0", "", ""]
    rows = [
        _row("Sunday, November 1, 2026 at 12:00:00 AM", full),
        _row("Monday, November 2, 2026 at 12:00:00 AM", holey),
        _row("Tuesday, November 3, 2026 at 12:00:00 AM", [""] * 14),   # today: untouched
        _row("Wednesday, November 4, 2026 at 12:00:00 AM", [""] * 14),  # future
        ["Q1", "", ""] + [""] * 14,                                          # summary row
    ]
    out = cs.dozen_blanks(rows, 300, date(2026, 11, 3))
    # E, G blank; P (protein) and Q (mg cfn) are not food groups; R is.
    assert out == {301: ["E", "G", "R"]}
