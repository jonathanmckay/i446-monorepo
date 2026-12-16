#!/usr/bin/env python3
"""Append habit/task names to ~/.local/state/jm/completed-today.json with guards.

Usage:
    python3 mark-completed.py <name> [<name2> ...]
    python3 mark-completed.py --check <name>      # exit 0 if dup found, 1 otherwise

Guards:
    - Atomic write via .tmp + os.replace
    - Case-insensitive + whitespace-stripped dedup (order preserved)
    - Date gate: if stored date < today, names reset to [] before append
    - Locked with fcntl to block concurrent writers on macOS/Linux

Duplicate-check (--check mode):
    Used by /did Step 6 (variable task) to detect same-day duplicate posthocs.
    Normalizes input (lowercase, strip [N]/(N)/{N}, strip punctuation) and
    compares against the today-bucket of completed-today.json. Prints "dup"
    with the matched name on stdout and exits 0 if a duplicate is detected;
    prints "no-dup" and exits 1 if the normalized key is fresh.

Exit: prints resulting unique count to stdout, returns 0 on success.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

import sys as _sys; _sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib")); import state_paths as _sp
import daytime  # noqa: E402  shared "now"/"today" resolution — see lib/daytime.py
COMPLETED = _sp.COMPLETED_TODAY

# Annotation + punctuation strip for duplicate-detection key (Step 6 posthoc guard).
# Keep in sync with the tokenize() rules in test_did_routing.py so both use the
# same normalization.
_ANNOT_RE = re.compile(r"\s*[\[\(\{][^\]\)\}]*[\]\)\}]")


def _normalize(name: str) -> str:
    return name.strip().lower()


# A 分 log ("+15 @i9 ibx i9") is recorded under this prefix so its note can
# never equal a card's name. Every "is this card done" reader compares names
# for equality, and on 2026-12-15 a +15 bonus riding the running "ibx i9"
# timer hid the ibx i9 habit card in dtd for the day.
POINTS_LOG_PREFIX = "分 "


def points_log_key(name: str) -> str:
    """The completed-today name for a 分 log with note `name`; "" for no note."""
    k = _normalize(name)
    return POINTS_LOG_PREFIX + k if k else ""


def _dup_key(name: str) -> str:
    """Normalization used for same-day posthoc duplicate detection.

    Lowercase, strip [N]/(N)/{N} annotations, collapse internal whitespace.
    Posthoc content like `talk with richard [20]` normalizes to
    `talk with richard` and compares equal regardless of surrounding
    annotation churn.
    """
    s = name.lower().strip()
    s = _ANNOT_RE.sub("", s)
    # Collapse multiple spaces but keep words/punctuation intact — we want
    # "talk with richard" and "talk  with richard" to match.
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _dedup_preserve_order(names: list[str]) -> list[str]:
    """Remove duplicates (case-insensitive, whitespace-trimmed), preserve first occurrence."""
    seen: set[str] = set()
    out: list[str] = []
    for n in names:
        k = _normalize(n)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(n)
    return out


def _load(path: Path) -> dict:
    if not path.exists():
        return {"date": "", "names": []}
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {"date": "", "names": []}
    if not isinstance(data, dict):
        return {"date": "", "names": []}
    data.setdefault("date", "")
    names = data.get("names", [])
    if not isinstance(names, list):
        names = []
    data["names"] = [str(n) for n in names]
    return data


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def append_names(new_names: list[str], *, today: str | None = None,
                 path: Path | None = None, points: dict | None = None,
                 ids: dict | None = None,
                 points_add: dict | None = None) -> dict:
    """Append names to completed-today.json with dedup + date gate.

    Returns the resulting dict (unwritten if path is a stub, written if path is real).
    Uses flock on the file to serialize concurrent writers.

    `points` is an optional dict mapping name -> int (分 value). Merged into
    the "points" key in the JSON so enrichment scripts can sum per-block 分.

    `ids` is an optional dict mapping name -> Todoist task id. Merged into the
    "ids" key so dtd can hide a completed task by its id, not just its name — a
    completed task then never suppresses a *different* still-open task that
    shares the same annotation-stripped name (regression 2026-06-26: completing
    `stats [10]` hid an unrelated open `stats`).

    `points_add` maps name -> 分 that ADD to what the name already holds
    (分 logs: two "+15" with the same note are 30, not 15).

    `path` resolves to the module-level `COMPLETED` constant at call time when
    omitted. Re-reading it via the module means tests can monkey-patch
    `mc.COMPLETED` and have both CLI and library paths honor the override.
    """
    today = today or daytime.today_iso()
    if path is None:
        path = COMPLETED
    path.parent.mkdir(parents=True, exist_ok=True)

    # Open with O_CREAT so we can lock even if the file doesn't exist yet.
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = _load(path)

        # Date gate: only a genuinely NEWER date resets names — a stored date
        # that is equal-or-newer than `today` is kept as-is. ISO YYYY-MM-DD
        # strings compare lexicographically the same as chronologically, so
        # plain string `>` is a correct forward-only check without needing a
        # real date parse. This used to be `!=`, which wiped the day's
        # completions on ANY mismatch, including a date moving BACKWARD
        # (an OS TZ correction, an International Date Line crossing, or the
        # two-machine clock disagreement absorb_remote() below also has to
        # tolerate) — during travel this fired routinely and silently
        # re-opened already-completed habits for re-completion, double-
        # crediting Neon points. A day only truly ends when `today` moves
        # strictly past what's stored.
        if today > data.get("date", ""):
            data = {"date": today, "names": [], "points": {}, "ids": {},
                    "done_at": {}, "undone": {}}

        # Ensure points/timestamps/ids dicts exist (backwards compat)
        if "points" not in data:
            data["points"] = {}
        if "timestamps" not in data:
            data["timestamps"] = {}
        if "ids" not in data:
            data["ids"] = {}

        # Dedup existing names first (self-heal any pre-existing dupes).
        data["names"] = _dedup_preserve_order(data["names"])

        now_hhmm = daytime.local_now().strftime("%H:%M")
        existing_keys = {_normalize(n) for n in data["names"]}
        for raw in new_names:
            k = _normalize(raw)
            if not k or k in existing_keys:
                continue
            existing_keys.add(k)
            data["names"].append(k)  # store lowercased/normalized form
            data["timestamps"][k] = now_hhmm  # record completion time
            # Cross-host last-writer-wins vs undo (see _merge_remote).
            data.setdefault("done_at", {})[_dup_key(k)] = time.time()

        # Merge points
        if points:
            for name, pts in points.items():
                k = _normalize(name)
                if k and pts:
                    data["points"][k] = pts

        if points_add:
            for name, pts in points_add.items():
                k = _normalize(name)
                if k and pts:
                    data["points"][k] = (data["points"].get(k) or 0) + pts

        # Merge name -> Todoist id map (id-based dtd hide)
        if ids:
            for name, tid in ids.items():
                k = _normalize(name)
                if k and tid:
                    data["ids"][k] = str(tid)

        _atomic_write(path, data)
        # Cross-machine mirror (2026-07-30): completed-today is machine-local,
        # so a completion recorded on ix (janus-mobile swipe → did-fast) never
        # hid the card in Straylight's dtd until the ~3min cache daemon
        # re-pulled Todoist. Mirror this host's record to a per-host file in
        # the synced vault (single WRITER per file — never write another
        # host's; Syncthing last-writer-wins clobbers are this week's lesson).
        # dtd's watcher absorbs remote hosts' files via absorb_remote().
        # Real COMPLETED path only, so tests with tmp paths stay isolated.
        if path == COMPLETED:
            _mirror_to_vault(data)
        return data
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def remove_names(names: list[str], *, path: Path | None = None) -> dict:
    """Remove names from completed-today.json (ctrl-z undo path).

    Removal is keyed on `_dup_key` (lowercase + annotation-strip) so an undo
    of `buy plants [20]` clears the stored `buy plants` entry. Also clears the
    matching `points`, `timestamps`, and `ids` keys. Locked with flock like
    append_names. Returns the resulting dict.
    """
    if path is None:
        path = COMPLETED
    if not path.exists():
        return {"date": "", "names": []}

    remove_keys = {_dup_key(n) for n in names if _dup_key(n)}

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = _load(path)
        kept = [n for n in data["names"] if _dup_key(n) not in remove_keys]
        data["names"] = kept
        for bucket in ("points", "timestamps", "ids"):
            if isinstance(data.get(bucket), dict):
                data[bucket] = {k: v for k, v in data[bucket].items()
                                if _dup_key(k) not in remove_keys}
        # Tombstone the undo and mirror it (2026-10-08). Without this the
        # other host's mirror still listed the name and absorb_remote put it
        # right back: an undo on one machine silently reverted itself.
        und = data.setdefault("undone", {})
        now = time.time()
        for k in remove_keys:
            und[k] = now
        _atomic_write(path, data)
        if path == COMPLETED:
            _mirror_to_vault(data)
        return data
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def is_duplicate_today(name: str, *, today: str | None = None, path: Path | None = None) -> str | None:
    """Check whether `name` is already recorded in today's completed-today bucket.

    Used by /did Step 6 (variable task, no Todoist match) BEFORE creating a new
    posthoc, to prevent duplicate posthocs when the same /did is invoked twice
    in one day (accidentally, from multiple TUIs, or after user forgot). The
    comparison uses `_dup_key` (annotation + punctuation strip) so that
    `talk with richard [20]` matches `talk with richard` already stored.

    Returns the matched stored name on duplicate, None otherwise. Date-gated:
    entries stored under a date OLDER than today are treated as absent (a new
    day clears the dup-set) — but a stored date that is equal-or-newer than
    `today` still applies (matches append_names' forward-only gate below;
    see its comment for why this can't be a plain equality check).
    """
    today = today or daytime.today_iso()
    if path is None:
        path = COMPLETED
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict) or today > data.get("date", ""):
        return None
    stored = data.get("names", [])
    if not isinstance(stored, list):
        return None
    key = _dup_key(name)
    if not key:
        return None
    for existing in stored:
        if _dup_key(str(existing)) == key:
            return str(existing)
    return None


# JM_COMPLETED_MIRROR_DIR: test isolation hook (tools/did/conftest.py). A test
# that monkeypatches COMPLETED to a fake file but leaves the mirror dir real
# pushes its fake ids into the synced vault, and Ix absorbs them into the live
# completed-today.json (2026-10-19: "-1g": "r2" from test_did_refresh_keep_old).
MIRROR_DIR = Path(os.environ.get("JM_COMPLETED_MIRROR_DIR") or (Path.home() / "vault" / "z_ibx"))
# Fast copy of Ix's mirrors, pulled over ssh every ~2s by agent-claims-pull.sh
# on hosts Ix cannot reach (2026-11-15: /fin on Ix closed 1g, Straylight's dtd
# showed it for 66s until Syncthing delivered the mirror). Outside the vault so
# Syncthing never sees it. A test that redirects the mirror dir without naming
# a fast dir gets none, so it cannot read the live one.
_fast_env = os.environ.get("JM_COMPLETED_FAST_DIR")
FAST_DIR = (Path(_fast_env) if _fast_env
            else None if os.environ.get("JM_COMPLETED_MIRROR_DIR")
            else Path.home() / ".local" / "state" / "jm" / "remote-done")


def _remote_mirror_files() -> list:
    """Other hosts' completed-today mirrors: the Syncthing copies, then the
    fast-pulled ones. _merge_remote takes the max per key, so reading the same
    host's record twice (or an older copy) is harmless."""
    own = _mirror_path().name
    files = sorted(MIRROR_DIR.glob("completed-today-*.json"))
    if FAST_DIR is not None:
        files += sorted(FAST_DIR.glob("*/completed-today-*.json"))
    return [p for p in files if p.name != own and ".sync-conflict-" not in p.name]


def _host_slug() -> str:
    import socket
    return re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower()).strip("-")[:24]


