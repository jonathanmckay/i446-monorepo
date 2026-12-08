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
