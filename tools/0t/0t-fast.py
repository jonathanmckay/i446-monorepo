#!/usr/bin/env python3
"""0t-fast.py — Fast /0t: compute sleep, write to 0₦, refresh dashboard, mark done.

No donut chart. Instead refreshes the personal dashboard points cache
so the Points/Day and Time/Day charts stay current.

Usage:
    python3 0t-fast.py [YYYY-MM-DD]   # date = yesterday (default)
    python3 0t-fast.py --kid-time [YYYY-MM-DD] [--days N] [--dry-run]
    python3 0t-fast.py --weekly-time [YYYY-MM-DD] [--days N] [--dry-run]
    python3 0t-fast.py --weekly-time --companions [--today] [--dry-run]
"""
from __future__ import annotations

import functools
import importlib.util
import json
import os
import subprocess
import sys
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Imports from project
# ---------------------------------------------------------------------------

# toggl client-side throttle — shared (fcntl-locked) state file across every
# process that hits Toggl, so this standalone script can't burst past the others
# and trip the free-tier limit. Loaded by path (it has no relative imports).
_TH_PATH = Path.home() / "i446-monorepo/mcp/toggl_server/throttle.py"
_TH_SPEC = importlib.util.spec_from_file_location("toggl_throttle", _TH_PATH)
_throttle = importlib.util.module_from_spec(_TH_SPEC)
sys.modules["toggl_throttle"] = _throttle
_TH_SPEC.loader.exec_module(_throttle)

# toggl — direct API calls (can't import toggl_api due to relative imports)
import urllib.error  # noqa: E402
TOGGL_API_BASE = "https://api.track.toggl.com/api/v9"
SLEEP_PROJECT_ID = 108358083
HCMC_PROJECT_ID = 109932707

# 0分 writes go through the excel-http daemon (lib/neon/excel) so they land in
# the audit ledger — same ban as did-fast.py: raw AppleScript 0分 writes are
# prohibited. 0n goes the same way (no raw fallback since 2026-11-29). No
# AppleScript at all since 2026-12-12: the book needs no `save workbook`.
sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
from neon import excel as neon_excel  # noqa: E402
import sleep_sync  # noqa: E402  Apple Watch sleep → 睡觉 (lib/sleep_sync.py)

# Passive media audit (ActivityWatch + Screen Time vs Toggl hcmc/hcmc2)
_MA_PATH = Path(__file__).parent / "media_audit.py"
_MA_SPEC = importlib.util.spec_from_file_location("media_audit", _MA_PATH)
media_audit_mod = importlib.util.module_from_spec(_MA_SPEC)
sys.modules["media_audit"] = media_audit_mod
_MA_SPEC.loader.exec_module(media_audit_mod)

# Kid-time columns (0n xk20/xk22/xk26/xk88) filled from Toggl at day close
_KT_PATH = Path(__file__).parent / "kid_time.py"
_KT_SPEC = importlib.util.spec_from_file_location("kid_time", _KT_PATH)
kid_time_mod = importlib.util.module_from_spec(_KT_SPEC)
sys.modules["kid_time"] = kid_time_mod
_KT_SPEC.loader.exec_module(kid_time_mod)

# Weekly per-minute 1n+ cells (s897 / family / relax / 业写) backstop from Toggl
_WT_PATH = Path(__file__).parent / "weekly_time.py"
_WT_SPEC = importlib.util.spec_from_file_location("weekly_time", _WT_PATH)
weekly_time_mod = importlib.util.module_from_spec(_WT_SPEC)
sys.modules["weekly_time"] = weekly_time_mod
_WT_SPEC.loader.exec_module(weekly_time_mod)


def _load_toggl_key() -> str:
    """Load Toggl API key from env or ~/.claude.json MCP config."""
    key = os.environ.get("TOGGL_API_KEY", "")
    if key:
        return key
    claude_json = Path.home() / ".claude.json"
    if claude_json.exists():
        data = json.loads(claude_json.read_text())
        env = data.get("mcpServers", {}).get("toggl_server", {}).get("env", {})
        key = env.get("TOGGL_API_KEY", "")
        if key:
            return key
    return ""


TOGGL_API_KEY = _load_toggl_key()


def _toggl_api():
    """The shared Toggl client. Entry reads use its get_entries (shared
    throttle, per-bucket 402 cooldown, request log) instead of a raw GET
    (2026-10-20)."""
    os.environ.setdefault("TOGGL_API_KEY", TOGGL_API_KEY)
    root = str(Path.home() / "i446-monorepo")
    if root not in sys.path:
        sys.path.insert(0, root)
    from mcp.toggl_server import toggl_api  # noqa: E402
    return toggl_api


# did-fast
DID_FAST = Path.home() / "i446-monorepo/tools/did/did-fast.py"
_MC_PATH = Path.home() / "i446-monorepo/tools/did/mark-completed.py"
_MC_SPEC = importlib.util.spec_from_file_location("mark_completed", _MC_PATH)
mc = importlib.util.module_from_spec(_MC_SPEC)
_MC_SPEC.loader.exec_module(mc)  # type: ignore[union-attr]

