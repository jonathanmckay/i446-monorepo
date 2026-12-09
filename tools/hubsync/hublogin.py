#!/usr/bin/env python3
"""hublogin: get JM a fresh hub.m5x2.com `session` cookie without JM.

The hub signs in through Authentik (auth.m5x2.com) with a Google source.
Ix's Chrome "Profile 1" is signed into Google as mckay@m5c7.com, so a copy of
that profile in a throwaway headless Chrome walks hub -> Authentik -> Google
-> hub without a password, and the hub's cookie is read straight from the
browser. Writes HUB_SESSION into ~/files/i447/secrets/m5x2-hub.env (0600).
Never prints the cookie. On failure, saves a screenshot to
/tmp/hublogin-fail.png and exits 1.

hubsync.py calls this when HUB_SESSION is missing or the hub answers 401.
Usage: hublogin.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

CHROME_DIR = Path.home() / "Library/Application Support/Google/Chrome"
PROFILE = os.environ.get("HUBLOGIN_PROFILE", "Profile 1")   # mckay@m5c7.com
ACCOUNT = os.environ.get("HUBLOGIN_ACCOUNT", "mckay@m5c7.com")
ENV_PATH = Path.home() / "files/i447/secrets/m5x2-hub.env"
LOGIN_URL = "https://hub.m5x2.com/api/auth/login"
PROFILE_FILES = ("Cookies", "Cookies-journal", "Preferences", "Secure Preferences",
                 "Web Data", "Login Data")


def copy_profile(dst: Path) -> None:
    (dst / "Default").mkdir(parents=True)
    shutil.copy2(CHROME_DIR / "Local State", dst / "Local State")
    for name in PROFILE_FILES:
        src = CHROME_DIR / PROFILE / name
        if src.exists():
            shutil.copy2(src, dst / "Default" / name)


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


def login() -> str:
    from playwright.sync_api import sync_playwright

    tmp = Path(tempfile.mkdtemp(prefix="hublogin-"))
    try:
        copy_profile(tmp)
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(tmp), channel="chrome", headless=True,
                args=["--profile-directory=Default", "--no-first-run"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
                for _ in range(6):
                    host = page.url.split("/")[2]
                    if host == "hub.m5x2.com" and "/auth/" not in page.url:
                        break
                    if host == "auth.m5x2.com":
                        # Authentik identification stage: pick the Google source.
                        btn = page.get_by_role("button", name="Google").or_(
                            page.get_by_role("link", name="Google"))
                        if btn.count():
                            btn.first.click()
                    elif host == "accounts.google.com":
                        acct = page.get_by_text(ACCOUNT, exact=False)
                        if acct.count():
                            acct.first.click()
                        else:
                            cont = page.get_by_role("button", name="Continue")
                            if cont.count():
                                cont.first.click()
                    page.wait_for_timeout(4000)
                cookie = next((c["value"] for c in ctx.cookies("https://hub.m5x2.com")
                               if c["name"] == "session"), None)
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
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    try:
        write_env("HUB_SESSION", login())
    except Exception as e:  # noqa: BLE001
        print(f"hublogin failed: {e}", file=sys.stderr)
        return 1
    print("hublogin: HUB_SESSION refreshed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
