"""Apple Watch sleep → Toggl 睡觉 (JM 2026-12-09, migrating to Apple Watch).

The janus iOS app posts the last 72 h of HealthKit sleepAnalysis samples to
janus-mobile's POST /api/sleep (tools/janus/mobile.py), which calls sync().

FILL-ONLY. Nothing JM logged is deleted, moved or shortened: a 睡觉 or
"fall asleep" he typed is his bedtime and /0t's sleep dock walks back from it
(tools/0t/0t-fast.py compute_sleep_dock); a night-waking log ("xk26
0300-0330") wins over the watch. The sync only creates pieces in the empty
stretches of the watch's window:
  fall asleep  in bed (iPhone/Watch inBed) → first asleep, if ≥ FA_MIN_MIN
  睡觉          first asleep → last asleep (awake gaps < SPLIT_GAP_MIN merged)
split at midnight (day-barrier rule). The one exception is janus's own 00:00
guess (tools/tg/janus.py _auto_sleep_tick, id in janus-auto-sleep.json): a
placeholder, so it is deleted when the real window covers it.

Idempotent per night: the ledger (~/vault/z_meta/sleep-sync/YYYY-MM-DD.json,
keyed by the night's wake date) keeps the session and the Toggl ids it
created. The same data again is a no-op; revised data (the watch re-scores
a night) deletes only the sync's own pieces and redoes them. A running timer
counts as occupied: overnight runaways are janus's stale-cut's job.

/0t defers the night's sleep dock until a ledger exists (expected_but_missing),
and sync() runs the dock itself once it lands (DOCK_HOOK).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import subprocess
import time
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
ROOT = Path(os.environ.get("SLEEP_SYNC_DIR") or Path.home() / "vault" / "z_meta" / "sleep-sync")
AUTO_SLEEP_STATE = Path.home() / ".local" / "state" / "jm" / "janus-auto-sleep.json"
SLEEP_DESC, FA_DESC = "睡觉", "fall asleep"
SLEEP_PROJECT_ID = 108358083
FA_PROJECT_FALLBACK = 109932707          # hcmc, where "fall asleep" usually lives
ASLEEP = {"asleepCore", "asleepDeep", "asleepREM", "asleepUnspecified", "asleep"}
SPLIT_GAP_MIN = 45        # awake longer than this = two sessions (a night waking)
FA_MIN_MIN = 5
FA_LOOKBACK_H = 3
SETTLE_MIN = 15           # a session must have ended this long ago
MIN_PIECE_SEC = 60
ACTIVE_DAYS = 3           # a ledger this recent = the watch feed is live
WRITE_PAUSE = 1.1         # Toggl allows ~1 request/s
DOCK_HOOK = ["python3", str(Path.home() / "i446-monorepo/tools/0t/0t-fast.py"), "--sleep-dock"]


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ)


def parse(payload: dict) -> list[dict]:
    out = []
    for x in payload.get("samples") or []:
        try:
            out.append({"start": _ts(x["start"]), "end": _ts(x["end"]),
                        "value": str(x.get("value") or ""),
                        "watch": "watch" in str(x.get("product") or "").lower()})
        except Exception:  # noqa: BLE001 -- one bad sample never sinks the post
            continue
    return out


def sessions(samples: list[dict]) -> list[dict]:
    """Asleep spans (Watch samples only when the Watch reported any) merged
    across awake gaps < SPLIT_GAP_MIN, each with its in-bed start if any."""
    asleep = [s for s in samples if s["value"] in ASLEEP and s["end"] > s["start"]]
    if any(s["watch"] for s in asleep):
        asleep = [s for s in asleep if s["watch"]]
    asleep.sort(key=lambda s: s["start"])
    out: list[dict] = []
    for s in asleep:
        if out and (s["start"] - out[-1]["end"]).total_seconds() < SPLIT_GAP_MIN * 60:
            out[-1]["end"] = max(out[-1]["end"], s["end"])
        else:
            out.append({"start": s["start"], "end": s["end"]})
    beds = [s for s in samples if s["value"] == "inBed"]
    for sess in out:
        lo = sess["start"] - dt.timedelta(hours=FA_LOOKBACK_H)
        starts = [b["start"] for b in beds if lo <= b["start"] < sess["start"] <= b["end"]
                  + dt.timedelta(minutes=FA_MIN_MIN)]
        fa = min(starts) if starts else None
        if fa and (sess["start"] - fa).total_seconds() >= FA_MIN_MIN * 60:
            sess["bed"] = fa
    return out


def _split_midnight(a: dt.datetime, b: dt.datetime) -> list[tuple]:
    out = []
    while a.date() != b.date():
        nxt = dt.datetime.combine(a.date() + dt.timedelta(days=1), dt.time(), TZ)
        out.append((a, nxt - dt.timedelta(seconds=1)))   # ends 23:59:59
        a = nxt
    out.append((a, b))
    return [(x, y) for x, y in out if (y - x).total_seconds() >= MIN_PIECE_SEC]


def _free(lo: dt.datetime, hi: dt.datetime, busy: list[tuple]) -> list[tuple]:
    out, cur = [], lo
    for a, b in sorted(busy):
        if b <= cur or a >= hi:
            continue
        if a > cur:
            out.append((cur, a))
        cur = max(cur, b)
    if cur < hi:
        out.append((cur, hi))
    return out


def plan(sess: dict, entries: list[dict], guess_id=None) -> tuple[list, list]:
    """(deletes, creates) for one session. entries: Toggl entries with
    start/end tz-aware, desc, id, running. creates: (desc, start, end)."""
    lo, hi = sess.get("bed") or sess["start"], sess["end"]
    deletes, busy = [], []
    for e in entries:
        if not (e["start"] < hi and e["end"] > lo):
            continue
        if guess_id is not None and str(e.get("id")) == str(guess_id) \
                and (e.get("desc") or "").strip() == SLEEP_DESC and not e.get("running"):
            deletes.append(e["id"])
            continue
        busy.append((e["start"], e["end"]))
    creates = []
    for a, b in _free(lo, hi, busy):
        for desc, x, y in (((FA_DESC, a, min(b, sess["start"])), (SLEEP_DESC, max(a, sess["start"]), b))):
            if y > x:
                creates += [(desc, p, q) for p, q in _split_midnight(x, y)]
    return deletes, creates


# ── ledger ───────────────────────────────────────────────────────────────────

def _path(night: dt.date) -> Path:
    return ROOT / f"{night.isoformat()}.json"


def load(night: dt.date) -> dict:
    try:
        return json.loads(_path(night).read_text())
    except Exception:
        return {}


def save(night: dt.date, data: dict) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    tmp = _path(night).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    tmp.replace(_path(night))


def night_of(sess: dict) -> dt.date:
    """Keyed by wake date: the night of 12/8→12/9 is 2026-12-09."""
    return sess["end"].date()


def dock_marker(wake_date: dt.date) -> Path:
    """/0t leaves this when it deferred the night's dock; sync() runs the dock
    once the night lands and removes it."""
    return ROOT / f"{wake_date.isoformat()}.dock-pending"


def expected_but_missing(wake_date: dt.date, today: dt.date | None = None) -> bool:
    """For /0t: the watch feed is live (a ledger within ACTIVE_DAYS) but this
    night's has not landed yet, so its dock should wait."""
    today = today or dt.datetime.now(TZ).date()
    if _path(wake_date).exists():
        return False
    return any(_path(today - dt.timedelta(days=d)).exists() for d in range(1, ACTIVE_DAYS + 1))


