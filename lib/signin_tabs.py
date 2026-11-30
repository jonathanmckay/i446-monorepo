"""signin_tabs — keep unattended tools to at most ONE pending sign-in tab.

Why (2026-11-29, fw card): on ix nobody sits at the screen, so every OAuth
flow a tool starts leaves a sign-in tab in Chrome that nobody finishes. 11 of
them (6 Google from workspace-mcp, 3 Microsoft from hand-run `agency copilot`,
1 claude.ai) held ~6.5 GB of Chrome's 7.5 GB footprint and pushed swap to 95%.

A guard asks two things before a tool opens a tab:
  * is one of OUR sign-in tabs already open in Chrome/Safari (osascript scan)?
  * when did we last open one (marker file)? The scan can be UNKNOWN: under
    launchd or cron, macOS may deny Apple Events, so the marker is the fallback.

`decide()` turns those into REFUSE (a fresh tab is waiting: raise, don't open
another), REPLACE (our tab is older than the flow's state lifetime and can no
longer be completed: close it, then open one new tab) or OPEN.

tools/ibx/agency_mcp.py has the Microsoft-only predecessor of this guard; it
is left as is.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

UNKNOWN = "unknown"           # scan couldn't ask the browser
OPEN, REFUSE, REPLACE = "open", "refuse", "replace"
STATE_DIR = Path.home() / ".local" / "state" / "jm"

_SCAN = '''tell application "%s"
    set out to ""
    repeat with w in windows
        repeat with t in tabs of w
            set u to URL of t
            if %s then set out to out & u & linefeed
        end repeat
    end repeat
    return out
end tell'''

_CLOSE = '''tell application "%s"
    set n to 0
    repeat with w in windows
        repeat with i from (count of tabs of w) to 1 by -1
            set u to URL of tab i of w
            if %s then
                close tab i of w
                set n to n + 1
            end if
        end repeat
    end repeat
    return n
end tell'''

APPS = ("Google Chrome", "Safari")


def _condition(needles: list[str]) -> str:
    """AppleScript test: URL contains every needle (each needle a str, or a
    tuple meaning any-of)."""
    parts = []
    for n in needles:
        alts = n if isinstance(n, tuple) else (n,)
        parts.append("(" + " or ".join(f'u contains "{a}"' for a in alts) + ")")
    return " and ".join(parts)


def _running(app: str) -> bool:
    try:
        return subprocess.run(["pgrep", "-x", app], capture_output=True,
                              timeout=5).returncode == 0
    except Exception:
        return False


def _osascript(script: str) -> str | None:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True,
                           text=True, timeout=10)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def scan(needles: list[str], apps=APPS) -> list[str] | str:
    """Open tab URLs matching needles, or UNKNOWN if a running browser
    couldn't be asked. Browsers that aren't running are skipped (`tell
    application` would launch them)."""
    found, unknown = [], False
    for app in apps:
        if not _running(app):
            continue
        out = _osascript(_SCAN % (app, _condition(needles)))
        if out is None:
            unknown = True
            continue
        found += [l.strip() for l in out.splitlines() if l.strip()]
    if found:
        return found
    return UNKNOWN if unknown else []


def close(needles: list[str], apps=APPS) -> int:
    n = 0
    for app in apps:
        if _running(app):
            out = _osascript(_CLOSE % (app, _condition(needles)))
            n += int(out.strip() or 0) if out and out.strip().isdigit() else 0
    return n


def _marker(name: str) -> Path:
    return STATE_DIR / f"signin-pending-{name}.json"


def mark(name: str, **info) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _marker(name).write_text(json.dumps({"at": time.time(), **info}))
    except OSError:
        pass


def marked_at(name: str) -> float | None:
    try:
        return float(json.loads(_marker(name).read_text())["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def clear(name: str) -> None:
    try:
        _marker(name).unlink()
    except OSError:
        pass


def decide(tabs: list[str] | str, opened_at: float | None, now: float,
           ttl: float) -> str:
    """Pure policy (tested). `tabs`: scan result. `opened_at`: marker time.
    `ttl`: how long a sign-in link stays completable.

    Blind (scan UNKNOWN, e.g. launchd without Apple Events permission): the
    guard can neither see nor close the old tab, so expiry would mean a second
    tab beside the first. A marker therefore refuses until it is cleared: by a
    completed sign-in (caller's job), a scan that positively sees no tab, or
    `signin_tabs.py reset <name>`."""
    if tabs == UNKNOWN:
        return REFUSE if opened_at is not None else OPEN
    if tabs:
        fresh = opened_at is not None and now - opened_at < ttl
        return REFUSE if fresh else REPLACE
    return OPEN


MS_NEEDLES = [("login.microsoftonline.com", "login.live.com")]


def check(name: str, needles: list, ttl: float, blind_ttl: float | None = None,
          now: float | None = None, log=print) -> bool:
    """Gate for a launcher that MAY open a sign-in tab (e.g. scripts/ca before
    `agency copilot`). True = go ahead (stale tab closed, marker set); False =
    a sign-in tab is already waiting, don't start. `blind_ttl`: when the scan
    can't see the browser, refuse only while the marker is younger than this
    (interactive launchers, where a human reads the warning); None = refuse
    while any marker exists."""
    now = time.time() if now is None else now
    tabs, opened = scan(needles), marked_at(name)
    verdict = decide(tabs, opened, now, ttl)
    if (verdict == REFUSE and tabs == UNKNOWN and blind_ttl is not None
            and now - opened >= blind_ttl):
        log(f"{name}: can't read browser tabs; last sign-in started "
            f"{int((now - opened) / 60)} min ago, assuming it's gone")
        verdict = OPEN
    if verdict == REFUSE:
        since = time.strftime("%H:%M", time.localtime(opened)) if opened else "?"
        where = tabs[0][:80] + "..." if isinstance(tabs, list) and tabs else "(tabs unreadable)"
        log(f"{name}: a sign-in tab is already waiting in the browser on this Mac "
            f"since {since} {where}\n  Not starting another (max one). Finish or close it, "
            f"then rerun; or: python3 {__file__} reset {name} "
            + " ".join(n if isinstance(n, str) else n[0] for n in needles))
        return False
    if verdict == REPLACE:
        close(needles)
    mark(name)
    return True


def main(argv: list[str]) -> int:
    """`signin_tabs.py reset <name> <needle>...`: close matching tabs (run it
    from a terminal, which has the Apple Events permission) and clear the
    marker so the tool may open one fresh tab.
    `signin_tabs.py check-ms <name> <ttl_s> [blind_ttl_s]`: exit 0 = go, 3 =
    a Microsoft sign-in tab is already waiting (message on stderr)."""
    if len(argv) >= 3 and argv[0] == "check-ms":
        blind = float(argv[3]) if len(argv) > 3 else None
        import sys
        ok = check(argv[1], MS_NEEDLES, float(argv[2]), blind,
                   log=lambda m: print(m, file=sys.stderr))
        return 0 if ok else 3
    if len(argv) >= 3 and argv[0] == "reset":
        n = close(argv[2:])
        clear(argv[1])
        print(f"closed {n} tab(s), cleared {_marker(argv[1])}")
        return 0
    print(main.__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