# Dashboard cache
DASHBOARD_DIR = Path.home() / "i446-monorepo/tools/personal-dashboard"
POINTS_CACHE = DASHBOARD_DIR / ".points-cache.json"
NEON_XLSX = Path.home() / "OneDrive/vault-excel/Neon分v12.2.xlsx"

# Sleep project name
SLEEP_PROJECT = "睡觉"


@functools.lru_cache(maxsize=16)
def get_toggl_entries(d: date) -> list[dict]:
    """Fetch raw Toggl entries for a date via API.

    Memoized per-process (2026-09-02): compute_sleep_dock,
    compute_sleep, and main() each independently call gather_entries_local for
    overlapping (yesterday, today/sleep_date) pairs, so a single /0t run could
    fetch the SAME date up to 4x without this. Safe: every caller only reads
    entries (grepped for in-place `e[...] = ` mutation across this file --
    none), and all reads happen before any Toggl-mutating action within the
    same process. 16, not 8: weekly_time reads back to the week's Sunday,
    up to 9 distinct dates with kid_time's sweep."""
    return _toggl_api().get_entries(d.isoformat(), (d + timedelta(days=1)).isoformat())


# Toggl returns timestamps in UTC; all hour/date logic must be done in local time.
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py


def _local_tz() -> ZoneInfo:
    """Live-resolved active timezone — see lib/daytime.py. Not cached: an
    in-progress /travel change or an OS TZ change must be picked up on the
    next call, not frozen at import."""
    return daytime.active_zone()


def entry_local_dt(e: dict) -> datetime | None:
    """Parse a Toggl entry's start into a local-tz-aware datetime (None if unparseable)."""
    s = e.get("start", "")
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_local_tz())


def gather_entries_local(*days: date) -> list[dict]:
    """Fetch entries across one or more local day-buckets and dedupe by id.

    get_entries sends local-midnight bounds (2026-10-20); the overnight window
    still spans yesterday's and today's buckets.
    """
    seen: dict = {}
    for d in days:
        for e in get_toggl_entries(d):
            eid = e.get("id")
            if eid is not None:
                seen[eid] = e
    return list(seen.values())


# Value-tag minute totals (-1/-2/-3 -> 0n AV/AW/AX) are NOT written here any
# more (2026-09-17). They are credited once, at timer stop, by
# mcp/toggl_server/tag_credits.py onto the entry's local day. The old
# absolute SET of yesterday's totals here overwrote those appends and AX's
# =N+O formula, and bucketed entries by UTC date.


def detect_night_hcmc(yesterday: date) -> int | None:
    """If an hcmc entry ends right when sleep begins (yesterday evening, local >=20:00),
    return its minutes. Times are evaluated in local tz; bedtime (e.g. 23:xx PDT) lands in
    the next UTC bucket, so both day-buckets are gathered."""
    today = yesterday + timedelta(days=1)
    timed = []
    for e in gather_entries_local(yesterday, today):
        if e.get("duration", 0) <= 0:
            continue
        ldt = entry_local_dt(e)
        if ldt is None:
            continue
        timed.append((ldt, e))
    timed.sort(key=lambda t: t[0])

    # Find the first sleep entry that begins yesterday evening (local date == yesterday, >=20:00)
    first_sleep_idx = None
    for i, (ldt, e) in enumerate(timed):
        if (e.get("project_id") == SLEEP_PROJECT_ID
                and ldt.date() == yesterday and ldt.hour >= 20):
            first_sleep_idx = i
            break

    if first_sleep_idx is None or first_sleep_idx == 0:
        return None

    # Check if the immediately preceding entry is hcmc
    _, prev = timed[first_sleep_idx - 1]
    if prev.get("project_id") != HCMC_PROJECT_ID:
        return None

    return prev.get("duration", 0) // 60


def mark_night_hcmc(minutes: int, target_date: date) -> dict:
    """Write auto-detected pre-sleep hcmc minutes to 0n "night hcmc" on the day
    the entry OCCURRED, and only into an EMPTY cell.

    Direct row-targeted write, not did-fast: did-fast's 0n path refuses past
    dates ("posthoc flow"), which is why the old call routed through `today` —
    and on 2026-07-24 a backfill run (`0t-fast.py 2026-07-22`) therefore
    stamped 7/22's detected 30min onto 7/24's row, clobbering a manual 1.
    The detection is a fallback; a manual /did night hcmc value always wins.
    """
    try:
        sys.path.insert(0, str(Path.home() / "i446-monorepo"))
        from lib.neon import cols
        col = cols.maybe_col("0n", "night hcmc") or "P"
    except Exception:
        col = "P"
    md = f"{target_date.month}/{target_date.day}"
    # Daemon only (journaled + semantic ledger): read, keep a manual value,
    # else write the detected minutes as a NUMBER. No raw script behind it
    # (2026-11-29): the daemon queues what Excel cannot take, and a raw write
    # on top of that is a double write the ledger never sees.
    try:
        rd = neon_excel.read("0n", col, date=md)
        if rd.get("error") == "queue_pending":
            # Writes are queued behind a down Excel and the daemon refuses
            # reads: the cell cannot be checked for a manual value.
            return {"write": "SKIPPED: Neon writes are queued, cell not readable; rerun /0t later"}
        if not rd.get("ok") or rd.get("fallback"):
            return {"error": f"night hcmc NOT written: excel-http read failed "
                             f"({rd.get('error') or 'daemon unreachable'})"}
        prev = str(rd.get("value") or "").strip()
        if prev not in ("", "0", "0.0"):
            return {"write": f"SKIPPED: manual value {prev} kept, row={rd.get('row')}"}
        # fallback=False: the client must not write the cell on its own
        # when the daemon is unreachable.
        wr = neon_excel.batch_write("0n", [{"col": col, "value": int(minutes)}],
                                    row=rd.get("row"), src=f"0t night hcmc {target_date.isoformat()}",
                                    fallback=False)
    except Exception as e:  # noqa: BLE001
        return {"error": f"night hcmc NOT written: excel-http call failed ({e})"}
    if wr.get("ok") and not wr.get("fallback"):
        return {"write": f"OK: night hcmc={minutes} row={wr.get('row')}"}
    if neon_excel.is_queued(wr):
        # Recorded by the daemon; it lands when Excel answers.
        return {"write": f"QUEUED: night hcmc={minutes} row={rd.get('row')}"}
    return {"error": f"night hcmc NOT written: excel-http write failed ({wr.get('error')})"}


