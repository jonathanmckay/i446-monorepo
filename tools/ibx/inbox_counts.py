"""inbox_counts — per-habit pending counts for the daily inbox cards.

ibx0 writes one snapshot per fetch cycle to the Syncthing-synced vault
(~/vault/z_ibx/inbox-counts-<host>.json); dtd reads every host's file and
badges each inbox habit row with its pending count (``ibx i9 (4) [20] ✉3``);
ibx0 auto-closes a habit whose every channel was pinged successfully and
came back empty (2026-11-12, JM: "put the number of messages that are pending
on the daily tasks and close if there is a successful ping and the number is
zero").

A *channel* is one fetch target (a Gmail account, a Slack workspace, iMessage,
Outlook, Teams). A *habit* is a 0n daily card; most map to one channel,
``ibx s897`` spans two (personal Gmail + iMessage). A habit appears in a
snapshot only when every one of its channels reported this cycle, and is
``ok`` only when every one of them succeeded — a host that cannot reach a
channel (ix has no Outlook) simply never writes that habit, so it can neither
badge nor close it. The old behaviour closed all six habits on the first
inbox zero of the day regardless of which sources had actually answered.

Pure: no network, no console. Everything that touches a fetcher lives in
ibx0.py.
"""

from __future__ import annotations

import glob
import json
import os
import re
import socket
import time
from pathlib import Path

HABIT_CHANNELS: dict[str, tuple[str, ...]] = {
    "ibx m5x2": ("gmail:m5c7",),
    "ibx s897": ("gmail:gmail", "imsg"),
    "ibx i9": ("outlook",),
    "slack i9": ("slack:XBOX",),
    "slack m5x2": ("slack:m5x2",),
    "teams": ("teams",),
}

# Channels the dtd badge counts, where that is narrower than the habit's full
# set (JM 2026-11-21: "count by ibx s897 based on the number of emails in my
# inbox"). ix's launchd counter cannot read chat.db (no Full Disk Access), so
# requiring iMessage blanked the s897 badge there for good. Auto-close is NOT
# narrowed: it still needs every channel in HABIT_CHANNELS pinged and empty.
BADGE_CHANNELS: dict[str, tuple[str, ...]] = {
    "ibx s897": ("gmail:gmail",),
}

ALL_CHANNELS: frozenset[str] = frozenset(c for cs in HABIT_CHANNELS.values() for c in cs)

Z_IBX = Path.home() / "vault" / "z_ibx"
FILE_PREFIX = "inbox-counts-"
# A badge older than this is not shown and never closes anything: a dead
# poller must not keep reporting yesterday's zero.
MAX_AGE_S = 15 * 60


def norm(name: str) -> str:
    """Bridge the sheet spelling ("ibx - s897") and Todoist ("ibx s897")."""
    return re.sub(r"\s+", " ", name.lower().replace(" - ", " ")).strip()


def host_slug(hostname: str | None = None) -> str:
    """Same rule as dtd.sh's DTD_HOSTSLUG so the per-host files line up."""
    h = (hostname if hostname is not None else socket.gethostname()).lower()
    return re.sub(r"[^a-z0-9]+", "-", h).strip("-")[:24] or "host"


def channel_of(item: dict) -> str | None:
    """Fetch target an ibx0 queue item came from, or None if unmapped."""
    t = item.get("type")
    d = item.get("_data") or {}
    if t == "email":
        acct = (d.get("email") or {}).get("_account")
        return f"gmail:{acct}" if acct else None
    if t == "imsg":
        return "imsg"
    if t == "slack":
        ws = d.get("workspace")
        return f"slack:{ws}" if ws else None
    if t in ("outlook", "teams"):
        return t
    return None


