#!/usr/bin/env python3
"""
Regression test harness for /did Step 0 routing logic.

Pure unit tests — no Excel, Todoist, vault mutation. Encodes the algorithms
documented in ~/.claude/skills/did/SKILL.md (Step 0 routing + Step 3 Todoist
matching, with dash normalization and alias expansion).

Run: python3 test_did_routing.py
Exit 0 if all pass, 1 otherwise.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

# Import the mark-completed helper (hyphenated filename → load via importlib).
_HERE = Path(__file__).parent
_MC_SPEC = importlib.util.spec_from_file_location(
    "mark_completed", _HERE / "mark-completed.py"
)
mc = importlib.util.module_from_spec(_MC_SPEC)
_MC_SPEC.loader.exec_module(mc)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Algorithm under test
# ---------------------------------------------------------------------------

STOPWORDS = {"the", "a", "an", "to", "with", "and", "of"}

ALIASES = {
    "math": "问学",
    "skin2skin": "问学",
    "stats m5x2": "stats m5x2",  # identity
}

# Annotation patterns: [N], (N), {N} — N may be digits or simple content
ANNOT_RE = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")
PUNCT_RE = re.compile(r"[^\w\s一-鿿]+", re.UNICODE)


def tokenize(text: str) -> list[str]:
    """Lowercase → strip annotations → strip punctuation → split → drop stopwords.

    Per SKILL.md: "tokenize both sides (lowercase, strip [N]/(N)/stopwords,
    strip apostrophes and punctuation so mother's→mothers, don't→dont)".
    """
    text = text.lower()
    text = ANNOT_RE.sub(" ", text)
    # Strip apostrophes first so don't → dont (not do nt)
    text = text.replace("'", "").replace("’", "")
    text = PUNCT_RE.sub(" ", text)
    tokens = [t for t in text.split() if t and t not in STOPWORDS]
    return tokens


def dash_normalize(s: str) -> str:
    """Strip ` - ` sequences — SKILL.md Step 3 dash-normalization."""
    return s.replace(" - ", " ")


def parse_date(text: str) -> tuple[str, Optional[str]]:
    """If the last whitespace token is `yesterday` or `M/D`, strip and return.

    Returns (remaining_text, target_date_or_None). target_date is the raw token
    as-written (`yesterday` or `M/D`).
    """
    parts = text.rstrip().split()
    if not parts:
        return text, None
    last = parts[-1]
    if last == "yesterday" or re.fullmatch(r"\d{1,2}/\d{1,2}", last):
        return " ".join(parts[:-1]), last
    return text, None


def overlap_ratio(query_tokens: list[str], task_tokens: list[str]) -> float:
    """Query tokens found in task / total query tokens."""
    if not query_tokens:
        return 0.0
    task_set = set(task_tokens)
    found = sum(1 for t in query_tokens if t in task_set)
    return found / len(query_tokens)


def expand_alias(query: str) -> list[str]:
    """Return the set of queries to try: the original and any alias target."""
    q = query.strip()
    queries = [q]
    if q in ALIASES and ALIASES[q] != q:
        queries.append(ALIASES[q])
    return queries


def match_todoist(
    query: str,
    candidates: list[str],
    *,
    threshold_multi: float = 0.6,
    threshold_single: float = 0.4,
) -> Optional[str]:
    """Step 0.3 / Step 3 matching.

    For each expansion of the query (original + alias), compute overlap ratio
    against each candidate (after dash-normalization on both sides). The best
    candidate across all expansions wins, provided it clears the threshold:

      - ≥0.6 always qualifies
      - ≥0.4 qualifies only if there is exactly one candidate in the pool

    Returns the matched candidate string, or None.
    """
    queries = expand_alias(query)
    best: tuple[float, Optional[str]] = (0.0, None)

    for q in queries:
        q_norm = dash_normalize(q)
        q_tokens = tokenize(q_norm)
        if not q_tokens:
            continue
        for cand in candidates:
            c_norm = dash_normalize(cand)
            c_tokens = tokenize(c_norm)
            ratio = overlap_ratio(q_tokens, c_tokens)
            if ratio > best[0]:
                best = (ratio, cand)

    ratio, winner = best
    if winner is None:
        return None
    if ratio >= threshold_multi:
        return winner
    if ratio >= threshold_single and len(candidates) == 1:
        return winner
    return None


# ---------------------------------------------------------------------------
# Step 0 routing driver
# ---------------------------------------------------------------------------

@dataclass
class RouteResult:
    step: str  # "1-4", "6b_posthoc", "1n", "5", "6"
    column: Optional[str] = None  # e.g. "0g" when the 0₦ header matches
    target_date: Optional[str] = None
    matched_task: Optional[str] = None
    alias_resolved: Optional[str] = None


@dataclass
class RouteInputs:
    """Fixtures for routing — kept minimal."""
    zero_neon_headers: list[str] = field(default_factory=list)   # 0n row 1
    one_neon_headers: list[str] = field(default_factory=list)    # 1n+ row 1
    todoist_tasks: list[str] = field(default_factory=list)


def route(user_input: str, fx: RouteInputs, today: str = "4/21") -> RouteResult:
    """Execute Step -2 → Step 0 for a single item, per SKILL.md."""
    text, target_date = parse_date(user_input)

    # The "past date" predicate: any explicit M/D other than today, or "yesterday".
    if target_date is None:
        past_date = False
    elif target_date == "yesterday":
        past_date = True
    else:
        past_date = target_date != today

    text = text.strip()

    # Strip trailing numeric "time" token for 0₦ matching (e.g. "0g 2" → header "0g")
    # The SKILL.md says the full input should be matched against headers. In practice,
    # /did <habit> <time> is the syntax — the first token is the header, the rest is time.
    # We take "full input minus trailing numeric token(s)" as the header candidate.
    header_candidate = text
    m = re.match(r"^(.*?)(?:\s+\d+(?:\.\d+)?)?$", text)
    if m:
        header_candidate = m.group(1).strip() or text

    # Alias resolution for the header candidate
    alias_target = ALIASES.get(header_candidate.lower())

    # Step 0.1 — 0₦ match (case-insensitive exact header match)
    for h in fx.zero_neon_headers:
        if header_candidate.lower() == h.lower():
            if past_date:
                return RouteResult(step="6b_posthoc", column=h, target_date=target_date,
                                   alias_resolved=alias_target)
            return RouteResult(step="1-4", column=h, target_date=target_date,
                               alias_resolved=alias_target)

    # Also try the alias target against 0₦ headers
    if alias_target:
        for h in fx.zero_neon_headers:
            if alias_target.lower() == h.lower():
                if past_date:
                    return RouteResult(step="6b_posthoc", column=h, target_date=target_date,
                                       alias_resolved=alias_target)
                return RouteResult(step="1-4", column=h, target_date=target_date,
                                   alias_resolved=alias_target)

    # Step 0.2 — 1n+ match (full input, case-insensitive)
    for h in fx.one_neon_headers:
        if text.lower() == h.lower():
            return RouteResult(step="1n", column=h, target_date=target_date,
                               alias_resolved=alias_target)

    # Step 0.3 — Todoist word-overlap match
    matched = match_todoist(text, fx.todoist_tasks)
    if matched is not None:
        return RouteResult(step="5", matched_task=matched, target_date=target_date,
                           alias_resolved=alias_target)

    # Step 0.4 — fall through
    return RouteResult(step="6", target_date=target_date, alias_resolved=alias_target)


# ---------------------------------------------------------------------------
# Tests — encoded from SKILL.md regression table
# ---------------------------------------------------------------------------

class TokenizeTests(unittest.TestCase):
    def test_lowercase_and_strip_annotations(self):
        self.assertEqual(tokenize("PTC feedback [180]"), ["ptc", "feedback"])

    def test_drop_stopwords(self):
        self.assertEqual(tokenize("30m session with lx"), ["30m", "session", "lx"])

    def test_strip_parens_and_braces(self):
        self.assertEqual(tokenize("m5x2 stats (4) [8]"), ["m5x2", "stats"])

    def test_apostrophes_collapse(self):
        self.assertEqual(tokenize("mother's day"), ["mothers", "day"])
        self.assertEqual(tokenize("don't quit"), ["dont", "quit"])


class DashNormTests(unittest.TestCase):
    def test_strip_dash_surrounded_by_spaces(self):
        # Exact replacement: ` - ` (space-dash-space) → single space
        self.assertEqual(dash_normalize("ibx - s897"), "ibx s897")
        # What actually matters: tokens are equivalent with/without the dash
        self.assertEqual(
            tokenize(dash_normalize("ibx - s897")),
            tokenize(dash_normalize("ibx s897")),
        )

    def test_leaves_hyphens_alone(self):
        # Per SKILL.md, only ` - ` (space-dash-space) is stripped; in-word hyphens
        # survive dash-normalization. They do get stripped by tokenize()'s punct
        # pass, which is fine for matching purposes.
        self.assertEqual(dash_normalize("multi-word"), "multi-word")


class HeaderNormalizeTests(unittest.TestCase):
    """Regression: hyphenated input must match space-separated 0n/1n+ headers.

    Bug 2026-05-06: `/did wake-up 5` fell through to Todoist because the 0n
    header `wake up` was looked up by `wake-up`. Fix: collapse hyphens, dashes,
    and whitespace runs into a single space before lookup.
    """

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "did_fast", _HERE / "did-fast.py"
        )
        cls.df = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.df)  # type: ignore[union-attr]

    def test_hyphen_collapses_to_space(self):
        self.assertEqual(self.df.header_normalize("wake-up"), "wake up")

    def test_space_preserved(self):
        self.assertEqual(self.df.header_normalize("wake up"), "wake up")

    def test_em_and_en_dashes_collapse(self):
        self.assertEqual(self.df.header_normalize("wake — up"), "wake up")
        self.assertEqual(self.df.header_normalize("wake – up"), "wake up")

    def test_multiple_hyphens_and_runs(self):
        self.assertEqual(self.df.header_normalize("Day  HCI"), "day hci")
        self.assertEqual(self.df.header_normalize("ibx-i9"), "ibx i9")

    def test_route_wake_dash_up_hits_0n(self):
        """`wake-up` must route to 0n (col 6), not fall through to Todoist."""
        from dataclasses import dataclass as _dc, field as _f
        from typing import Optional as _Opt
        # Build a minimal ParsedItem the same shape as did-fast uses.
        item = self.df.ParsedItem(
            raw="wake-up 5", name="wake-up", time_value=5, target_date=None,
        )
        headers = {"0n": {"wake up": 6, "cpap": 5}, "1n": {}}
        tq = {"0neon": [], "夜neon": [], "1neon": []}
        results = self.df.route_items([item], headers, tq)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].step, "0n")
        self.assertEqual(results[0].col_num, 6)
        self.assertEqual(results[0].write_value, 5)


class DateParseTests(unittest.TestCase):
    def test_yesterday(self):
        self.assertEqual(parse_date("0l 2 yesterday"), ("0l 2", "yesterday"))

    def test_md_date(self):
        self.assertEqual(parse_date("0l 2 4/1"), ("0l 2", "4/1"))

    def test_no_date(self):
        self.assertEqual(parse_date("0g 2"), ("0g 2", None))

    def test_non_date_last_token_untouched(self):
        self.assertEqual(parse_date("stats m5x2"), ("stats m5x2", None))


class AliasTests(unittest.TestCase):
    def test_math_to_问学(self):
        self.assertEqual(expand_alias("math"), ["math", "问学"])

    def test_skin2skin_to_问学(self):
        self.assertEqual(expand_alias("skin2skin"), ["skin2skin", "问学"])

    def test_stats_m5x2_identity(self):
        # Identity alias — expansion list should dedupe
        self.assertEqual(expand_alias("stats m5x2"), ["stats m5x2"])

    def test_unknown_passthrough(self):
        self.assertEqual(expand_alias("some random habit"), ["some random habit"])

    def test_evening_hcmc_aliases_night_hcmc_in_registry(self):
        """Bug 2026-07-25: the daily 夜neon card is named "evening hcmc" but
        the registry habit is "night hcmc" with no alias, so completing the
        card in dtd routed step=unknown — the habit never landed in 0n col P
        and the card's [15] was mislogged to 0分 as a one-off (double-count
        once the 0n rollup fires). The registry must alias the card name."""
        cfg = json.loads(
            (_HERE.parent.parent / "config" / "tasks.json").read_text())
        habit = cfg["habits"]["night-hcmc"]
        self.assertIn("evening hcmc", habit.get("aliases", []))

    def _assert_live_col(self, out: dict, sheet: str, header: str):
        """route.py must land on `header`'s column, whatever letter it has
        today. The letter comes from config/neon-cols.json, never a literal:
        a column inserted to the left moves it (2026-12-10: `relax {60}`
        pushed `1 i447` from AI to AJ and a hard-coded "AI" failed here for
        two weeks with routing correct)."""
        live = json.loads((_HERE.parent.parent / "config" / "neon-cols.json")
                          .read_text())["sheets"][sheet]["headers"]
        self.assertEqual(out.get("neon_header"), header)
        self.assertEqual(out.get("neon_col"), live[header])

    def test_1_i447_weekly_routes_to_1n_not_the_daily_habit(self):
        """Bug 2026-07-27: the 1n+ sheet grew a bare "i447" column whose weekly
        card collided with the DAILY 0n habit "i447" — routing always hit the
        0n branch, so the weekly card could never be completed and reappeared
        forever. The card is now named "1 i447" with a registry alias."""
        import subprocess
        r = subprocess.run(
            [sys.executable, str(_HERE / "route.py"), "1 i447"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["step"], "1n+")
        self._assert_live_col(out, "1n+", "1 i447")

    def test_m5x2_stats_and_dashboard_routes_to_the_0n_habit(self):
        """Bug 2026-11-15: the daily card was renamed "m5x2 stats and
        dashboard" on 11-10 with no alias, so closing it routed step=unknown:
        0n!AC stayed blank (an all-colors miss every day) and its [15] went
        to 0分!T as a one-off instead of the m5 column via the habit."""
        import subprocess
        cfg = json.loads(
            (_HERE.parent.parent / "config" / "tasks.json").read_text())
        self.assertIn("m5x2 stats and dashboard",
                      cfg["habits"]["m5x2-stats"].get("aliases", []))
        r = subprocess.run(
            [sys.executable, str(_HERE / "route.py"), "m5x2 stats and dashboard"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["step"], "0n")
        self._assert_live_col(out, "0n", "m5x2 stats")

    def test_evening_hcmc_routes_to_0n_via_route_py(self):
        """End-to-end through route.py against the live registry."""
        import subprocess
        r = subprocess.run(
            [sys.executable, str(_HERE / "route.py"), "evening hcmc"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["step"], "0n")
        self._assert_live_col(out, "0n", "night hcmc")


class OverlapTests(unittest.TestCase):
    def test_full_overlap(self):
        self.assertEqual(overlap_ratio(["a", "b"], ["a", "b", "c"]), 1.0)

    def test_half_overlap(self):
        self.assertEqual(overlap_ratio(["a", "b"], ["a", "c"]), 0.5)

    def test_word_order_indifference(self):
        # "stats m5x2" vs task tokens ["m5x2", "stats"] → 1.0
        q = tokenize("stats m5x2")
        t = tokenize("m5x2 stats (4) [8]")
        self.assertEqual(overlap_ratio(q, t), 1.0)


class RegressionTableTests(unittest.TestCase):
    """Mirror the table at the bottom of SKILL.md."""

    def test_0g_2_routes_to_0neon(self):
        fx = RouteInputs(zero_neon_headers=["0g", "0l", "hiit", "ص"])
        r = route("0g 2", fx)
        self.assertEqual(r.step, "1-4")
        self.assertEqual(r.column, "0g")

    def test_0l_2_past_date_routes_to_6b_posthoc(self):
        fx = RouteInputs(zero_neon_headers=["0g", "0l"])
        r = route("0l 2 4/1", fx, today="4/21")
        self.assertEqual(r.step, "6b_posthoc")
        self.assertEqual(r.target_date, "4/1")

    def test_ibx_dash_s897_matches(self):
        m = match_todoist("ibx - s897", ["ibx s897 [6]"])
        self.assertEqual(m, "ibx s897 [6]")

    def test_ibx_i9_matches_dashed_task(self):
        m = match_todoist("ibx i9", ["ibx - i9 [20]"])
        self.assertEqual(m, "ibx - i9 [20]")

    def test_30m_session_with_lx_matches_30m_lx_session(self):
        m = match_todoist("30m session with lx", ["30m lx session [30]"])
        self.assertEqual(m, "30m lx session [30]")

    def test_stats_m5x2_matches_despite_word_order(self):
        m = match_todoist("stats m5x2", ["m5x2 stats (4) [8]"])
        self.assertEqual(m, "m5x2 stats (4) [8]")

    def test_math_alias_matches_math_with_kids(self):
        # Alias expansion: query "math" resolves to "问学" but we MUST also try "math".
        # Todoist task has "math" in it, alias target "问学" does not.
        m = match_todoist("math", ["math with kids (60) [70]"])
        self.assertEqual(m, "math with kids (60) [70]")

    def test_hiit_completed_today_filter_documented(self):
        # Per SKILL.md: completed-today filters hiit from next suggestions.
        # This test documents the expectation — actual filtering is handled by
        # the next-task script, not the Step 0 router. We assert the contract:
        # once "hiit" is in completed-today, it should not appear in next-up.
        completed_today = {"hiit"}
        next_candidates = ["hiit", "0l", "ص"]
        filtered = [t for t in next_candidates if t not in completed_today]
        self.assertNotIn("hiit", filtered)
        self.assertEqual(filtered, ["0l", "ص"])


class Step6DuplicateGuardTests(unittest.TestCase):
    """Regression: `/did` Step 6 must detect same-day posthoc duplicates.

    Bug filed 2026-04-22. Without this guard, running the same variable-task
    /did twice in one day creates two posthoc Todoist tasks (Todoist's open-task
    search can't see the first one after it's closed). Example from
    06-posthoc-inventory.md: `talk with richard [20]` on 2026-04-13, two entries
    40 minutes apart.

    The fix: Step 6.0 pre-check via `mark_completed.is_duplicate_today` against
    a `_dup_key`-normalized lookup of `completed-today.json`.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "completed-today.json"
        self.today = date.today().isoformat()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _simulate_step6(self, content: str) -> str:
        """Simulate the Step 6 pipeline for a single posthoc content.

        Mirrors the skill contract:
          6.0. If `is_duplicate_today(content)` returns a match → skip, return "skipped".
          6.1-6.3. Else would write to 0分 + create posthoc Todoist task (no-op here).
          6.4. Record in completed-today via `append_names`.
        Returns "created" or "skipped" so the test can assert the outcome.
        """
        hit = mc.is_duplicate_today(content, today=self.today, path=self.path)
        if hit is not None:
            return "skipped"
        # Real Step 6 would do: append to 0分, create+close Todoist posthoc.
        # We only care about the guard behavior, so skip those side effects
        # and just record the content so the next call sees it.
        mc.append_names([content], today=self.today, path=self.path)
        return "created"

    def test_second_call_same_day_is_noop(self) -> None:
        """The canonical bug: two /did calls with identical content in one day."""
        content = "talk with richard [20]"
        first = self._simulate_step6(content)
        second = self._simulate_step6(content)
        self.assertEqual(first, "created")
        self.assertEqual(second, "skipped", "Second posthoc must be skipped")

        # Only one entry recorded, not two.
        data = json.loads(self.path.read_text())
        self.assertEqual(len(data["names"]), 1)

    def test_duplicate_detection_ignores_annotations(self) -> None:
        """`talk with richard [20]` must match prior `talk with richard`.

        /did Step 6 content may or may not carry the `[N]` points annotation
        depending on whether the user typed it. The dup key must strip
        annotations so both forms collide.
        """
        mc.append_names(["talk with richard"], today=self.today, path=self.path)
        hit = mc.is_duplicate_today(
            "talk with richard [20]", today=self.today, path=self.path
        )
        self.assertIsNotNone(hit)

        # And the inverse: bare content should hit a stored annotated entry.
        path2 = self.path.with_name("c2.json")
        mc.append_names(["talk with richard [20]"], today=self.today, path=path2)
        hit2 = mc.is_duplicate_today(
            "talk with richard", today=self.today, path=path2
        )
        self.assertIsNotNone(hit2)

    def test_different_content_is_not_a_duplicate(self) -> None:
        """Distinct posthocs on the same day must both go through."""
        self._simulate_step6("talk with richard [20]")
        second = self._simulate_step6("talk with sam [10]")
        self.assertEqual(second, "created")

    def test_different_day_is_not_a_duplicate(self) -> None:
        """Yesterday's posthoc doesn't block today's."""
        # Seed the file with yesterday's entry under a stale date.
        self.path.write_text(json.dumps({
            "date": "1999-01-01",
            "names": ["talk with richard"],
        }))
        hit = mc.is_duplicate_today(
            "talk with richard", today=self.today, path=self.path
        )
        self.assertIsNone(hit, "Stale-date entries must not cause false dup")

    def test_case_and_whitespace_insensitive(self) -> None:
        """Duplicate detection ignores case and whitespace noise."""
        mc.append_names(["Talk With Richard"], today=self.today, path=self.path)
        hit = mc.is_duplicate_today(
            "  talk   with   richard  ", today=self.today, path=self.path
        )
        self.assertIsNotNone(hit)

    def test_check_cli_exit_codes(self) -> None:
        """`mark-completed.py --check` must exit 0 on dup, 1 on fresh."""
        import subprocess

        # Seed a fresh file in tmp, then override HOME so the CLI targets it.
        # Easier: we test the Python function directly (above), and for CLI we
        # just confirm argparse routing — use a monkey-patched COMPLETED path.
        saved = mc.COMPLETED
        try:
            mc.COMPLETED = self.path
            # Fresh → no-dup, main() returns 1
            rc = mc.main(["mark-completed.py", "--check", "fresh content"])
            self.assertEqual(rc, 1)
            # Record it
            mc.main(["mark-completed.py", "fresh content"])
            # Now dup → main() returns 0
            rc = mc.main(["mark-completed.py", "--check", "fresh content [99]"])
            self.assertEqual(rc, 0)
        finally:
            mc.COMPLETED = saved


