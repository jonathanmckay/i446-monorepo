"""inbox_counts: per-habit pending counts + success flags (2026-11-12).

JM: show `ibx i9 (4) [20] ✉3` in dtd and close the card only when every
source behind it was pinged successfully and came back empty. The old
first-inbox-zero-of-the-day path closed all six habits even when a source
had failed or was unreachable on the host.
"""
import json
import time
from pathlib import Path

import inbox_counts as ic


def _email(acct):
    return {"type": "email", "_data": {"email": {"_account": acct, "id": "x"}}}


def _slack(ws):
    return {"type": "slack", "_data": {"workspace": ws, "thread": {}}}


def test_channel_of_maps_every_queue_type():
    assert ic.channel_of(_email("m5c7")) == "gmail:m5c7"
    assert ic.channel_of(_email("gmail")) == "gmail:gmail"
    assert ic.channel_of({"type": "imsg", "_data": {}}) == "imsg"
    assert ic.channel_of(_slack("XBOX")) == "slack:XBOX"
    assert ic.channel_of({"type": "outlook", "_data": {}}) == "outlook"
    assert ic.channel_of({"type": "teams", "_data": {}}) == "teams"
    assert ic.channel_of({"type": "weird"}) is None


def test_every_channel_in_the_map_is_reachable_from_channel_of():
    # a typo in HABIT_CHANNELS would silently make a habit uncountable
    seen = {ic.channel_of(_email("m5c7")), ic.channel_of(_email("gmail")),
            "imsg", ic.channel_of(_slack("XBOX")), ic.channel_of(_slack("m5x2")),
            "outlook", "teams"}
    assert ic.ALL_CHANNELS <= seen


def test_snapshot_counts_per_habit_and_requires_every_channel_ok():
    items = [_email("m5c7"), _email("m5c7"), _email("gmail"), _slack("m5x2")]
    ok = {"gmail:m5c7": True, "gmail:gmail": True, "imsg": False,
          "slack:m5x2": True}
    snap = ic.build_snapshot(items, ok, host="ix", now=1000.0)
    h = snap["habits"]
    assert h["ibx m5x2"] == {"count": 2, "ok": True}
    assert h["slack m5x2"] == {"count": 1, "ok": True}
    # ibx s897 spans gmail:gmail + imsg; imsg failed -> count kept, ok False;
    # its badge is email-only, so that half is ok
    assert h["ibx s897"] == {"count": 1, "ok": False, "badge_count": 1, "badge_ok": True}
    # channels this host never fetched are absent, not zero
    for absent in ("ibx i9", "teams", "slack i9"):
        assert absent not in h
    assert snap["ts"] == 1000.0 and snap["host"] == "ix"


def test_channel_started_but_never_finished_is_not_ok():
    snap = ic.build_snapshot([], {"gmail:m5c7": None}, host="h", now=1.0)
    assert snap["habits"]["ibx m5x2"] == {"count": 0, "ok": False}


def test_zero_habits_only_lists_ok_and_empty():
    snap = {"habits": {"ibx m5x2": {"count": 0, "ok": True},
                       "ibx i9": {"count": 0, "ok": False},
                       "slack m5x2": {"count": 2, "ok": True}}}
    assert ic.zero_habits(snap) == ["ibx m5x2"]


def test_write_is_atomic_and_read_merges_hosts_newest_wins(tmp_path):
    now = 10_000.0
    a = ic.build_snapshot([_email("m5c7")], {"gmail:m5c7": True}, host="ix", now=now - 60)
    b = ic.build_snapshot([], {"gmail:m5c7": True, "outlook": True}, host="straylight", now=now - 30)
    ic.write_snapshot(a, tmp_path)
    ic.write_snapshot(b, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "inbox-counts-ix.json", "inbox-counts-straylight.json"]
    badges = ic.read_badges(tmp_path, now=now)
    # straylight is newer for ibx m5x2, and the only source for ibx i9
    assert badges["ibx m5x2"]["count"] == 0 and badges["ibx m5x2"]["host"] == "straylight"
    assert badges["ibx i9"] == {"count": 0, "ok": True, "ts": now - 30, "host": "straylight"}


def test_stale_snapshot_is_ignored(tmp_path):
    now = 50_000.0
    old = ic.build_snapshot([], {"gmail:m5c7": True}, host="ix", now=now - ic.MAX_AGE_S - 1)
    ic.write_snapshot(old, tmp_path)
    assert ic.read_badges(tmp_path, now=now) == {}


