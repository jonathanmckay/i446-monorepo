#!/usr/bin/env python3
"""hublogin: get JM a fresh hub.m5x2.com `session` cookie without JM.

The hub signs in through Authentik (auth.m5x2.com) with a Google source.
hublogin keeps its own persistent Chrome profile on Ix
(~/.config/hubsync/browser_profile). JM signs into Google there once with
`hublogin.py --interactive` (a visible window); after that, headless runs walk
hub -> Authentik -> Google -> hub on the saved Google session, and the hub's
cookie is read straight from the browser. Writes HUB_SESSION into
~/files/i447/secrets/m5x2-hub.env (0600). Never prints the cookie. On
failure, saves a screenshot to /tmp/hublogin-fail.png and exits 1.

2026-12-09: replaces copying Ix Chrome's "Profile 1" into a temp dir. The
copied cookies never carried the Google login (Google showed its signed-out
"Email or phone" page), and Ix Chrome had no hub login to read either.

Both modes go through Playwright, so both use its mock keychain and the
profile's cookies decrypt in either mode. An flock on the profile keeps a
launchd headless run off the profile while --interactive holds it: that run
exits LOCKED (75), which hubsync treats as "skip this pass", not a failure.

Google's account chooser: the profile holds one signed-in account, so the
first account tile is clicked unless HUBLOGIN_ACCOUNT names one.

hubsync.py calls this when HUB_SESSION is missing or the hub answers 401.
Usage: hublogin.py [--interactive]
"""
from __future__ import annotations

import fcntl
import os
import sys
import time
from pathlib import Path

ACCOUNT = os.environ.get("HUBLOGIN_ACCOUNT", "")
ENV_PATH = Path.home() / "files/i447/secrets/m5x2-hub.env"
PROFILE_DIR = Path.home() / ".config/hubsync/browser_profile"
LOCK_PATH = Path.home() / ".config/hubsync/browser_profile.lock"
LOGIN_URL = "https://hub.m5x2.com/api/auth/login"
INTERACTIVE_WAIT = 10 * 60
LOCKED = 75   # EX_TEMPFAIL: another hublogin holds the profile


def write_env(key: str, value: str, path: Path = ENV_PATH) -> None:
    lines = path.read_text().splitlines() if path.exists() else []
    lines = [ln for ln in lines if not ln.strip().startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def acquire_lock():
    """Exclusive, non-blocking lock on the profile. None if another run holds it."""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _session_cookie(ctx) -> str | None:
    return next((c["value"] for c in ctx.cookies("https://hub.m5x2.com")
                 if c["name"] == "session"), None)


def _headed_ua(p) -> str:
    """Headless Chrome says 'HeadlessChrome' in its UA, which Google may
    challenge as a new client; present the normal one instead."""
    b = p.chromium.launch(channel="chrome", headless=True)
    try:
        ua = b.new_page().evaluate("navigator.userAgent")
    finally:
        b.close()
    return ua.replace("HeadlessChrome", "Chrome")


def _launch(p, headless: bool):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(PROFILE_DIR, 0o700)
    kw = {"user_agent": _headed_ua(p)} if headless else {}
    return p.chromium.launch_persistent_context(
        str(PROFILE_DIR), channel="chrome", headless=headless,
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        **kw)


def _walk(page) -> None:
    """Click through Authentik's Google button and Google's account chooser."""
    for _ in range(6):
        host = page.url.split("/")[2]
        if host == "hub.m5x2.com" and "/auth/" not in page.url:
            return
        if host == "auth.m5x2.com":
            btn = page.get_by_role("button", name="Google").or_(
                page.get_by_role("link", name="Google"))
            if btn.count():
                btn.first.click()
        elif host == "accounts.google.com":
            acct = (page.get_by_text(ACCOUNT, exact=False) if ACCOUNT
                    else page.locator("[data-identifier]"))
            if acct.count():
                acct.first.click()
            else:
                cont = page.get_by_role("button", name="Continue")
                if cont.count():
                    cont.first.click()
        page.wait_for_timeout(4000)


def login(interactive: bool = False) -> str:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch(p, headless=not interactive)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            if interactive:
                print("Sign in with Google in the window on Ix; "
                      f"waiting up to {INTERACTIVE_WAIT // 60} min...", file=sys.stderr)
                deadline = time.time() + INTERACTIVE_WAIT
                while time.time() < deadline and not _session_cookie(ctx):
                    page.wait_for_timeout(2000)
            else:
                _walk(page)
            cookie = _session_cookie(ctx)
            if not cookie:
                raise RuntimeError(f"no hub session cookie; stopped at {page.url[:120]}")
            return cookie
        except Exception:
            try:
                page.screenshot(path="/tmp/hublogin-fail.png")
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            ctx.close()


def main(argv: list[str]) -> int:
    fd = acquire_lock()
    if fd is None:
        print("hublogin: profile in use by another hublogin; skipping", file=sys.stderr)
        return LOCKED
    try:
        write_env("HUB_SESSION", login(interactive="--interactive" in argv))
    except Exception as e:  # noqa: BLE001
        print(f"hublogin failed: {e}", file=sys.stderr)
        return 1
    finally:
        os.close(fd)
    print("hublogin: HUB_SESSION refreshed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