def _mirror_path() -> Path:
    return MIRROR_DIR / f"completed-today-{_host_slug()}.json"


def _mirror_to_vault(data: dict) -> None:
    """Best-effort write of this host's completed-today record to the synced
    vault. Never raises — a sync mirror must not fail the completion."""
    try:
        MIRROR_DIR.mkdir(parents=True, exist_ok=True)
        _atomic_write(_mirror_path(), data)
    except Exception:
        pass


def _merge_remote(data: dict, remote: dict) -> int:
    """Fold one remote host's record into `data` in place, last-writer-wins
    per task between completion (done_at) and undo (undone) times. Legacy
    entries without a done_at count as done at time 0, so any undo beats
    them. Returns the net change in completed names (+absorbed, -undone)."""
    l_done = data.setdefault("done_at", {})
    l_und = data.setdefault("undone", {})
    for k, t in (remote.get("undone") or {}).items():
        if isinstance(t, (int, float)) and t > l_und.get(k, 0):
            l_und[k] = t
    r_done = remote.get("done_at") or {}
    for k, t in r_done.items():
        if isinstance(t, (int, float)) and t > l_done.get(k, 0):
            l_done[k] = t
    before = len(data["names"])
    have = {_dup_key(n) for n in data["names"]}
    for n in remote.get("names", []):
        k = _dup_key(n)
        if not k or k in have or l_done.get(k, 0) <= l_und.get(k, -1):
            continue
        have.add(k)
        data["names"].append(_normalize(n))
        for bucket in ("points", "timestamps", "ids"):
            src = remote.get(bucket) or {}
            for rk, rv in src.items():
                if _dup_key(rk) == k and rv:
                    data.setdefault(bucket, {})[rk] = rv
    dead = {k for k in have if l_und.get(k, -1) >= l_done.get(k, 0)}
    if dead:
        data["names"] = [n for n in data["names"] if _dup_key(n) not in dead]
        for bucket in ("points", "timestamps", "ids"):
            if isinstance(data.get(bucket), dict):
                data[bucket] = {k: v for k, v in data[bucket].items()
                                if _dup_key(k) not in dead}
    return len(data["names"]) - before


