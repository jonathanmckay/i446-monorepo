"""The poll must see a countersign email JM already opened (2026-11-30: tc68 - B37
was read within a minute of arriving and the unread-only query never saw it)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import lease_signerd as d


def test_query_reaches_recent_read_mail_from_autosign_senders():
    q = d.inbox_query()
    assert "in:inbox" in q
    assert f"is:unread OR newer_than:{d.READ_WINDOW_DAYS}d" in q
    for s in d.AUTOSIGN_SENDERS:
        assert f"from:{s}" in q


def test_query_skips_mail_already_flagged_for_review():
    assert "-label:lease-signer-needs-review" in d.inbox_query()
