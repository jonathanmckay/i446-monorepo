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
    st, msg = summarize("/-1t", _j(result=REPORT + "Unpointed: none.\n😈 -1t closed."), 0)
    assert (st, msg) == ("ok", "✓ /-1t · 1 entry logged · card closed · $0.40")


def test_card_left_open_is_not_a_failure_word():
    st, msg = summarize("/-1t", _j(result=REPORT + "Card left open: cannot close, 7m hole."), 0)
    assert st == "ok" and "card still open" in msg and "cannot" not in msg


def test_permission_denial_is_a_failure():
    st, msg = summarize("/-1t", _j(result=REPORT, permission_denials=[{"tool_name": "Bash"}]), 0)
    assert st == "fail" and "Bash" in msg


def test_nonzero_exit_and_bad_json_fail():
    assert summarize("/-1t", _j(result="boom", is_error=True), 1)[0] == "fail"
    assert summarize("/-1t", "not json", 1)[0] == "fail"


def test_en_dash_ranges_count():
    st, msg = summarize("/-1t dry", _j(result="| 06:23–06:24 | watch | i447 | absorbed |"), 0)
    assert "1 entry proposed" in msg


def test_past_day_run_has_no_card_part():
    st, msg = summarize("/-1t 2026-12-08", _j(result=REPORT + "Past day: no card."), 0)
    assert (st, msg) == ("ok", "✓ /-1t 2026-12-08 · 1 entry logged · $0.40")


# ── headless /-1l (2026-12-26): time sweep, then deterministic pricing ──

def test_neg1l_flash_counts_priced_and_names_the_rest_by_time():
    from run_skill_summary import neg1l
    sweep = json.dumps({"ok": True, "priced": [{"points": 44}, {"points": 9.4}], "already": 1,
                        "needs": [{"start": "09:46", "desc": "cannot sleep", "why": "points"}],
                        "failed": [], "left": 1, "closed": False})
    st, msg = neg1l("/-1l", "✓ /-1t · 2 entries logged · card closed · $0.40", sweep)
    assert (st, msg) == ("ok", "✓ /-1l · time: 2 entries logged · 2 priced (+53分) · 1 need 分 (09:46)")
    assert "cannot" not in msg            # an entry name must not style the flash as a failure


def test_neg1l_all_priced_closes_the_card():
    from run_skill_summary import neg1l
    sweep = json.dumps({"ok": True, "priced": [{"points": 30}], "needs": [], "failed": [],
                        "left": 0, "closed": True})
    assert neg1l("/-1l", "✓ /-1t · no holes · card closed", sweep) == (
        "ok", "✓ /-1l · time: no holes · 1 priced (+30分) · all priced · ✅ closed")


def test_neg1l_pricing_that_could_not_run_is_a_failure():
    from run_skill_summary import neg1l
    st, msg = neg1l("/-1l", "✓ /-1t · no holes", json.dumps({"ok": False, "error": "janus-mobile down"}))
    assert st == "fail" and "分 not assigned" in msg


def test_neg1l_flash_names_a_companion_top_up():
    # JM 2026-12-29: logged exercise with the kids whose s+hcbp minutes were missing
    from run_skill_summary import neg1l
    raw = json.dumps({"ok": True, "priced": [], "needs": [], "companions": {"s+hcbp": 490}})
    status, msg = neg1l("/-1l", "✓ /-1t · no holes", raw)
    assert status == "ok" and "s+hcbp +490" in msg
    raw = json.dumps({"ok": True, "priced": [], "needs": [], "companions": {"error": "x"}})
    assert "error" not in neg1l("/-1l", "✓ /-1t · no holes", raw)[1]