# ── Sleep dock ───────────────────────────────────────────────────────────────
# 0.25 分 per minute still up past 22:00, capped at 30分/night, charged to hcb
# (0分 col W) on the day the night STARTED (`yesterday`), even for post-midnight
# bedtimes. "Up" ends at bedtime: the start of the contiguous fall-asleep → 睡觉
# chain — an earlier "fall asleep" attempt he got up from (e.g. 21:00 attempt,
# then youtube, then a 22:00 attempt that sticks) does not count.
DOCK_RATE = 0.25            # 分 docked per minute past DOCK_START_HOUR
DOCK_CAP = 30.0             # max 分 docked per night (binds at 2h past 22:00)
DOCK_START_HOUR = 22        # local time, on `yesterday`
DOCK_DESC = "fall asleep"   # Toggl description marking a sleep attempt
DOCK_CHAIN_GAP_MIN = 15     # max untracked gap (min) for chain contiguity
DOCK_COL_0FEN = "W"         # hcb column in 0分
DOCK_SRC = "0t sleep-dock"  # ledger src label; with the date, the idempotency key


# A yesterday entry belongs to the night if it is still going at NIGHT_HOUR,
# not only if it STARTS after it: a 19:45 bedtime (睡觉 19:45-23:59) was
# dropped entirely by the old start>=20:00 rule, under-counting sleep by 4h
# and docking 30分 for a "midnight" bedtime (2026-10-11). Naps end earlier.
NIGHT_HOUR = 20
EARLY_FALL_HOUR = 18


def _entry_end(e: dict, ldt: datetime, now_local: datetime) -> datetime:
    dur = e.get("duration", 0)
    return ldt + timedelta(seconds=dur) if dur > 0 else now_local


def _in_night(start: datetime, end: datetime, yesterday: date, today: date,
              evening_hour: int = NIGHT_HOUR) -> bool:
    """Start-of-night membership: yesterday entries running at/after
    evening_hour, or today entries starting before 14:00."""
    if start.date() == today:
        return start.hour < 14
    if start.date() == yesterday:
        evening = datetime.combine(yesterday, dtime(hour=evening_hour), tzinfo=start.tzinfo)
        return end >= evening
    return False