def build_snapshot(items, channel_ok: dict, host: str | None = None, now: float | None = None) -> dict:
    """Count pending items per habit.

    ``channel_ok`` maps channel → True (fetched fine), False (fetch failed) or
    None (started, never finished). A habit is written only when all of its
    channels have an entry; ``ok`` requires every one to be True. Counts are
    reported even for a failed channel (the items that did arrive are still
    pending), but ``ok`` False stops dtd from badging and ibx0 from closing.

    A habit listed in BADGE_CHANNELS is written as soon as its badge channels
    reported, and also carries ``badge_count`` / ``badge_ok`` over those
    channels alone; ``count`` / ``ok`` keep covering every channel (a channel
    that never reported counts as not ok), so zero_habits is unchanged.
    """
    per_channel: dict[str, int] = {}
    for it in items:
        ch = channel_of(it)
        if ch is not None:
            per_channel[ch] = per_channel.get(ch, 0) + 1
    habits: dict[str, dict] = {}
    for habit, chans in HABIT_CHANNELS.items():
        badge_chans = BADGE_CHANNELS.get(habit, chans)
        if any(c not in channel_ok for c in badge_chans):
            continue
        rec = {
            "count": sum(per_channel.get(c, 0) for c in chans),
            "ok": all(channel_ok.get(c) is True for c in chans),
        }
        if badge_chans != chans:
            rec["badge_count"] = sum(per_channel.get(c, 0) for c in badge_chans)
            rec["badge_ok"] = all(channel_ok.get(c) is True for c in badge_chans)
        habits[habit] = rec
    return {
        "ts": now if now is not None else time.time(),
        "host": host or host_slug(),
        "habits": habits,
    }


def snapshot_path(host: str | None = None, z_ibx: Path | None = None) -> Path:
    return (z_ibx or Z_IBX) / f"{FILE_PREFIX}{host or host_slug()}.json"