# ── apply ────────────────────────────────────────────────────────────────────

def _fetch(lo: dt.datetime, hi: dt.datetime, toggl_api) -> list[dict]:
    raw = toggl_api.get_entries(start_date=(lo.date() - dt.timedelta(days=1)).isoformat(),
                                end_date=(hi.date() + dt.timedelta(days=1)).isoformat())
    if raw is None:
        raise RuntimeError("toggl returned None")
    now = dt.datetime.now(TZ)
    out = []
    for e in raw:
        st = _ts(e["start"])
        en = _ts(e["stop"]) if e.get("stop") else now
        out.append({"start": st, "end": en, "desc": e.get("description") or "",
                    "id": e.get("id"), "running": not e.get("stop"),
                    "project_id": e.get("project_id")})
    return out


def _fa_project(entries: list[dict]) -> int:
    for e in sorted(entries, key=lambda e: e["start"], reverse=True):
        if (e["desc"] or "").strip().lower() == FA_DESC and e.get("project_id"):
            return e["project_id"]
    return FA_PROJECT_FALLBACK


def _guess_id(night: dt.date):
    try:
        st = json.loads(AUTO_SLEEP_STATE.read_text())
        return st.get("id") if st.get("date") == night.isoformat() else None
    except Exception:  # noqa: BLE001
        return None