def absorb_remote(today: str | None = None) -> int:
    """Merge OTHER hosts' synced completed-today-*.json into the local file.

    Returns the net change in completed names. Date-gated: a remote file
    dated strictly OLDER than this machine's `today` is ignored — but a
    remote date that is equal-or-newer still merges (see append_names'
    forward-only gate comment). Two travel machines routinely disagree on
    the calendar date for hours at a time (Ix stays home, Straylight follows
    local time); a plain equality check silently dropped every legitimate
    cross-machine completion for that whole window. Called by dtd's watcher
    when a remote mirror's mtime advances (a completion on another machine
    just synced in). Undos travel too (2026-10-08): see _merge_remote.
    """
    today = today or daytime.today_iso()
    remotes = []
    for p in _remote_mirror_files():
        try:
            with open(p, encoding="utf-8") as f:
                remote = json.load(f)
        except Exception:
            continue
        if isinstance(remote, dict) and today <= remote.get("date", ""):
            remotes.append(remote)
    if not remotes:
        return 0
    COMPLETED.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(COMPLETED, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = _load(COMPLETED)
        if today > data.get("date", ""):
            data = {"date": today, "names": [], "points": {}, "ids": {},
                    "done_at": {}, "undone": {}}
        snapshot = json.dumps(data, sort_keys=True)
        net = sum(_merge_remote(data, r) for r in remotes)
        if json.dumps(data, sort_keys=True) != snapshot:
            _atomic_write(COMPLETED, data)
            _mirror_to_vault(data)
        return net
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "--absorb-remote":
        n = absorb_remote()
        print(f"absorbed={n}")
        return 0
    if len(argv) >= 2 and argv[1] == "--check":
        if len(argv) < 3:
            print("usage: mark-completed.py --check <name>", file=sys.stderr)
            return 2
        name = " ".join(argv[2:])
        hit = is_duplicate_today(name)
        if hit is not None:
            print(f"dup\t{hit}")
            return 0
        print("no-dup")
        return 1
    if len(argv) >= 2 and argv[1] == "--remove":
        if len(argv) < 3:
            print("usage: mark-completed.py --remove <name> [<name2> ...]", file=sys.stderr)
            return 2
        result = remove_names(argv[2:])
        print(f"date={result['date']} count={len(result['names'])}")
        return 0
    if len(argv) < 2:
        print("usage: mark-completed.py <name> [<name2> ...]", file=sys.stderr)
        return 2
    result = append_names(argv[1:])
    print(f"date={result['date']} count={len(result['names'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