def test_corrupt_file_does_not_break_the_reader(tmp_path):
    (tmp_path / "inbox-counts-bad.json").write_text("{not json")
    (tmp_path / "inbox-counts-list.json").write_text("[1,2]")
    good = ic.build_snapshot([], {"imsg": True, "gmail:gmail": True}, host="ok", now=99.0)
    ic.write_snapshot(good, tmp_path)
    assert ic.read_badges(tmp_path, now=100.0)["ibx s897"]["count"] == 0


def test_badge_text_and_norm():
    assert ic.badge_text({"count": 3, "ok": True}) == "✉3"
    assert ic.badge_text({"count": 0, "ok": True}) == "✉0"
    assert ic.badge_text({"count": 3, "ok": False}) == ""
    assert ic.badge_text(None) == ""
    assert ic.norm("ibx - s897") == "ibx s897"
    assert ic.norm("Slack  M5x2") == "slack m5x2"


def test_host_slug_matches_dtd_rule():
    assert ic.host_slug("ix.local") == "ix-local"
    assert ic.host_slug("Straylight-Refit.local") == "straylight-refit-local"
    assert len(ic.host_slug("a" * 40)) == 24


def test_prefer_host_beats_a_newer_foreign_snapshot(tmp_path):
    now = 20_000.0
    mine = ic.build_snapshot([_email("m5c7")], {"gmail:m5c7": True}, host="ix-local", now=now - 120)
    theirs = ic.build_snapshot([], {"gmail:m5c7": True, "outlook": True}, host="straylight", now=now - 10)
    ic.write_snapshot(mine, tmp_path); ic.write_snapshot(theirs, tmp_path)
    b = ic.read_badges(tmp_path, now=now, prefer_host="ix-local")
    assert b["ibx m5x2"]["host"] == "ix-local" and b["ibx m5x2"]["count"] == 1
    # a habit my host never reports still comes from the other host
    assert b["ibx i9"]["host"] == "straylight"
    # a STALE own snapshot does not win
    stale = ic.build_snapshot([], {"gmail:m5c7": True}, host="ix-local", now=now - ic.MAX_AGE_S - 5)
    ic.write_snapshot(stale, tmp_path)
    assert ic.read_badges(tmp_path, now=now, prefer_host="ix-local")["ibx m5x2"]["host"] == "straylight"


# ── card_badge: habit cards + the -1ibx ritual total (2026-11-15) ────────────

def _b(count, ok=True):
    return {"count": count, "ok": ok, "ts": 0, "host": "ix"}


def test_card_badge_habit_shows_zero():
    assert ic.card_badge("slack m5x2", {"slack m5x2": _b(0)}) == "\u27090"
    assert ic.card_badge("Slack - M5x2", {"slack m5x2": _b(3)}) == "\u27093"
    assert ic.card_badge("slack m5x2", {"slack m5x2": _b(3, ok=False)}) == ""
    assert ic.card_badge("groceries", {"slack m5x2": _b(3)}) == ""


# Bug 2026-11-22: the ritual card summed Slack only, so it read \u27090 while
# ibx m5x2 showed \u270942 and ibx s897 \u27093. JM: "-1ibx should be the sum of the
# number we see in slack and ibx for s897 and m5x2". i9 is not part of it.

def test_card_badge_ritual_one_count_per_inbox():
    # JM 2026-12-07: e5 / e个 for the m5x2 and 个人 Gmail, s5 / s9 for the m5x2
    # and i9 Slacks; Outlook and Teams stay off this card
    badges = {"slack m5x2": _b(2), "ibx m5x2": _b(42), "ibx s897": _b(3),
              "slack i9": _b(7), "ibx i9": _b(11), "teams": _b(5)}
    assert ic.card_badge("\U0001F608 -1ibx", badges) == "em:42 e个:3 m:? sm:2 si:7"
    # an inbox no host reports is left out
    assert ic.card_badge("\U0001F608 -1ibx", {"slack m5x2": _b(0)}) == "m:? sm:0"