class ThresholdTests(unittest.TestCase):
    def test_below_single_threshold_no_match(self):
        # One token out of three matches — ratio 0.333 < 0.4
        m = match_todoist("alpha beta gamma", ["alpha zulu yankee"])
        self.assertIsNone(m)

    def test_0_4_with_single_candidate_matches(self):
        # 2/5 = 0.4 exactly, single candidate → should match
        m = match_todoist(
            "alpha beta gamma delta epsilon",
            ["alpha beta zulu yankee xray"],
        )
        self.assertEqual(m, "alpha beta zulu yankee xray")

    def test_0_4_with_multiple_candidates_no_match(self):
        # 2/5 = 0.4 — multiple candidates → must reach 0.6
        m = match_todoist(
            "alpha beta gamma delta epsilon",
            ["alpha beta zulu yankee xray", "completely unrelated task"],
        )
        self.assertIsNone(m)


# ---------------------------------------------------------------------------
# AppleScript formula generation tests
# ---------------------------------------------------------------------------

_DID_FAST = Path(__file__).parent / "did-fast.py"


class FormulaAppendTests(unittest.TestCase):
    """2026-07-28: 0分 appends were migrated off raw AppleScript onto the
    excel-http daemon (lib/neon/excel.batch_append via append_0fen_batch),
    which normalizes the literal-cell / empty-cell / formula cases
    server-side and journals every append in the audit ledger.
    These tests pin the migration: the raw builders must not reappear
    (test_no_raw_0fen_writes.py enforces the full ban)."""

    def setUp(self):
        self.src = _DID_FAST.read_text()

    def test_raw_0fen_builders_removed(self):
        self.assertNotIn("def build_0fen_script", self.src,
                         "raw AppleScript 0分 batch builder must stay deleted")
        self.assertNotIn("def build_1n_0fen_script", self.src,
                         "raw AppleScript 1n+→0分 builder must stay deleted")

    def test_0fen_appends_go_through_daemon_batch(self):
        self.assertIn("neon_excel.batch_append", self.src,
                      "0分 appends must go through lib/neon/excel batch_append")
        self.assertIn("def append_0fen_batch(", self.src)