def sync(payload: dict, toggl_api, now: dt.datetime | None = None, dry: bool = False) -> dict:
    now = now or dt.datetime.now(TZ)
    report = {"nights": []}
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(ROOT / ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        for sess in sessions(parse(payload)):
            if sess["end"] > now - dt.timedelta(minutes=SETTLE_MIN):
                continue
            night = night_of(sess)
            if night < now.date() - dt.timedelta(days=3):
                continue
            led = load(night)
            key = f"{sess.get('bed', sess['start']).isoformat()}|{sess['end'].isoformat()}"
            sessions_led = led.setdefault("sessions", {})
            if key in sessions_led:
                continue
            entries = _fetch(sess.get("bed") or sess["start"], sess["end"], toggl_api)
            # Revised night: drop the sync's own earlier pieces that overlap
            # this session before refilling (never anything JM made).
            old_ids = {str(i) for k, v in sessions_led.items() for i in v.get("ids", [])
                       if _overlaps(k, sess)}
            stale = [e for e in entries if str(e["id"]) in old_ids]
            entries = [e for e in entries if str(e["id"]) not in old_ids]
            deletes, creates = plan(sess, entries, _guess_id(night))
            rec = {"bed": sess.get("bed"), "asleep": sess["start"], "wake": sess["end"],
                   "deleted": [e["id"] for e in stale] + deletes,
                   "creates": [(d, a.isoformat(), b.isoformat()) for d, a, b in creates], "ids": []}
            if not dry:
                fa_pid = _fa_project(entries)
                for eid in rec["deleted"]:
                    toggl_api.delete_entry(eid)
                    time.sleep(WRITE_PAUSE)
                for k in [k for k in sessions_led if _overlaps(k, sess)]:
                    sessions_led.pop(k)
                for d, a, b in creates:
                    res = toggl_api.create_entry(
                        d, a.isoformat(), b.isoformat(), int((b - a).total_seconds()),
                        SLEEP_PROJECT_ID if d == SLEEP_DESC else fa_pid, ["😈"])
                    if isinstance(res, dict) and res.get("id"):
                        rec["ids"].append(res["id"])
                    time.sleep(WRITE_PAUSE)
                sessions_led[key] = rec
                led["at"] = now.isoformat(timespec="seconds")
                save(night, led)
                pending = dock_marker(night)
                if pending.exists():
                    r = subprocess.run(DOCK_HOOK + [night.isoformat()], capture_output=True,
                                       text=True, timeout=120, stdin=subprocess.DEVNULL)
                    if r.returncode == 0:
                        pending.unlink(missing_ok=True)
                    rec["dock"] = (r.stdout or r.stderr).strip()[-200:]
            report["nights"].append({"night": night.isoformat(), **{k: v for k, v in rec.items()}})
    return report


def _overlaps(key: str, sess: dict) -> bool:
    a, b = (_ts(x) for x in key.split("|"))
    lo = sess.get("bed") or sess["start"]
    return a < sess["end"] and b > lo