def test_card_badge_ritual_matches_the_numbers_on_the_inbox_cards(tmp_path):
    # s897's card shows badge_count (Gmail only), so the ritual shows that too
    items = [_email("gmail"), {"type": "imsg", "_data": {}}, _email("m5c7"), _slack("m5x2")]
    ok = {"gmail:gmail": True, "imsg": False, "gmail:m5c7": True, "slack:m5x2": True}
    ic.write_snapshot(ic.build_snapshot(items, ok, host="h", now=1000.0), tmp_path)
    b = ic.read_badges(tmp_path, now=1001.0)
    assert [ic.card_badge(h, b) for h in ("ibx m5x2", "ibx s897", "slack m5x2")] == ["\u27091", "\u27091 m:?", "\u27091"]
    assert ic.card_badge("-1ibx", b) == "em:1 e个:1 m:? sm:1"


def test_card_badge_ritual_leaves_out_a_failed_ping():
    # separate counts, so a failed inbox drops out instead of blanking the card
    assert ic.card_badge("-1ibx", {"slack m5x2": _b(2), "ibx m5x2": _b(0, ok=False)}) == "m:? sm:2"
    assert ic.card_badge("-1ibx", {"slack m5x2": _b(2), "slack i9": _b(0, ok=False)}) == "m:? sm:2"
    assert ic.card_badge("-1ibx", {"ibx i9": _b(50)}) == "m:?"
    assert ic.card_badge("-1ibx", {}) == ""
    # texts are the one inbox drawn when unknown (m:?), see imsg_text; nothing at all stays blank


# ── ibx s897 badge = personal Gmail only (2026-11-21) ───────────────────────
# Bug: on ix the launchd counter cannot read chat.db, so imsg was always
# False, "ibx s897" was ok:false and dtd never badged it even at inbox zero.

def test_s897_badge_from_email_alone_when_imsg_unreadable(tmp_path):
    snap = ic.build_snapshot([], {"gmail:gmail": True, "imsg": False}, host="ix-local", now=1000.0)
    assert snap["habits"]["ibx s897"] == {"count": 0, "ok": False, "badge_count": 0, "badge_ok": True}
    ic.write_snapshot(snap, tmp_path)
    b = ic.read_badges(tmp_path, now=1010.0)
    # terminal dtd reads rec['ok'] / rec['count'] inline; card_badge is web dtd
    assert b["ibx s897"]["ok"] is True and b["ibx s897"]["count"] == 0
    assert ic.card_badge("ibx - s897", b) == "\u27090 m:?"


def test_s897_unreadable_imsg_never_autocloses():
    snap = ic.build_snapshot([], {"gmail:gmail": True, "imsg": False}, host="h", now=1.0)
    assert ic.zero_habits(snap) == []
    # imsg source timed out entirely: still badged, still not closable
    snap = ic.build_snapshot([], {"gmail:gmail": True}, host="h", now=1.0)
    assert snap["habits"]["ibx s897"]["badge_ok"] is True
    assert ic.zero_habits(snap) == []


def test_s897_badge_ignores_imessages_and_blanks_on_gmail_failure(tmp_path):
    items = [_email("gmail"), {"type": "imsg", "_data": {}}, {"type": "imsg", "_data": {}}]
    snap = ic.build_snapshot(items, {"gmail:gmail": True, "imsg": True}, host="h", now=1000.0)
    assert snap["habits"]["ibx s897"] == {"count": 3, "ok": True, "badge_count": 1, "badge_ok": True}
    ic.write_snapshot(snap, tmp_path)
    assert ic.card_badge("ibx s897", ic.read_badges(tmp_path, now=1001.0)) == "\u27091 m:?"
    bad = ic.build_snapshot([], {"gmail:gmail": False, "imsg": True}, host="h", now=1000.0)
    ic.write_snapshot(bad, tmp_path)
    assert ic.card_badge("ibx s897", ic.read_badges(tmp_path, now=1001.0)) == "m:?"   # no envelope; texts unknown


# ── carry_forward / ok-first ranking (2026-12-03: slack m5x2 badge blanked
# by one failed Slack ping on ix) ──────────────────────────────────────────

def test_carry_forward_keeps_last_good_record_when_channel_missing():
    prev = {"ts": 1000.0, "host": "ix", "habits": {"slack m5x2": {"count": 2, "ok": True}}}
    snap = {"ts": 1300.0, "host": "ix", "habits": {}}
    out = ic.carry_forward(snap, prev, now=1300.0)
    assert out["habits"]["slack m5x2"] == {"count": 2, "ok": True, "ts": 1000.0, "carried": True}