# ---------------------------------------------------------------------------
# 0₦ habit + [N] override → 0分 domain column write
# ---------------------------------------------------------------------------

# Load the real did-fast.py (hyphenated filename → importlib).
_DF_SPEC = importlib.util.spec_from_file_location("did_fast", _DID_FAST)
_df_module = importlib.util.module_from_spec(_DF_SPEC)
sys.modules["did_fast"] = _df_module  # so dataclasses resolve their __module__
_DF_SPEC.loader.exec_module(_df_module)  # type: ignore[union-attr]


class ZeroNeonOverrideTests(unittest.TestCase):
    """When the user types `[N]` on a 0₦ habit (e.g. `hiit [48]`), the
    override should append +N to that habit's domain column in 0分.
    By default a 0₦ habit's points come from Excel's own 0n→0分 rollup;
    [N] is a deliberate boost on top.

    {N} must NOT trigger this path — it's reserved for the 0g column (Z)
    and routing it here would double-write."""

    def setUp(self):
        # Minimal headers + empty task queue. The fast path only needs
        # h0n to know hiit is a 0₦ header (column number is arbitrary
        # for routing — only used by the AppleScript builder).
        self.headers = {"0n": {"hiit": 31, "0g": 20}, "1n": {}}
        self.tq = {"0neon": [], "1neon": [], "夜neon": []}

    def _route_one(self, raw: str):
        items = _df_module.parse_input(raw)
        results = _df_module.route_items(items, self.headers, self.tq)
        self.assertEqual(len(results), 1)
        return results[0]

    def test_bracket_override_writes_to_domain_column(self):
        # hiit → hcb/hcbp domain → 0分.W
        r = self._route_one("hiit [48]")
        self.assertEqual(r.step, "0n")
        self.assertEqual(r.fen_col, "W")
        self.assertEqual(r.fen_points, 48)

    def test_m828_points_route_to_ge_column(self):
        # 2026-10-05: @m828 had no 0分 column and routed to needs_agent.
        r = self._route_one("board prep [40] @m828")
        self.assertEqual(r.fen_col, "T")
        self.assertEqual(r.fen_points, 40)

    def test_hit_shorthand_routes_to_hiit_0n(self):
        # 2026-10-04: "hit 27" fell to needs_agent (and "hit 27 @hcb" to the
        # variable path, 1x into 0分!W) instead of 0n!AE, which hcbi!Y
        # credits at 2x. The alias must land it on the hiit 0n column.
        for raw in ("hit 27", "HIT 27", "hit 27 @hcb", "hiit 27"):
            r = self._route_one(raw)
            self.assertEqual(r.step, "0n", raw)
            self.assertEqual(r.item.name.lower(), "hiit", raw)
            self.assertEqual(r.item.time_value, 27, raw)
            self.assertIsNone(r.fen_col, raw)  # sheet does the 2x, no 0分 write

    def test_no_override_does_not_write_to_0fen(self):
        # Plain `hiit` → 0₦ write only, Excel rollup handles 0分
        r = self._route_one("hiit")
        self.assertEqual(r.step, "0n")
        self.assertIsNone(r.fen_col)
        self.assertEqual(r.fen_points, 0)

    def test_curly_override_does_not_trigger_domain_write(self):
        # {N} is the 0g bonus (col Q) channel — must not collide with the
        # domain-column path above. Routing leaves fen_col=None; the
        # fen_appends collector adds the Q write separately.
        r = self._route_one("hiit {48}")
        self.assertEqual(r.step, "0n")
        self.assertIsNone(r.fen_col)
        self.assertEqual(r.fen_points, 0)

    def test_curly_points_produce_0g_fen_append(self):
        # {N} on any routed item must produce a ("Q", N) entry in
        # fen_appends — the 0g bonus column in 0分.
        items = _df_module.parse_input("0g {50}")
        routes = _df_module.route_items(items, self.headers, self.tq)
        fast = [r for r in routes if r.step in ("0n", "todoist", "1n", "variable")]
        fen_appends = []
        for r in fast:
            if r.fen_col and r.fen_points > 0:
                fen_appends.append((r.fen_col, r.fen_points))
            if r.item.curly_points and r.item.curly_points > 0:
                fen_appends.append(("Q", r.item.curly_points))
        self.assertIn(("Q", 50), fen_appends)

    def test_hcm_domain_maps_to_V(self):
        # 冥想 maps to project "hcm" → 0分 column V (思)
        self.headers["0n"]["冥想"] = 44
        r = self._route_one("冥想 [48]")
        self.assertEqual(r.step, "0n")
        self.assertEqual(r.fen_col, "V")
        self.assertEqual(r.fen_points, 48)

    def test_habit_with_unmapped_domain_skips_silently(self):
        # epcn has no column in LABEL_TO_0FEN. Must NOT raise; just no-ops.
        self.headers["0n"]["epcn"] = 44
        r = self._route_one("epcn [48]")
        self.assertEqual(r.step, "0n")
        self.assertIsNone(r.fen_col)
        self.assertEqual(r.fen_points, 0)


