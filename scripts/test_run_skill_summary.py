import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from run_skill_summary import summarize  # noqa: E402

REPORT = ("| Time | Entry | Project | From |\n|---|---|---|---|\n"
          "| 06:23-06:24 | watch | i447 | absorbed |\n\nLeft empty: none.\n")


def _j(**kw):
    return json.dumps({"is_error": False, "total_cost_usd": 0.4, **kw})


def test_ok_counts_rows_and_card():
    st, msg = summarize("/-1l", _j(result=REPORT + "Unpointed: none.\n😈 -1l closed."), 0)
    assert (st, msg) == ("ok", "✓ /-1l · 1 entry logged · card closed · $0.40")


def test_card_left_open_is_not_a_failure_word():
    st, msg = summarize("/-1l", _j(result=REPORT + "Card left open: cannot close, 7m hole."), 0)
    assert st == "ok" and "card still open" in msg and "cannot" not in msg


def test_permission_denial_is_a_failure():
    st, msg = summarize("/-1l", _j(result=REPORT, permission_denials=[{"tool_name": "Bash"}]), 0)
    assert st == "fail" and "Bash" in msg


def test_nonzero_exit_and_bad_json_fail():
    assert summarize("/-1l", _j(result="boom", is_error=True), 1)[0] == "fail"
    assert summarize("/-1l", "not json", 1)[0] == "fail"


def test_en_dash_ranges_count():
    st, msg = summarize("/-1l dry", _j(result="| 06:23–06:24 | watch | i447 | absorbed |"), 0)
    assert "1 entry proposed" in msg


def test_past_day_run_has_no_card_part():
    st, msg = summarize("/-1l 2026-12-08", _j(result=REPORT + "Past day: no card."), 0)
    assert (st, msg) == ("ok", "✓ /-1l 2026-12-08 · 1 entry logged · $0.40")