def test_carry_forward_replaces_failed_record_but_not_good_one():
    prev = {"ts": 1000.0, "habits": {"slack m5x2": {"count": 2, "ok": True},
                                     "ibx m5x2": {"count": 5, "ok": True}}}
    snap = {"ts": 1300.0, "habits": {"slack m5x2": {"count": 0, "ok": False},
                                     "ibx m5x2": {"count": 1, "ok": True}}}
    out = ic.carry_forward(snap, prev, now=1300.0)
    assert out["habits"]["slack m5x2"]["count"] == 2 and out["habits"]["slack m5x2"]["carried"]
    assert out["habits"]["ibx m5x2"] == {"count": 1, "ok": True}


def test_carry_forward_expires_on_original_ts():
    prev = {"ts": 1000.0, "habits": {"slack m5x2": {"count": 2, "ok": True, "ts": 100.0, "carried": True}}}
    snap = {"ts": 1300.0, "habits": {}}
    assert ic.carry_forward(snap, prev, now=1300.0)["habits"] == {}
    assert ic.carry_forward({"ts": 1, "habits": {}}, None)["habits"] == {}


def test_read_badges_expires_carried_record_by_its_own_ts(tmp_path):
    now = 10_000.0
    _write(tmp_path, "ix", now - 10, {"slack m5x2": {"count": 2, "ok": True,
                                                       "ts": now - ic.MAX_AGE_S - 1, "carried": True},
                                       "ibx m5x2": {"count": 1, "ok": True}})
    b = ic.read_badges(tmp_path, now=now)
    assert "slack m5x2" not in b and b["ibx m5x2"]["count"] == 1


def test_read_badges_prefers_other_hosts_ok_over_own_failure(tmp_path):
    now = 10_000.0
    _write(tmp_path, "ix-local", now - 5, {"slack m5x2": {"count": 0, "ok": False}})
    _write(tmp_path, "straylight", now - 60, {"slack m5x2": {"count": 3, "ok": True}})
    b = ic.read_badges(tmp_path, now=now, prefer_host="ix-local")
    assert b["slack m5x2"]["host"] == "straylight" and b["slack m5x2"]["ok"]


def _write(d, host, ts, habits):
    ic.write_snapshot({"ts": ts, "host": host, "habits": habits}, d)


# ── XBOX Slack from Slack desktop's local state (2026-12-08) ────────────────
# root-state `unreads` is a 0/1 flag; the badge shows unreadHighlights
# (mentions + DMs) and a dot when channels are unread but nothing is
# addressed to JM. Raw count stays the flag.

def _local_slack(tmp_path, flag, hl, now=1000.0):
    rec = {"count": flag, "ok": True, "badge_count": hl, "badge_ok": True,
           "dot": bool(flag and hl == 0)}
    ic.write_snapshot({"ts": now, "host": "s-slack", "habits": {"slack i9": rec}}, tmp_path)
    return ic.read_badges(tmp_path, now=now + 1)


def test_local_slack_mentions_are_the_count(tmp_path):
    b = _local_slack(tmp_path, 1, 3)
    assert "dot" not in b["slack i9"]
    assert ic.card_badge("-1ibx", b) == "m:? si:3"
    assert ic.card_badge("slack i9", b) == "✉3"


def test_local_slack_unread_channels_without_mentions_show_a_dot(tmp_path):
    b = _local_slack(tmp_path, 1, 0)
    assert ic.card_badge("-1ibx", b) == "m:? si:0•"
    assert ic.card_badge("slack i9", b) == "✉0•"


def test_local_slack_nothing_unread_is_plain_zero(tmp_path):
    b = _local_slack(tmp_path, 0, 0)
    assert ic.card_badge("-1ibx", b) == "m:? si:0"


# ── Apple Messages: m:N from the Dock badge (2026-12-15) ─────────────────────
# Full Disk Access is ruled out on Ix, so the texts count comes from the
# Messages Dock badge (imsg_badge_count.py) as the record "imsg" in its own
# file. JM: "integrate messages into my -1ibx and s897 ibx".
def test_imsg_is_the_m_label_on_the_ritual_card():
    b = {"ibx m5x2": _b(4), "ibx s897": _b(1), "imsg": _b(2), "slack m5x2": _b(0), "slack i9": _b(2)}
    assert ic.card_badge("\U0001F608 -1ibx", b) == "em:4 e个:1 m:2 sm:0 si:2"
    assert ic.card_badge("-1ibx", {"imsg": _b(0)}) == "m:0"
    # a failed read, or no record at all, is m:? (JM: no silent failures), never a 0
    assert ic.card_badge("-1ibx", {"ibx m5x2": _b(4), "imsg": _b(3, ok=False)}) == "em:4 m:?"