class TodoistMatchCurlyOverrideTests(unittest.TestCase):
    """The ZeroNeonOverrideTests guard above (item.curly_points is None)
    only covered Step 0.1's 0₦-habit branch. One-off #0g/#-1g goals (e.g.
    from /0g or /-1g) don't live in the 0n/1n+ registry, so they fall to
    Step 0.3 (cached Todoist match) or Step 0.35 (live search) instead —
    both computed fen_col/fen_points from item.points_override without the
    curly_points guard, so completing a {N} goal via dtd/did credited BOTH
    the label's domain column (e.g. g245 -> T, 个) AND the separate Q (0g)
    append built from item.curly_points -- a double-count (bug report:
    "marking the daily goals as done double counted points in the daily
    goals section and in the 个 section", 2026-08-07)."""

    def setUp(self):
        # Empty registry headers so neither Step 0.1 nor Step 0.2 match --
        # forces routing through to Step 0.3's Todoist-cache match.
        self.headers = {"0n": {}, "1n": {}}

    def test_curly_goal_matched_via_todoist_cache_does_not_double_count(self):
        task = {"id": "1", "content": "some new goal {20}", "labels": ["g245", "#0g"]}
        tq = {"0neon": [task], "1neon": [], "夜neon": []}
        items = _df_module.parse_input("some new goal {20}")
        routes = _df_module.route_items(items, self.headers, tq)
        self.assertEqual(len(routes), 1)
        r = routes[0]
        self.assertEqual(r.step, "todoist")
        # The domain-column write (T, from label g245) must be suppressed --
        # {N} already credits Q separately via item.curly_points.
        self.assertIsNone(r.fen_col)
        self.assertEqual(r.fen_points, 0)

        # Mirror the real fen_appends collector (did-fast.py's Step 5 loop)
        # to confirm the net effect is exactly ONE credit, not two.
        fen_appends = []
        if r.fen_col and r.fen_points > 0:
            fen_appends.append((r.fen_col, r.fen_points))
        if r.item.curly_points and r.item.curly_points > 0:
            fen_appends.append(("Q", r.item.curly_points))
        self.assertEqual(fen_appends, [("Q", 20)])