def write_snapshot(snap: dict, z_ibx: Path | None = None) -> Path:
    """Atomic write (rename) so a reader never sees a torn file."""
    p = snapshot_path(snap.get("host"), z_ibx)
    p.parent.mkdir(parents=True, exist_ok=True)
    # One tmp per writer: the 60 s counts tick and ibxm5x2-auto's recount can
    # overlap, and with a shared name one renamed the other's file away
    # (FileNotFoundError, 2026-12-05).
    tmp = p.with_suffix(".json.%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, p)
    return p


def read_badges(z_ibx: Path | None = None, now: float | None = None,
                max_age: float = MAX_AGE_S, prefer_host: str | None = None) -> dict[str, dict]:
    """One fresh entry per habit across every host's file.

    Returns {habit: {"count", "ok", "ts", "host"}}. Stale files (older than
    ``max_age``) and unparsable ones are ignored. Two hosts may both report a
    habit (Straylight and ix both read Gmail) and they legitimately disagree:
    day-skips, the iMessage processed map and Gmail triage are per host. A
    fresh entry from ``prefer_host`` (dtd passes its own host) therefore wins
    outright, so the badge matches what opening ibx on this machine would
    show; otherwise the newest timestamp wins.

    Display only (auto-close reads the raw snapshot): a record carrying
    ``badge_count`` / ``badge_ok`` is returned with those AS ``count`` / ``ok``,
    so every reader (card_badge here, terminal dtd's inline check) badges from
    the narrowed channels without knowing about them.
    """
    now = time.time() if now is None else now
    out: dict[str, dict] = {}
    pattern = str((z_ibx or Z_IBX) / f"{FILE_PREFIX}*.json")
    for fp in glob.glob(pattern):
        try:
            with open(fp, encoding="utf-8") as f:
                snap = json.load(f)
        except Exception:
            continue
        if not isinstance(snap, dict):
            continue
        file_ts = snap.get("ts")
        if not isinstance(file_ts, (int, float)) or now - file_ts > max_age or file_ts > now + 300:
            continue
        for habit, rec in (snap.get("habits") or {}).items():
            if not isinstance(rec, dict) or "count" not in rec:
                continue
            # A carried record keeps the ts of the fetch that produced it, so
            # it expires on its own clock, not the file's (2026-12-03).
            ts = rec.get("ts", file_ts)
            if not isinstance(ts, (int, float)) or now - ts > max_age:
                continue
            if "badge_ok" in rec and "badge_count" in rec:
                count, ok = rec["badge_count"], rec["badge_ok"]
            else:
                count, ok = rec["count"], rec.get("ok")
            new = {"count": int(count), "ok": bool(ok), "ts": ts,
                   "host": snap.get("host", "")}
            # Unread with nothing addressed to JM (slack_local_count: XBOX
            # mentions are 0 but channels are unread). Only set when true.
            if rec.get("dot"):
                new["dot"] = True
            # imsg only (imsg_badge_count.resolve): the count is a floor
            # ("min") or a ceiling ("max") on unread threads, see imsg_text.
            if rec.get("bound") in ("min", "max"):
                new["bound"] = rec["bound"]
            key = norm(habit)
            cur = out.get(key)
            if cur is None or _rank(new, prefer_host) > _rank(cur, prefer_host):
                out[key] = new
    return out


def _rank(rec: dict, prefer_host: str | None) -> tuple:
    """Which of two hosts' records a badge shows: an ok record beats a failed
    one, then this host's beats another's, then the newest. Was host-first
    until 2026-12-03, when a failed local Slack ping hid the other host's
    fresh ok count and blanked the badge."""
    return (rec["ok"], rec["host"] == prefer_host, rec["ts"])


def carry_forward(snap: dict, prev: dict | None, now: float | None = None,
                  max_age: float = MAX_AGE_S) -> dict:
    """Keep a habit's last good record when this cycle failed or missed it.

    A single Slack timeout used to blank the badge until the next good cycle
    (2026-12-03, ~3% of runs on ix). The carried record keeps its original
    ``ts`` (read_badges expires it 15 min after the fetch that produced it)
    and is marked ``carried`` so daily_watch still sees the failure. Headless
    runs only: auto-close never reads a carried count."""
    if not prev or not isinstance(prev.get("habits"), dict):
        return snap
    now = time.time() if now is None else now
    prev_ts = prev.get("ts")
    habits = snap.setdefault("habits", {})
    for habit, old in prev["habits"].items():
        if not isinstance(old, dict) or not _rec_ok(old):
            continue
        ts = old.get("ts", prev_ts)
        if not isinstance(ts, (int, float)) or now - ts > max_age:
            continue
        cur = habits.get(habit)
        if cur is None or not _rec_ok(cur):
            habits[habit] = {**old, "ts": ts, "carried": True}
    return snap


def _rec_ok(rec: dict) -> bool:
    return bool(rec.get("badge_ok")) if "badge_ok" in rec else bool(rec.get("ok"))


def badge_text(rec: dict | None) -> str:
    """Row suffix for dtd: '✉3' when the ping succeeded, '' otherwise.

    Returned as the escaped envelope so dtd's embedded generator stays ASCII.
    """
    if not rec or not rec.get("ok"):
        return ""
    return "✉" + str(rec["count"]) + ("\u2022" if rec.get("dot") else "")


# The 😈 -1ibx block-ritual card: one count per inbox, labelled by account
# (JM 2026-12-07: "-1ibx should show e5 and e个 for the m5x2 and 个人 emails
# respectively", "s9 and s5 for m5x2 and i9 slacks"), so "em:4 e个:1 sm:0
# si:2". Letters, not digits, in the labels so they never read as counts
# (JM 2026-12-07: "em rather than e5 - I want to be able to use my eye to
# search for numbers"). Was the e/s sums over ibx s897, ibx m5x2 and slack m5x2 (2026-11-22);
# i9 Slack is back in.
RITUAL_HABITS: tuple[tuple[str, str], ...] = (
    ("ibx m5x2", "em"), ("ibx s897", "e个"), ("imsg", "m"), ("slack m5x2", "sm"), ("slack i9", "si"),
)

# Apple Messages (2026-12-15): not a habit of its own. imsg_badge_count.py on
# Ix reads the unread count off the Messages Dock badge (no chat.db: Full Disk
# Access is ruled out there) and writes it as the record "imsg" in its own
# snapshot file. It is the `m` label on the -1ibx card above and rides along
# on the habit cards listed here; an unknown count is drawn as m:?, not left out. Display only: the badge is unread-on-Ix, a
# looser test than ibx's own "not yet handled", so it never closes a habit.
IMSG_KEY = "imsg"
IMSG_LABEL = "m"
IMSG_HABITS: frozenset[str] = frozenset({"ibx s897"})


def imsg_text(badges: dict[str, dict]) -> str:
    """'m:2' (unread threads), or 'm:?' when the count is unknown: the read failed, or no
    fresh record exists at all (counter dead, file stale). JM 2026-12-15:
    "a failed read shows ? rather than nothing ... I don't like silent
    failures". '' only when there are no badges at all to draw."""
    if not badges:
        return ""
    rec = badges.get(IMSG_KEY)
    if not rec or not rec.get("ok"):
        return IMSG_LABEL + ":?"
    # Unread THREADS (2026-12-16). 'm:1+' = at least that many (the Dock
    # badge is up but no unread row is on screen); 'm:\u226414' = the rows
    # could not be read, so this is the badge's unread-message count, which
    # the thread count cannot exceed.
    bound = rec.get("bound")
    return "%s:%s%d%s" % (IMSG_LABEL, "\u2264" if bound == "max" else "",
                          int(rec["count"]), "+" if bound == "min" else "")


def imsg_label_for(name: str, badges: dict[str, dict]) -> str:
    """imsg_text for a card that carries the texts count, '' for any other
    card. Independent of the card's own badge: it shows even when that
    inbox's ping failed."""
    if norm(name.replace("\U0001F608", " ")) not in IMSG_HABITS:
        return ""
    return imsg_text(badges)


def card_badge(name: str, badges: dict[str, dict]) -> str:
    """Badge for any dtd card name (annotations already stripped).

    An inbox habit gets its own count, plus the texts count on the cards in
    IMSG_HABITS ('\u27093 m:2'). The -1ibx ritual card gets each
    RITUAL_HABITS inbox under its label. An inbox no host reports, or whose
    ping failed, is left out: with separate counts nothing is summed, so a
    missing part can no longer pass for a full total (the reason the old sum
    blanked on any failure).
    """
    if not badges:
        return ""
    key = norm(name.replace("\U0001F608", " "))
    if "-1ibx" in key.split():
        # Texts are the exception to "left out": unknown shows as m:?.
        return " ".join(imsg_text(badges) if h == IMSG_KEY else
                        "%s:%d%s" % (label, int(badges[h]["count"]),
                                     "\u2022" if badges[h].get("dot") else "")
                        for h, label in RITUAL_HABITS
                        if h == IMSG_KEY or (h in badges and badges[h].get("ok")))
    return " ".join(x for x in (badge_text(badges.get(key)), imsg_label_for(key, badges)) if x)


# Where the -1ibx card's link goes for each inbox (JM 2026-12-16: "a link to
# open whichever inbox has the most unreads"): (url, domain label). The label
# picks the Chrome profile (dtd_link.profile_for); Gmail is /u/0 inside each
# profile (comms-launcher). Messages and Slack are desktop apps, opened by
# scheme (dtd_link.APP_SCHEMES).
RITUAL_LINKS: dict[str, tuple[str, str | None]] = {
    "ibx m5x2": ("https://mail.google.com/mail/u/0/#inbox", "m5x2"),
    "ibx s897": ("https://mail.google.com/mail/u/0/#inbox", None),
    "imsg": ("imessage://", None),
    "slack m5x2": ("slack://open", None),
    "slack i9": ("slack://open", None),
}


def busiest(badges: dict[str, dict]) -> str | None:
    """The RITUAL_HABITS inbox with the most unread, None when all are empty
    or unknown. Ties go to RITUAL_HABITS order. A texts count that is only a
    ceiling (bound "max": unread messages, not threads) ranks as 1, so it
    cannot outrank an inbox that is really fuller. With every count at zero,
    an inbox showing the unread dot wins."""
    best, best_n = None, 0
    dotted = None
    for habit, _label in RITUAL_HABITS:
        rec = (badges or {}).get(habit)
        if not rec or not rec.get("ok"):
            continue
        n = int(rec.get("count") or 0)
        if rec.get("bound") == "max":
            n = min(n, 1)
        if n > best_n:
            best, best_n = habit, n
        if dotted is None and rec.get("dot"):
            dotted = habit
    return best or dotted


def is_ritual_ibx(name: str) -> bool:
    return "-1ibx" in norm((name or "").replace("\U0001F608", " ")).split()


def ritual_link(name: str, badges: dict[str, dict]) -> tuple[str, list[str]] | None:
    """(url, labels) for the -1ibx card: the busiest inbox. None for any
    other card, or when nothing is unread."""
    if not is_ritual_ibx(name):
        return None
    habit = busiest(badges)
    if not habit:
        return None
    url, label = RITUAL_LINKS[habit]
    return url, ([label] if label else [])


def zero_habits(snap: dict) -> list[str]:
    """Habits this snapshot proves empty: pinged ok, nothing pending."""
    return [h for h, r in (snap.get("habits") or {}).items()
            if r.get("ok") and int(r.get("count", 0)) == 0]