def test_imsg_rides_on_ibx_s897_only():
    b = {"ibx s897": _b(3), "ibx m5x2": _b(1), "imsg": _b(2)}
    assert ic.card_badge("ibx s897", b) == "✉3 m:2"
    assert ic.card_badge("ibx - s897", b) == "✉3 m:2"
    assert ic.card_badge("ibx m5x2", b) == "✉1"
    assert ic.card_badge("imsg", b) == "✉2"          # no such card; nothing special
    # its own lookup: shows when the Gmail ping failed, and vice versa
    assert ic.card_badge("ibx s897", {"ibx s897": _b(3, ok=False), "imsg": _b(2)}) == "m:2"
    assert ic.card_badge("ibx s897", {"ibx s897": _b(3), "imsg": _b(2, ok=False)}) == "✉3 m:?"
    assert ic.card_badge("ibx s897", {"ibx s897": _b(3)}) == "✉3 m:?"
    assert ic.imsg_label_for("ibx s897", {}) == ""


def test_imsg_record_never_closes_a_habit():
    # the badge is unread-on-Ix, looser than ibx's own test: it is display
    # only, so it is not a channel of any habit and zero_habits ignores its file
    assert "imsg" not in ic.HABIT_CHANNELS
    assert ic.HABIT_CHANNELS["ibx s897"] == ("gmail:gmail", "imsg")   # chat.db channel, unchanged
    assert ic.BADGE_CHANNELS["ibx s897"] == ("gmail:gmail",)


def test_imsg_snapshot_file_merges_with_the_main_one(tmp_path):
    ic.write_snapshot({"ts": 1000.0, "host": "ix-local",
                       "habits": {"ibx s897": {"count": 1, "ok": True}}}, tmp_path)
    ic.write_snapshot({"ts": 1000.0, "host": "ix-local-imsg",
                       "habits": {"imsg": {"count": 4, "ok": True}}}, tmp_path)
    b = ic.read_badges(tmp_path, now=1001.0)
    assert ic.card_badge("ibx s897", b) == "✉1 m:4"
    # the texts file going stale drops only the m label
    b = ic.read_badges(tmp_path, now=1000.0 + ic.MAX_AGE_S + 1)
    assert ic.card_badge("ibx s897", b) == ""


# ── -1ibx link: the busiest inbox (2026-12-16) ────────────────────────────────

def _busy(**counts):
    names = {"em": "ibx m5x2", "ep": "ibx s897", "m": "imsg", "sm": "slack m5x2", "si": "slack i9"}
    return {names[k]: (v if isinstance(v, dict) else {"count": v, "ok": True}) for k, v in counts.items()}


def test_ritual_link_opens_the_inbox_with_the_most_unread():
    assert ic.ritual_link("😈 -1ibx", _busy(em=4, ep=1, m=2, sm=0)) == (
        "https://mail.google.com/mail/u/0/#inbox", ["m5x2"])
    assert ic.ritual_link("-1ibx", _busy(em=0, ep=3, m=2)) == (
        "https://mail.google.com/mail/u/0/#inbox", [])
    assert ic.ritual_link("-1ibx", _busy(em=1, m=4))[0] == "imessage://"
    assert ic.ritual_link("-1ibx", _busy(em=1, sm=2, si=1))[0] == "slack://open"


def test_busiest_ties_failed_pings_and_empty():
    assert ic.busiest(_busy(em=2, ep=2)) == "ibx m5x2"              # tie: card order
    assert ic.busiest(_busy(em={"count": 9, "ok": False}, ep=1)) == "ibx s897"
    assert ic.busiest(_busy(em=0, ep=0, m=0)) is None
    assert ic.busiest({}) is None
    assert ic.ritual_link("-1ibx", _busy(em=0)) is None
    assert ic.ritual_link("ibx m5x2", _busy(em=4)) is None           # only the ritual card


def test_busiest_texts_ceiling_ranks_as_one_and_dot_breaks_all_zero():
    # 14 unread messages may be one thread: it cannot outrank 3 real emails.
    assert ic.busiest(_busy(em=3, m={"count": 14, "ok": True, "bound": "max"})) == "ibx m5x2"
    assert ic.busiest(_busy(em=0, m={"count": 14, "ok": True, "bound": "max"})) == "imsg"
    assert ic.busiest(_busy(em=0, si={"count": 0, "ok": True, "dot": True})) == "slack i9"