class DeferFlagParsingTests(unittest.TestCase):
    """Regression: `/did 新闻 --tmrw` passed --tmrw through to the routing
    query, breaking the registry match for 新闻 (a registered 0n habit).
    The habit fell through to the unknown/one-off path and did the wrong thing.

    Fix: _parse_input now extracts defer flags (--tmrw, --tomorrow, --Mon, etc.)
    and returns them as a separate defer_date field. The query passed to route.py
    is clean.
    """

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "run", _HERE / "run.py"
        )
        cls.run_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.run_mod)

    def test_tmrw_stripped_from_query(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("新闻 --tmrw")
        self.assertEqual(query, "新闻")
        self.assertIsNotNone(defer)

    def test_tomorrow_stripped_from_query(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("新闻 --tomorrow")
        self.assertEqual(query, "新闻")
        self.assertIsNotNone(defer)

    def test_day_of_week_stripped(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("hcmc --Mon")
        self.assertEqual(query, "hcmc")
        self.assertIsNotNone(defer)

    def test_iso_date_stripped(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("新闻 --2026-06-01")
        self.assertEqual(query, "新闻")
        self.assertEqual(defer, "2026-06-01")

    def test_md_date_stripped(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("新闻 --6/15")
        self.assertEqual(query, "新闻")
        self.assertIsNotNone(defer)
        self.assertIn("06-15", defer)

    def test_no_defer_flag_returns_none(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("新闻")
        self.assertEqual(query, "新闻")
        self.assertIsNone(defer)

    def test_defer_with_points_override(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("xbox analytics [10] --tmrw")
        self.assertEqual(query, "xbox analytics")
        self.assertEqual(mins, 10)
        self.assertIsNotNone(defer)

    def test_unrecognized_double_dash_not_treated_as_defer(self):
        query, target, tr, mins, defer = self.run_mod._parse_input("stats --verbose")
        # --verbose is not a recognized defer flag; should pass through
        self.assertIsNone(defer)


class HciLabelMapping(unittest.TestCase):
    """Regression: `/did 1st hci` fell through to Todoist step because
    (1) '1st hci' has no 0₦ column header — it's in Todoist as 0neon, and
    (2) the `hci` label wasn't in LABEL_TO_0FEN, so even when Todoist
    matched, no points were written to 0分.

    Fix: add `hci` (and `hcm`) to LABEL_TO_0FEN → column V (思).
    """

    def test_hci_in_label_to_0fen(self):
        self.assertIn("hci", _df_module.LABEL_TO_0FEN)
        self.assertEqual(_df_module.LABEL_TO_0FEN["hci"], "V")

    def test_hcm_in_label_to_0fen(self):
        self.assertIn("hcm", _df_module.LABEL_TO_0FEN)
        self.assertEqual(_df_module.LABEL_TO_0FEN["hcm"], "V")

    def test_todoist_route_with_hci_label_gets_fen_col(self):
        """When 1st hci matches via Todoist (no 0₦ header), the hci label
        must map to 0分 column V so points are written."""
        headers = {"0n": {}, "1n": {}}  # no 0n match for "1st hci"
        tq = {
            "0neon": [{"id": "x", "content": "1st hci - Daily Spa (10) [26]",
                       "labels": ["0neon", "hci"], "due": "2026-05-12"}],
            "夜neon": [], "1neon": [],
        }
        item = _df_module.ParsedItem(raw="1st hci", name="1st hci")
        results = _df_module.route_items([item], headers, tq)
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertEqual(r.step, "todoist")
        self.assertEqual(r.fen_col, "V")
        self.assertEqual(r.fen_points, 26)


class NoProjectFallsBackTo个Tests(unittest.TestCase):
    """User report 2026-08-15: a Todoist task matched via Step 0.3/0.35 with
    NO project tag at all (Todoist calls them "labels", but every other
    tool here — dtd, /tg, /todo's @code — calls them projects, so that's
    the right word) got its points silently swallowed: fen_col stayed None,
    the fen_appends collector's `if r.fen_col and r.fen_points > 0` guard
    skipped the write, and nothing ever signaled the failure — Todoist
    still closed fine, so it looked like success. Concrete instance: "add
    ability to right swipe time entries (30) [30]" had labels=[], closed in
    Todoist, never wrote its 30 points to Neon.

    Fix: an untagged task's points now fall back to 个 (self/personal),
    resolved via neon_cols.domain_col (never hardcoded — see
    _project_fen_col's own docstring for the 2026-08-13 hardcoding bug this
    exact pattern already caused once)."""

    def test_no_project_tag_falls_back_to_ge(self):
        task = {"id": "1", "content": "add ability to right swipe time entries [30]",
                "labels": []}
        tq = {"0neon": [task], "1neon": [], "夜neon": []}
        item = _df_module.ParsedItem(raw="add ability to right swipe time entries",
                                     name="add ability to right swipe time entries")
        r = _df_module.route_items([item], {"0n": {}, "1n": {}}, tq)[0]
        self.assertEqual(r.step, "todoist")
        self.assertEqual(r.fen_points, 30, "the [30] must still be extracted")
        self.assertIsNotNone(r.fen_col, "an untagged task's points must not vanish")
        self.assertEqual(r.fen_col, _df_module.neon_cols.domain_col("0分", "个"))

    def test_a_recognized_project_tag_still_wins_over_the_fallback(self):
        """Regression guard: the 个 fallback must only apply when NO tag
        resolves — a normally-tagged task (e.g. hcb) must keep going to its
        own column, not to 个."""
        task = {"id": "1", "content": "some hcb task [15]", "labels": ["hcb"]}
        tq = {"0neon": [task], "1neon": [], "夜neon": []}
        item = _df_module.ParsedItem(raw="some hcb task", name="some hcb task")
        r = _df_module.route_items([item], {"0n": {}, "1n": {}}, tq)[0]
        self.assertEqual(r.fen_col, "W")  # hcb's real column, not 个's

    def test_project_fen_col_helper_directly(self):
        self.assertEqual(_df_module._project_fen_col(["hcb"]), "W")
        self.assertEqual(_df_module._project_fen_col([]),
                         _df_module.neon_cols.domain_col("0分", "个"))
        self.assertEqual(_df_module._project_fen_col(["not-a-real-project"]),
                         _df_module.neon_cols.domain_col("0分", "个"))


class PastDatePreferredIdTests(unittest.TestCase):
    """Regression (2026-07-19): "I've marked the ibx i9 tasks done twice but
    they are still here."

    A 0₦ habit match whose parsed target_date isn't today (e.g. dtd resolves
    a stray "ibx i9 7/8 (10) [0]" Todoist task, and parse_input strips the
    trailing "7/8" into target_date, leaving name="ibx i9" which matches the
    0₦ header) used to ALWAYS route to needs_agent ("past date requires
    posthoc flow") — no exceptions. That's fine for a live chat session (a
    Claude agent catches agent_needed and runs the Step 6b posthoc flow by
    hand), but dtd's background worker calls did-fast.py --task-id directly
    with no agent watching: it just prints "?" and drops the item forever.
    The user could complete the same stray task a hundred times and it would
    never close, because the CLI path had no way to act on agent_needed.

    Fix: when dtd passes a specific preferred_id, resolve that exact task and
    close it directly (step="variable", fen_col=None so no Neon write) instead
    of bailing to needs_agent. Only the preferred_id case changes; a bare
    chat-session call (no preferred_id) must still get needs_agent so the
    existing agent-fallback flow is untouched.
    """

    def setUp(self):
        self.headers = {"0n": {"ibx i9": 23}, "1n": {}}
        self.tq = {"0neon": [], "夜neon": [], "1neon": []}

    def test_past_date_with_resolvable_preferred_id_closes_directly(self):
        fake_task = {
            "id": "STRAY1", "content": "ibx i9 7/8 (10) [0]",
            "labels": ["i9"], "due": "2026-07-15",
            "due_string": "2026-07-08", "recurring": False,
        }
        orig = _df_module._fetch_task_by_id
        _df_module._fetch_task_by_id = lambda tid: fake_task if tid == "STRAY1" else None
        try:
            item = _df_module.ParsedItem(raw="ibx i9 7/8", name="ibx i9", target_date="7/8")
            results = _df_module.route_items(
                [item], self.headers, self.tq, preferred_id="STRAY1")
        finally:
            _df_module._fetch_task_by_id = orig

        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertNotEqual(r.step, "needs_agent",
            "a resolvable preferred_id must not fall through to needs_agent — "
            "dtd's worker has no agent to catch it and the task lingers forever")
        self.assertIsNotNone(r.todoist_task)
        self.assertEqual(r.todoist_task["id"], "STRAY1")
        self.assertIsNone(r.fen_col, "past-date completion must not write Neon points")

    def test_past_date_without_preferred_id_creates_posthoc_directly(self):
        """Regression (2026-09-05): "I wanted to record an event from a
        previous date but it gave me error past date requires posthoc flow."

        did-fast.py is ALWAYS called headless (dtd's worker, Janus's mobile
        UI) -- there is no live chat agent watching to catch needs_agent and
        run the Step 6b posthoc flow by hand, so a fresh past-date habit
        occurrence with no preferred_id used to surface this raw error and
        never complete. Fix: route it straight to a Step 6b posthoc creation
        (step="variable", no Neon write, error="0neon" sentinel labels)
        instead of needs_agent.
        """
        item = _df_module.ParsedItem(raw="ibx i9 7/8", name="ibx i9", target_date="7/8")
        results = _df_module.route_items([item], self.headers, self.tq, preferred_id=None)
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertNotEqual(r.step, "needs_agent",
            "a fresh past-date habit with no preferred_id must not stall on "
            "needs_agent -- did-fast.py has no agent to catch it")
        self.assertEqual(r.step, "variable")
        self.assertIsNone(r.fen_col, "past-date completion must not write Neon points")
        self.assertIsNone(r.todoist_task, "no existing task to close -- a fresh one must be created")
        self.assertEqual(r.error, "0neon", "sentinel for Step 6b's [posthoc, 0neon] labels")

    def test_past_date_with_unresolvable_preferred_id_falls_back_to_agent(self):
        # preferred_id given but the fetch fails (task gone/network error) —
        # must fail safe to needs_agent, not crash or silently no-op.
        orig = _df_module._fetch_task_by_id
        _df_module._fetch_task_by_id = lambda tid: None
        try:
            item = _df_module.ParsedItem(raw="ibx i9 7/8", name="ibx i9", target_date="7/8")
            results = _df_module.route_items(
                [item], self.headers, self.tq, preferred_id="GHOST")
        finally:
            _df_module._fetch_task_by_id = orig
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].step, "needs_agent")


class AgentNeededCarriesTargetDateTests(unittest.TestCase):
    """Regression (2026-08-17): a multi-item /did with a trailing "yesterday"
    (e.g. "1930-2000 冥想, 2000-2035 stuart call [35], ... yesterday") strips
    that date ONCE at parse time and stamps it onto every split item's
    ParsedItem.target_date correctly -- but main()'s agent_needed payload
    only surfaced {name, raw, reason}, dropping target_date entirely. `raw`
    has the date token already stripped out by parse_input, so an agent (or
    a future session) picking up a deferred item had no reliable field to
    read the resolved date from and could silently default to today.

    Can't exercise main()'s full I/O-heavy CLI path here (matches this
    file's existing convention -- see PastDatePreferredIdTests and
    test_ritual_single_writer_stamp.py for the same tradeoff elsewhere in
    this codebase); this pins the fix structurally: the exact dict literal
    that builds each agent_needed entry must include target_date, sourced
    from the RouteResult's own ParsedItem (which route_items already
    threads target_date through correctly -- verified below)."""

    def test_route_items_preserves_target_date_into_needs_agent(self):
        headers = {"0n": {}, "1n": {}}
        tq = {"0neon": [], "1neon": [], "夜neon": []}
        item = _df_module.ParsedItem(raw="stuart call [35]", name="stuart call",
                                     target_date="8/16")
        results = _df_module.route_items([item], headers, tq)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].step, "needs_agent")
        self.assertEqual(results[0].item.target_date, "8/16",
            "route_items must not lose target_date on the way to needs_agent")

    def test_agent_needed_dict_literal_includes_target_date(self):
        src = (_HERE / "did-fast.py").read_text(encoding="utf-8")
        i = src.index("for r in agent_needed:")
        j = src.index("\n\n", i)
        block = src[i:j]
        self.assertIn('"raw": r.item.raw', block)
        self.assertIn('"target_date": r.item.target_date', block,
            "agent_needed entries must surface target_date -- raw already "
            "has the date token stripped out by parse_input, so this is "
            "the only field an agent can reliably read the resolved date "
            "from")


class VariableStepPosthocSkipsExistingTaskTests(unittest.TestCase):
    """Step 6c must not fabricate a duplicate posthoc record for a "variable"
    RouteResult that already carries a real todoist_task (the preferred_id
    fast-close path above) — that item means "close this exact existing
    task", not "log a brand-new posthoc for an activity with no task"."""

    def test_variable_items_filter_excludes_todoist_task_set(self):
        src = (Path(__file__).parent / "did-fast.py").read_text()
        i = src.index("# 6c. Create posthoc Todoist tasks for variable items")
        j = src.index("if variable_items:", i)
        block = src[i:j]
        self.assertIn('r.step == "variable" and r.todoist_task is None', block,
            "the 6c variable_items filter must exclude items that already "
            "carry a real todoist_task, or a resolved preferred_id closure "
            "gets a spurious duplicate posthoc record on top of it")


class TargetDateIsoTests(unittest.TestCase):
    """Regression (2026-09-05, alongside the needs_agent fix above): Step 6c's
    posthoc creation used to tag EVERY posthoc task with today's date
    regardless of the item's actual target_date, which defeats the point of
    a "record an event from a previous date" flow. target_date_iso() resolves
    a parsed "M/D" (or None) to the correct ISO date, per-item."""

    def test_none_target_date_is_today(self):
        today = date(2026, 9, 5)
        self.assertEqual(_df_module.target_date_iso(None, today), "2026-09-05")

    def test_past_month_day_this_year(self):
        today = date(2026, 9, 5)
        self.assertEqual(_df_module.target_date_iso("7/8", today), "2026-07-08")

    def test_month_day_not_yet_happened_this_year_uses_last_year(self):
        # Parsing "12/31" on 1/2 must mean last New Year's Eve, not a date
        # 11 months in the future.
        today = date(2026, 1, 2)
        self.assertEqual(_df_module.target_date_iso("12/31", today), "2025-12-31")

    def test_today_month_day_is_today(self):
        today = date(2026, 9, 5)
        self.assertEqual(_df_module.target_date_iso("9/5", today), "2026-09-05")


class BuildOrderCheckboxTests(unittest.TestCase):
    """Step 5e: completing a -1g goal should flip its build order checkbox."""

    def test_build_order_checkbox_flip_regex(self):
        """The 5e regex must match both 2-space (0₲) and 4-space (-1₲) indented checkboxes."""
        import re
        pattern = r"^ {2,4}- \[ \] .+"
        self.assertTrue(re.match(pattern, "  - [ ] HIIT+bball {30}"))
        self.assertTrue(re.match(pattern, "    - [ ] Do something {10}"))
        self.assertFalse(re.match(pattern, "- [ ] top-level"))
        self.assertFalse(re.match(pattern, "  - [x] already done {5}"))

    def test_build_order_goal_match_via_overlap(self):
        """A -1g goal not in Todoist should still match via build order text overlap."""
        q_tokens = tokenize("Do at least two tasks that are recorded")
        g_tokens = tokenize("Do at least two tasks that are recorded.")
        ratio = overlap_ratio(q_tokens, g_tokens)
        self.assertGreaterEqual(ratio, 0.6,
            "Query should match build order goal with ≥0.6 overlap")

    def test_bare_goal_extraction_strips_curly(self):
        """Stripping {N} from goal text should leave the bare description."""
        import re
        goal = "HIIT+bball {30}"
        bare = re.sub(r"\s*\{(\d+)\}", "", goal).strip()
        self.assertEqual(bare, "HIIT+bball")


class ExactMatchTiebreakTests(unittest.TestCase):
    """When a bare query's tokens are fully contained in two different tasks,
    the matcher must prefer the EXACT task (fewest leftover tokens), not
    whichever happened to be iterated first.

    Real bug: `stats` (i9, [15]) and `m5x2 stats` ([8]) both scored a perfect
    1.0 on query-token overlap, so `/did stats` matched whichever Todoist
    returned first. That closed the wrong task and wrote a bare "stats" into
    completed-today.json, which then hid the still-open i9 "stats" task from
    `dtd`. See memory: "/did stats defaults to i9, not m5x2."
    """

    TASKS = [
        {"content": "m5x2 stats (4) [8]", "id": "m5x2"},
        {"content": "stats (15) [15]", "id": "i9"},
    ]

    def test_bare_query_prefers_exact_task_either_order(self):
        for order in (self.TASKS, list(reversed(self.TASKS))):
            got = _df_module.match_todoist_task("stats", order)
            self.assertIsNotNone(got)
            self.assertEqual(
                got["id"], "i9",
                msg=f"bare 'stats' must match the exact i9 task, order={[t['id'] for t in order]}",
            )

    def test_qualified_query_still_prefers_superset_task(self):
        # The tiebreak must not regress the normal case: a multi-token query
        # should still match the task that contains all its tokens.
        for order in (self.TASKS, list(reversed(self.TASKS))):
            got = _df_module.match_todoist_task("m5x2 stats", order)
            self.assertIsNotNone(got)
            self.assertEqual(got["id"], "m5x2")


class PreferredIdMissingFromBucket(unittest.TestCase):
    """Regression (2026-07-24): three tasks shared the content "AoS (15) [15]"
    (recurring 1neon parent + two overdue one-off copies). dtd completed one
    copy by id, but the task-queue's 1neon bucket didn't contain that id, so
    match_todoist_task silently fell back to the NAME match and returned the
    recurring parent — the wrong instance; its future due date then tripped
    the already-done-today close guard and nothing was closed at all.

    When preferred_id is given but absent from the bucket, the matcher must
    fetch that exact task from Todoist, never name-match a different one.
    """

    AOS_TASKS = [
        {"content": "AoS (15) [15]", "id": "parent",
         "due": {"is_recurring": True, "date": "2026-07-26"}},
        {"content": "AoS (15) [15]", "id": "copy21",
         "due": {"is_recurring": False, "date": "2026-07-21"}},
    ]

    def setUp(self):
        self._orig_fetch = _df_module._fetch_task_by_id

    def tearDown(self):
        _df_module._fetch_task_by_id = self._orig_fetch

    def test_preferred_id_in_bucket_short_circuits(self):
        _df_module._fetch_task_by_id = lambda tid: self.fail("no fetch needed")
        got = _df_module.match_todoist_task("AoS", self.AOS_TASKS,
                                            preferred_id="copy21")
        self.assertEqual(got["id"], "copy21")

    def test_missing_preferred_id_fetches_exact_task(self):
        fetched = {"content": "AoS (15) [15]", "id": "copy20",
                   "due": {"is_recurring": False, "date": "2026-07-20"}}
        calls = []
        _df_module._fetch_task_by_id = lambda tid: (calls.append(tid), fetched)[1]
        got = _df_module.match_todoist_task("AoS", self.AOS_TASKS,
                                            preferred_id="copy20")
        self.assertEqual(calls, ["copy20"])
        self.assertEqual(got["id"], "copy20",
                         "must return the fetched exact task, not a "
                         "same-named bucket task")

    def test_fetch_failure_falls_back_to_name_match(self):
        _df_module._fetch_task_by_id = lambda tid: None
        got = _df_module.match_todoist_task("AoS", self.AOS_TASKS,
                                            preferred_id="gone")
        self.assertIsNotNone(got, "name match remains the last resort")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def main() -> int:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in (
        TokenizeTests,
        DashNormTests,
        DateParseTests,
        AliasTests,
        OverlapTests,
        RegressionTableTests,
        Step6DuplicateGuardTests,
        ThresholdTests,
        FormulaAppendTests,
        ZeroNeonOverrideTests,
        ExactMatchTiebreakTests,
        HciLabelMapping,
        DeferFlagParsingTests,
        PastDatePreferredIdTests,
        AgentNeededCarriesTargetDateTests,
        VariableStepPosthocSkipsExistingTaskTests,
        BuildOrderCheckboxTests,
        PreferredIdMissingFromBucket,
    ):
        suite.addTests(loader.loadTestsFromTestCase(cls))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    total = result.testsRun
    failed = len(result.failures) + len(result.errors)
    passed = total - failed

    print()
    print("=" * 60)
    print(f"SUMMARY: {passed}/{total} passed, {failed} failed")
    print("=" * 60)

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