def compute_sleep_dock(yesterday: date, sleep_date: date) -> dict | None:
    """Bedtime and dock for the night bridging yesterday → sleep_date.

    Bedtime = start of the first 睡觉 entry of the night, walked back through
    contiguous immediately-preceding "fall asleep" entries (gap <= 15 min).
    Mid-night wake-ups and morning naps can't inflate the dock: only entries
    before the night's first 睡觉 start are considered. Returns None when the
    night has no usable entries at all.
    """
    falls: list[tuple[datetime, datetime]] = []
    sleeps: list[datetime] = []
    for e in gather_entries_local(yesterday, sleep_date):
        ldt = entry_local_dt(e)
        if ldt is None:
            continue
        dur = e.get("duration", 0)
        end = ldt + timedelta(seconds=dur) if dur > 0 else ldt
        if e.get("project_id") == SLEEP_PROJECT_ID:
            if _in_night(ldt, end, yesterday, sleep_date):
                sleeps.append(ldt)
        elif (e.get("description") or "").strip().lower() == DOCK_DESC:
            # Any evening attempt; the contiguity walk below decides if it counts.
            if _in_night(ldt, end, yesterday, sleep_date, evening_hour=EARLY_FALL_HOUR):
                falls.append((ldt, end))

    if sleeps:
        bedtime = min(sleeps)
        basis = "睡觉"
        gap = timedelta(minutes=DOCK_CHAIN_GAP_MIN)
        changed = True
        while changed:
            changed = False
            for start, end in sorted(falls, reverse=True):
                if start < bedtime and end >= bedtime - gap:
                    bedtime = start
                    basis = DOCK_DESC
                    changed = True
    elif falls:
        # No 睡觉 tracked (data gap): the last attempt is the best signal.
        bedtime = max(s for s, _ in falls)
        basis = f"{DOCK_DESC} (no 睡觉 entry)"
    else:
        return None

    cutoff = datetime.combine(yesterday, dtime(hour=DOCK_START_HOUR), tzinfo=_local_tz())
    late = max(0, int((bedtime - cutoff).total_seconds() // 60))
    dock = min(late * DOCK_RATE, DOCK_CAP)
    return {"bedtime": bedtime.strftime("%m-%d %H:%M"), "basis": basis,
            "late_minutes": late, "dock": dock}


def _dock_already_logged(yesterday: date) -> bool | None:
    """True if the neon ledger already holds this night's dock, False if not,
    None if the ledger can't be read. The ledger on ix is the authority (the
    daemon writes it); a formula-grep guard would false-positive on manual
    negative adjustments and false-negative if Toggl edits change the value.
    """
    date_str = f"{yesterday.month}/{yesterday.day}"
    cmd = ("grep -h '\"src\": \"" + DOCK_SRC + "\"' "
           "~/vault/g245/neon-ledger/*.jsonl 2>/dev/null; true")
    try:
        res = subprocess.run(["ssh", "ix", cmd],
                             capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    needle = f'"date": "{date_str}"'
    return any(needle in line for line in res.stdout.splitlines())


def write_sleep_dock(dock: float, yesterday: date) -> dict:
    """Append the dock to yesterday's hcb cell, exactly once per night.

    Fail closed: if the ledger can't be checked, do NOT append — a missed dock
    is recoverable (rerun /0t), a double dock is a silent double charge.
    """
    date_str = f"{yesterday.month}/{yesterday.day}"
    seen = _dock_already_logged(yesterday)
    if seen is None:
        return {"error": "ledger unreachable; dock NOT written (fail closed)"}
    if seen:
        return {"write": f"skipped: dock already in ledger for {date_str}"}
    term = f"-{dock:g}"
    # idem: the ledger check above cannot see a dock that is still queued (it
    # is journaled when it lands), so a rerun in between would queue a second
    # one. The daemon drops a second request with the same key.
    res = neon_excel.batch_append("0分", [{"col": DOCK_COL_0FEN, "value": term,
                                          "idem": f"0t-dock:{yesterday.isoformat()}"}],
                                  date=date_str, src=DOCK_SRC)
    if neon_excel.is_queued(res):
        # Recorded by the daemon; it lands when Excel answers.
        return {"write": f"QUEUED: {term} → 0分!{DOCK_COL_0FEN} {date_str}"}
    if not res.get("ok"):
        return {"error": f"append failed: {res}"}
    return {"write": f"{term} → 0分!{DOCK_COL_0FEN} {date_str}",
            "hcb_after": ((res.get("results") or [{}])[0]).get("value")}


def compute_sleep(yesterday: date, today: date) -> int:
    """Last night's sleep, in local tz: 睡觉 minutes from yesterday >=20:00 through today <14:00.

    Evaluated in local time so PDT bedtimes (which Toggl stores as next-day UTC) classify
    correctly. Entries are deduped across both UTC day-buckets."""
    now_local = datetime.now(timezone.utc).astimezone(_local_tz())
    total = 0
    for e in gather_entries_local(yesterday, today):
        if e.get("project_id") != SLEEP_PROJECT_ID:
            continue
        ldt = entry_local_dt(e)
        if ldt is None:
            continue
        if not _in_night(ldt, _entry_end(e, ldt, now_local), yesterday, today):
            continue
        dur = e.get("duration", 0)
        if dur > 0:
            total += dur // 60
        elif dur < 0:
            # Running timer
            total += int((now_local - ldt).total_seconds()) // 60
    return total


def write_sleep(sleep_minutes: int, today: date) -> str:
    """Write sleep minutes to 0₦ column D for today, through the excel-http
    daemon only (journaled + semantic ledger, number stays a number). No raw
    script behind it (2026-11-29): a write Excel cannot take is queued by the
    daemon, which is success here; anything else raises and nothing is written."""
    month = today.month
    day = today.day
    try:
        # fallback=False: the client must not write the cell on its own.
        wr = neon_excel.batch_write("0n", [{"col": "D", "value": int(sleep_minutes)}],
                                    date=f"{month}/{day}", src="0t sleep", fallback=False)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"sleep NOT written: excel-http call failed ({e})")
    if wr.get("ok") and not wr.get("fallback"):
        r0 = (wr.get("results") or [{}])[0]
        return f"OK: sleep={r0.get('value', sleep_minutes)} row={wr.get('row')}"
    if neon_excel.is_queued(wr):
        return f"QUEUED: sleep={sleep_minutes} (recorded by excel-http; lands when Excel answers)"
    raise RuntimeError(f"sleep NOT written: excel-http write failed ({wr.get('error')})")


def refresh_points_cache() -> str:
    """Rebuild the points cache by running the canonical refresher
    (tools/personal-dashboard/refresh-points-cache.sh) on Ix.

    This used to be a second, independent openpyxl build of the cache that
    scp'd its output over Ix's copy. That build only knew the per-domain +
    __block__ keys; refresh_points_cache.py (the one the 30-min relay runs)
    also writes __total__/__hcb_kcal__/__hcbp_hcbc__/__salat__/__hcmp_min__,
    which the Wear OS complications read via neg1n_status.py. So every
    morning /0t overwrote the full cache with the key-poor one and the
    watch's points/hcb/hcmp complications went null until the next relay
    run — and permanently whenever the relay was late (bug 2026-09-19).
    One writer now: the same script, same host, same shape. No Excel save
    first (2026-12-12): writes land in the book, which needs none.
    """
    script = str(Path.home() / "i446-monorepo/tools/personal-dashboard/refresh-points-cache.sh")
    host_file = Path.home() / ".claude" / ".host-name"
    on_ix = host_file.exists() and host_file.read_text().strip() == "ix"
    cmd = ["bash", script] if on_ix else \
        ["ssh", "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", "ix", f"bash {script}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"exit {r.returncode}")
    return r.stdout.strip()


def mark_done() -> dict:
    """Run did-fast.py to mark 0t done in 0₦ + Todoist.

    Skips the did-fast call entirely if 0t is already in today's
    completed-today.json (2026-09-24: dtd now backgrounds this whole script
    right after ITS OWN completion of the 0t card, so this runs SECOND, after
    0t is already closed). did-fast's Todoist close has a same-day
    already-done guard (Step 6, `done_today`), but its 0n write (Step 4) and
    0分 points append (Step 5) run BEFORE that guard and have no equivalent
    check — a second call would re-write 0n (harmless, same value) but
    DOUBLE-APPEND the same points to 0分 (an additive formula append, not a
    set). Checking here, before calling did-fast at all, is the only safe
    idempotency point.
    """
    # did-fast spawns run_0t.sh on Ix right after closing 0t itself, possibly
    # from Straylight, whose completed-today record hasn't reached Ix yet
    # (2026-12-02: closed 06:50:03 on Straylight, re-closed 06:50:09 on Ix, so
    # the recurrence drifted and 12/03's card vanished). The spawner says so.
    if os.environ.get("ZEROT_ALREADY_CLOSED") == "1":
        return {"skipped": "0t closed by the did-fast that spawned this run"}
    if mc.is_duplicate_today("0t"):
        return {"skipped": "0t already completed today (avoided double 0分 append)"}
    # Cross-host signal: closing the recurring task moves its due date past
    # today, which Todoist knows the moment it happens; no Syncthing lag.
    if _todoist_says_done(daytime.today_iso()) is True:
        return {"skipped": "0t already closed in Todoist today (closed on another host)"}
    proc = subprocess.run(
        ["python3", str(DID_FAST), "0t"],
        capture_output=True, text=True, timeout=90,
        # did-fast spawns run_0t.sh after a 0t close; not from inside 0t.
        env={**os.environ, "DIDFAST_FROM_0T": "1"},
    )
    if proc.returncode == 0:
        return json.loads(proc.stdout)
    return {"error": proc.stderr.strip()}


def _todoist_says_done(today: str) -> bool | None:
    """0t_done_today.todoist_says_done; None (can't tell) if it won't load."""
    try:
        spec = importlib.util.spec_from_file_location(
            "zerot_done_today", Path(__file__).with_name("0t_done_today.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        import contextlib  # its log lines must not corrupt our JSON stdout
        with contextlib.redirect_stdout(sys.stderr):
            return mod.todoist_says_done(today)
    except Exception:  # noqa: BLE001
        return None


STREAK_PATH = Path.home() / "vault/g245/neon-ledger/strict-streak.json"


def ledger_streak(day: date) -> dict:
    """Summarize strict-streak.json for `day`: streak/target, pass|fail|pending,
    and one line per cause (e.g. "R i9: +180 in Excel formula, never journaled")."""
    try:
        st = json.loads(STREAK_PATH.read_text())
    except Exception as e:
        return {"error": f"no streak file ({e})"}
    r = st.get("days", {}).get(day.isoformat())
    out = {"streak": st.get("streak", 0), "target": st.get("target", 5)}
    if r is None:
        out["yesterday"] = "pending (Ix 04:05 job hasn't written it, or vault not synced)"
        return out
    out["yesterday"] = "pass" if r.get("pass") else ("incomplete" if not r.get("complete") else "fail")
    out["misses"] = [f"{m['col']} {m.get('field') or ''}: {w}"
                     for m in r.get("misses", []) for w in m.get("why", [])]
    return out


# Distinct from 1 (real failure, Fallback): for these the skill never runs the Fallback.
USAGE_EXIT = 2             # bad date or failed override: nothing was done
CHECKSUM_MISS_EXIT = 3     # a hole over 5m; everything else finished
CHECKSUM_WARN_EXIT = 4     # a task over 150m waiting for JM's override; everything else finished


def _checksum_mod():
    spec = importlib.util.spec_from_file_location(
        "time_checksum", Path(__file__).resolve().parent / "time_checksum.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def time_checksum(day: date, interactive: bool, ok_long: bool = False) -> dict | str:
    """Toggl checksum for `day`. A checksum that can't run is reported and never
    fails the run, like the media audit; only a hole or open warning raises an
    exit code."""
    try:
        return _checksum_mod().run(day, _local_tz(), interactive=interactive, ok_long=ok_long)
    except Exception as e:  # noqa: BLE001
        return f"FAILED: {e}"


def print_checksum(report: dict | str) -> None:
    """The readable block, on stderr after the JSON. A render bug must not turn
    a finished run into exit 1 and send the skill to the manual Fallback."""
    try:
        text = _checksum_mod().render(report)
    except Exception as e:  # noqa: BLE001
        text = f"Time checksum couldn't render ({e}); see time_checksum in the JSON"
    sys.stdout.flush()
    print(text, file=sys.stderr)


def checksum_exit(report: dict | str) -> int:
    if not isinstance(report, dict):
        return 0
    if report.get("ok") is False:
        return CHECKSUM_MISS_EXIT
    return CHECKSUM_WARN_EXIT if report.get("needs_override") else 0


def usage_exit(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(USAGE_EXIT)


def parse_args(argv: list[str], local_today: date) -> tuple[date | None, bool, bool, bool]:
    """(day or None for yesterday, check_only, session, past). --session is
    passed only by the /0t skill: dtd, cron and run_0t.sh stay exit 0, where a
    nonzero exit escalates to `claude -p` with 0t already done."""
    # --ok-long implies check-only: it must never fall into the full run.
    check_only, session = "--check" in argv or "--ok-long" in argv, "--session" in argv
    args = [a for a in argv if a not in ("--check", "--session", "--ok-long")]
    if not args:
        return None, check_only, session, False
    try:
        day = date.fromisoformat(args[0])
    except ValueError:
        usage_exit(f"{args[0]!r} isn't a date; use YYYY-MM-DD")
    # daytime, not date.today(): the same clock mark_done's guard uses
    if day >= local_today:
        usage_exit(f"{day} isn't over yet; /0t closes out a finished day")
    return day, check_only, session, day < local_today - timedelta(days=1)


def day_entries(day: date) -> list[dict]:
    """Finished Toggl entries that started on local `day`."""
    out = []
    for e in gather_entries_local(day):
        ldt = entry_local_dt(e)
        if ldt and ldt.date() == day and (e.get("duration") or 0) > 0:
            out.append(e)
    return out


def kid_time_sweep(last: date, days: int, dry: bool = False) -> dict:
    """kid_time.run for `last` and the days before it, oldest first. A late
    backfill (/-1l, /2n fill) lands on the next morning's run."""
    out = {}
    for back in range(days - 1, -1, -1):
        d = last - timedelta(days=back)
        try:
            out[d.isoformat()] = kid_time_mod.run(d, day_entries(d), dry=dry)
        except Exception as e:   # noqa: BLE001
            out[d.isoformat()] = {"error": str(e)}
    return out


def _sweep_args(argv: list[str], flag: str, local_today: date) -> tuple[date, int, bool]:
    """[YYYY-MM-DD] [--days N] [--dry-run] after `flag`: (last day, days, dry)."""
    dry = "--dry-run" in argv
    days, rest, it = 1, [], iter(a for a in argv if a not in (flag, "--dry-run"))
    for a in it:
        if a == "--days":
            try:
                days = int(next(it))
            except (StopIteration, ValueError):
                usage_exit("--days needs a number")
        else:
            rest.append(a)
    last = local_today - timedelta(days=1)
    if rest:
        try:
            last = date.fromisoformat(rest[0])
        except ValueError:
            usage_exit(f"{rest[0]!r} isn't a date; use YYYY-MM-DD")
        if last >= local_today:
            usage_exit(f"{last} isn't over yet")
    if not 1 <= days <= 60:
        usage_exit("--days must be 1..60")
    return last, days, dry


def run_kid_time(argv: list[str], local_today: date) -> None:
    """--kid-time [YYYY-MM-DD] [--days N] [--dry-run]: the reconcile alone, for
    a rerun after tagging an entry or a backfill of older days."""
    last, days, dry = _sweep_args(argv, "--kid-time", local_today)
    out = kid_time_sweep(last, days, dry=dry)
    print(json.dumps({"kid_time": out}, ensure_ascii=False, indent=2))
    if any("error" in v for v in out.values()):
        sys.exit(1)


def weekly_time_sweep(last: date, days: int, dry: bool = False, only=None) -> dict:
    """weekly_time.run over every week `last` and the days before it touch."""
    try:
        # Seed TOGGL_API_KEY first: run() imports mcp.toggl_server.config,
        # which freezes the key at import, before its first live fetch.
        _toggl_api()
        return weekly_time_mod.run(last, days, day_entries, dry=dry, only=only)
    except Exception as e:   # noqa: BLE001
        return {"error": str(e)}


def _has_error(tree) -> bool:
    if isinstance(tree, dict):
        return "error" in tree or any(_has_error(v) for v in tree.values())
    return False


def run_weekly_time(argv: list[str], local_today: date) -> None:
    """--weekly-time [YYYY-MM-DD] [--days N] [--dry-run]: the 1n+ week-cell
    backstop alone."""
    # --companions [--today]: the companion habits alone (s+hcbp), which only
    # count logged entries and so may run on a day still in progress (/-1l).
    only = None
    if "--companions" in argv:
        only = {h["header"] for h in weekly_time_mod.HABITS if h.get("companion")}
        argv = [a for a in argv if a != "--companions"]
    today = "--today" in argv
    argv = [a for a in argv if a != "--today"]
    if today and not only:
        usage_exit("--today needs --companions: the other habits wait for the day to close")
    if today:
        # No positional date with --today: _sweep_args would refuse an unfinished day.
        _, days, dry = _sweep_args([a for a in argv if a.startswith("--") or a.isdigit()],
                                   "--weekly-time", local_today)
        last = local_today
    else:
        last, days, dry = _sweep_args(argv, "--weekly-time", local_today)
    out = weekly_time_sweep(last, days, dry=dry, only=only)
    print(json.dumps({"weekly_time": out}, ensure_ascii=False, indent=2))
    if _has_error(out):
        sys.exit(1)


def release_claim() -> str | None:
    """Stop the dtd claim the /0t prompt took. No session (Ix cron) = no claim."""
    if not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return None
    try:
        r = subprocess.run(["python3", str(DID_FAST.parent / "agent_claims.py"), "release"],
                           capture_output=True, text=True, timeout=15)
        return (r.stdout or r.stderr).strip() or "released"
    except Exception as e:
        return f"ERROR: {e}"


def run_check_only(day: date, past: bool, ok_long: bool = False) -> None:
    """Checksum and nothing else: safe to rerun after filling gaps. An explicit
    older date lands here because the full run is only right for last night:
    it would mark TODAY's 0t, and the sleep dock would hit a night that was
    never docked."""
    output: dict = {"yesterday": day.isoformat(), "mode": "check"}
    if past:
        output["note"] = (f"read-only: sleep, dock and 0t untouched; /0n 0t {day.isoformat()} "
                          "credits that day")
    report = output["time_checksum"] = time_checksum(day, interactive=True, ok_long=ok_long)
    claim = release_claim()
    if claim:
        output["claim"] = claim
    print(json.dumps(output, ensure_ascii=False, indent=2))
    print_checksum(report)
    if ok_long and isinstance(report, str):
        sys.exit(USAGE_EXIT)
    code = checksum_exit(report)
    if code:
        sys.exit(code)


def run_sleep_dock(argv: list[str]) -> None:
    """`--sleep-dock YYYY-MM-DD` (the wake date): rewrite that night's sleep
    minutes (0n!D, a set) and write its dock, once the watch's sleep has
    synced. Called by lib/sleep_sync.py when /0t had deferred the dock."""
    wake = date.fromisoformat(argv[argv.index("--sleep-dock") + 1])
    yesterday = wake - timedelta(days=1)
    out = {"sleep_date": wake.isoformat()}
    mins = compute_sleep(yesterday, wake)
    out["sleep_write"] = write_sleep(mins, wake)
    info = compute_sleep_dock(yesterday, wake)
    if info is None:
        out["sleep_dock"] = "no sleep entries found; nothing docked"
    elif info["dock"] <= 0:
        out["sleep_dock"] = {**info, "write": "none (in bed by 22:00)"}
    else:
        out["sleep_dock"] = {**info, **write_sleep_dock(info["dock"], yesterday)}
    print(json.dumps(out, ensure_ascii=False, default=str))
    if isinstance(out["sleep_dock"], dict) and "error" in out["sleep_dock"]:
        sys.exit(1)


def main():
    today = date.today()

    if "--kid-time" in sys.argv[1:]:
        run_kid_time(sys.argv[1:], daytime.today())
        return
    if "--weekly-time" in sys.argv[1:]:
        run_weekly_time(sys.argv[1:], daytime.today())
        return
    if "--sleep-dock" in sys.argv[1:]:
        run_sleep_dock(sys.argv[1:])
        return

    # Optional date arg; --check = checksum only; --session = the /0t skill
    day, check_only, session, past = parse_args(sys.argv[1:], daytime.today())
    ok_long = "--ok-long" in sys.argv[1:]
    if ok_long and day is None:
        usage_exit("--ok-long needs the date it overrides, so it can't land on the wrong day")
    yesterday = day or today - timedelta(days=1)
    if check_only or past:
        run_check_only(yesterday, past, ok_long)
        return

    # "sleep_date" = the day the sleep is recorded under (morning after yesterday)
    sleep_date = yesterday + timedelta(days=1)
    output = {"yesterday": yesterday.isoformat(), "today": today.isoformat(),
              "sleep_date": sleep_date.isoformat()}

    # 1. Compute sleep (bridge yesterday evening → next morning)
    sleep = compute_sleep(yesterday, sleep_date)
    output["sleep_minutes"] = sleep
    output["sleep_display"] = f"{sleep // 60}h {sleep % 60}m"

    # 2. Write sleep to 0₦ (target row = sleep_date, not necessarily today)
    failed = False
    try:
        sleep_result = write_sleep(sleep, sleep_date)
        output["sleep_write"] = sleep_result
    except RuntimeError as e:
        output["sleep_write"] = f"FAILED: {e}"
        failed = True

    # 3. Value-tag minutes are credited at timer stop (tag_credits.py), not here.
    output["tags"] = "credited at timer stop (tag_credits.py)"

    # 4. Detect hcmc right before sleep → /did night hcmc
    night_hcmc = detect_night_hcmc(yesterday)
    if night_hcmc and night_hcmc > 0:
        # The detected entry happened on `yesterday` evening — record it there,
        # never on today's row (backfill clobber, 2026-07-24).
        nhcmc_result = mark_night_hcmc(night_hcmc, yesterday)
        output["night_hcmc"] = {"minutes": night_hcmc, "did": nhcmc_result}
        if "error" in nhcmc_result:
            failed = True
    else:
        output["night_hcmc"] = "none"

    # 4b. Sleep dock: -0.25分/min past 22:00 (cap 30) → yesterday's hcb (0分 W).
    # Must run before step 6 so the refreshed points cache reflects the dock.
    # The dock is written once and never revised, so while the watch's night
    # has not synced yet it waits: sleep_sync runs `--sleep-dock` (sleep
    # minutes + dock) when the night lands (2026-12-09).
    if sleep_sync.expected_but_missing(sleep_date):
        sleep_sync.dock_marker(sleep_date).parent.mkdir(parents=True, exist_ok=True)
        sleep_sync.dock_marker(sleep_date).write_text(datetime.now().isoformat())
        output["sleep_dock"] = "deferred: waiting for the watch's sleep (sleep sync runs it)"
        dock_info = False
    else:
        dock_info = None
    try:
        if dock_info is not False:
            dock_info = compute_sleep_dock(yesterday, sleep_date)
        if dock_info is False:
            pass
        elif dock_info is None:
            output["sleep_dock"] = "no sleep entries found; nothing docked"
        elif dock_info["dock"] <= 0:
            output["sleep_dock"] = {**dock_info, "write": "none (in bed by 22:00)"}
        else:
            wr = write_sleep_dock(dock_info["dock"], yesterday)
            output["sleep_dock"] = {**dock_info, **wr}
            if "error" in wr:
                failed = True
    except Exception as e:
        output["sleep_dock"] = f"FAILED: {e}"
        failed = True

    # 4c. Media audit: passive trackers vs Toggl media time for yesterday.
    # Informational — a flagged gap is surfaced, never written to Neon.
    try:
        audit = media_audit_mod.media_audit(
            yesterday, gather_entries_local(yesterday, sleep_date), entry_local_dt)
        output["media_audit"] = audit
    except Exception as e:
        output["media_audit"] = f"FAILED: {e}"

    # 4e. Kid-time columns from Toggl (xk20/xk22/xk26/xk88): entries no client
    # logged, e.g. backfilled ones. Before step 6 so the points cache sees it.
    kt = kid_time_sweep(yesterday, kid_time_mod.SWEEP_DAYS)
    output["kid_time"] = kt
    if any("error" in v for v in kt.values()):
        failed = True

    # 4f. Weekly per-minute 1n+ cells (s897/family/relax/业写): a backstop for
    # what janus / did-fast missed. After 4e, so entries kid_time paid are
    # already in entry_points and count as logged here.
    wt = weekly_time_sweep(yesterday, kid_time_mod.SWEEP_DAYS)
    output["weekly_time"] = wt
    if _has_error(wt):
        failed = True

    # 4d. Neon ledger cutover gate (2026-10-30): yesterday's strict check —
    # does the ledger ALONE reproduce Excel's 0分 row — plus the pass streak.
    # Written nightly on Ix (bin/run_neon_rules_diff.sh, 04:05) and synced via
    # the vault. Informational; reported every morning until a 5-day streak.
    output["ledger_streak"] = ledger_streak(yesterday)

    # 5. Mark 0t done (0₦ + Todoist + stop timer)
    did_result = mark_done()
    output["did"] = did_result
    if "error" in did_result:
        failed = True

    # 5b. Refresh the dtd task cache so 0t drops off the list. mark_done() records
    # 0t in completed-today, but dtd's auto-reload watcher only fires on a cache
    # mtime change — without this, an open dtd keeps showing 0t until the user
    # interacts (regression 2026-06-30). Foreground so it actually completes.
    try:
        subprocess.run(["python3", str(DID_FAST), "--refresh-cache"],
                       capture_output=True, text=True, timeout=45)
        output["dtd_cache"] = "refreshed"
    except Exception as e:
        output["dtd_cache"] = f"ERROR: {e}"

    # 5c. Release the dtd claim /0t took via the claim hook (agent_claims
    # SKILL_CLAIMS): the card is closed, so the 😈 spinner should stop now,
    # not at session end. Only when 0t actually got marked done; no session
    # (Ix cron) = no claim to release.
    if "error" not in did_result:
        claim = release_claim()
        if claim:
            output["claim"] = claim

    # 5d. Toggl checksum. After mark_done on purpose: the calendar and Toggl
    # reads have no hard timeout, and a hang here must not leave 0t unmarked.
    output["time_checksum"] = time_checksum(yesterday, interactive=session)

    # 6. Refresh dashboard points cache
    try:
        days = refresh_points_cache()
        output["dashboard"] = f"points cache refreshed ({days})"
    except Exception as e:
        output["dashboard"] = f"ERROR: {e}"

    print(json.dumps(output, ensure_ascii=False, indent=2))
    if session:
        print_checksum(output["time_checksum"])
    if failed:
        sys.exit(1)
    code = checksum_exit(output["time_checksum"])
    if session and code:
        sys.exit(code)


if __name__ == "__main__":
    main()
