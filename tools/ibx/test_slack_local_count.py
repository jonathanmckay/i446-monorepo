"""slack_local_count: Dock-badge parsing for Outlook / Teams (2026-12-08)."""
import slack_local_count as slc


def test_parse_status_label():
    assert slc.parse_status_label('"StatusLabel"={ "label"="12" }') == "12"
    assert slc.parse_status_label('"StatusLabel"={ "label"="•" }') == "•"
    assert slc.parse_status_label('"StatusLabel"=[ NULL ]') == ""
    assert slc.parse_status_label("") == ""


def test_dock_record():
    assert slc.dock_record(None) is None                      # app not running
    assert slc.dock_record("") == {"count": 0, "ok": True}    # running, no badge
    assert slc.dock_record("7") == {"count": 7, "ok": True}
    assert slc.dock_record("99+") == {"count": 99, "ok": True}
    r = slc.dock_record("•")
    assert r["count"] == 1 and r["badge_count"] == 0 and r["dot"]


def test_teams_dock_badge_is_not_a_pending_count():
    # 2026-12-08: Teams' Dock read 11 (Activity feed) with zero unread chats.
    assert "teams" in slc.DOCK_PRESENCE_ONLY and "ibx i9" not in slc.DOCK_PRESENCE_ONLY
    r = slc.dock_record("11", counted=False)
    assert r["badge_count"] == 0 and r["badge_ok"] and r["dot"]
    assert slc.dock_record("", counted=False) == {"count": 0, "ok": True}
    assert slc.dock_record(None, counted=False) is None
    import inbox_counts
    assert inbox_counts.badge_text({"count": r["badge_count"], "ok": True, "dot": True}) == "✉0•"
