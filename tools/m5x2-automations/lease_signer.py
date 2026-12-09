#!/usr/bin/env python3
"""
lease_signer.py — Playwright automation that countersigns AppFolio leases.

Flow:
  1. Follow the SendGrid-tracked AppFolio URL (redirects to actual page)
  2. Log in if the page requires it
  3. Click the countersign/sign link
  4. Scroll to bottom, accept signature
  5. Return result dict for logging

Usage:
  python3 lease_signer.py <appfolio_url>
"""
import re
import sys
import time
from pathlib import Path
from typing import Optional

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    print("playwright not installed — run: pip install playwright && playwright install chromium")
    sys.exit(1)

from config import APPFOLIO_EMAIL, APPFOLIO_PASSWORD, APPFOLIO_SUBDOMAIN

_BROWSER_STATE = Path.home() / ".config/m5x2/appfolio_browser_state"


def _wait(page, ms=1500):
    """Wait for network to settle and UI to render."""
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except PWTimeout:
        pass
    time.sleep(0.3)


def _login_if_needed(page) -> bool:
    """Detect AppFolio login page and fill credentials. Returns True if login was performed."""
    # 2026-12-08: a lease link redirects sg.appfolio.com -> mckay -> account.appfolio.com
    # (Keycloak openid-connect/auth, no "login" in the URL) once the SSO session lapses.
    # is_visible() never waits, so the check ran before the form rendered, login was
    # skipped, and the lease was misfiled as "could not find accept/sign button".
    # On the login host, wait for the form to actually appear.
    if _on_login_host(page):
        try:
            page.locator('input[type="email"], input[name="username"]').first.wait_for(state="visible", timeout=10_000)
        except Exception:
            pass
    elif "login" not in page.url.lower() and "sign_in" not in page.url.lower():
        # Also check page content for login form
        try:
            email_field = page.locator('input[type="email"], input[name="email"], input[name="user[email]"], #user_email').first
            if not email_field.is_visible(timeout=2000):
                return False
        except Exception:
            return False

    # Find and fill email field
    email_selectors = [
        'input[name="user[email]"]',
        'input#user_email',
        'input[type="email"]',
        'input[name="email"]',
        'input[placeholder*="email" i]',
    ]
    for sel in email_selectors:
        try:
            field = page.locator(sel).first
            if field.is_visible(timeout=1000):
                field.fill(APPFOLIO_EMAIL)
                break
        except Exception:
            continue

    # Find and fill password field
    pw_selectors = [
        'input[name="user[password]"]',
        'input#user_password',
        'input[type="password"]',
        'input[name="password"]',
    ]
    for sel in pw_selectors:
        try:
            field = page.locator(sel).first
            if field.is_visible(timeout=1000):
                field.fill(APPFOLIO_PASSWORD)
                break
        except Exception:
            continue

    # Click submit
    submit_selectors = [
        'input[type="submit"]',
        'button[type="submit"]',
        'button:has-text("Sign In")',
        'button:has-text("Log In")',
        'input[value="Sign In"]',
        'input[value="Log In"]',
    ]
    for sel in submit_selectors:
        try:
            btn = page.locator(sel).first
            if btn.is_visible(timeout=1000):
                btn.click()
                _wait(page, 5000)
                _skip_passkey_prompt(page)
                return True
        except Exception:
            continue

    return False


# The interstitial's dismiss control, as AppFolio has worded it over time. 2026-11-25: it became
# "Not now" (under "Log in faster next time ... Set up with 1 click"); only "Remind Me Later"
# was known, so every auto-relogin parked on the page and raised the "do 2fa with Ix" card
# although no 2FA was being asked for.
PASSKEY_DISMISS = ("Not now", "Remind Me Later")


def _skip_passkey_prompt(page) -> bool:
    """Dismiss AppFolio's post-login "add a Passkey" interstitial.

    Since 2026-10 Keycloak can land a finished login on
    login-actions/required-action?execution=webauthn-register-one-click; the
    session is valid but parked there until "Remind Me Later" is clicked
    (relogin hit it live 2026-10-25 and reported LOGIN_FAILED).
    Returns True if it clicked through.
    """
    if "webauthn-register" not in page.url.lower():
        try:
            if not any(page.get_by_text(t).first.is_visible(timeout=1000) for t in PASSKEY_DISMISS):
                return False
        except Exception:
            return False
    for text in PASSKEY_DISMISS:
        for sel in (f'button:has-text("{text}")', f'a:has-text("{text}")',
                    f'input[value="{text}"]', f'text={text}'):
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=1000):
                    el.click()
                    _wait(page, 5000)
                    return True
            except Exception:
                continue
    return False


def _find_and_click_sign(page) -> bool:
    """Find the countersign/sign action button or link on the lease page."""
    sign_selectors = [
        'a:has-text("Countersign")',
        'button:has-text("Countersign")',
        'a:has-text("Sign")',
        'button:has-text("Sign")',
        'a:has-text("Review and Sign")',
        'a:has-text("Review & Sign")',
        'a[href*="countersign"]',
        'a[href*="sign"]',
    ]
    for sel in sign_selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=2000):
                el.click()
                _wait(page, 5000)
                return True
        except Exception:
            continue
    return False


def _accept_signature(page) -> bool:
    """Scroll to bottom and click the accept/sign button."""
    # Scroll to very bottom of the page
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    time.sleep(1)

    accept_selectors = [
        'button:has-text("Sign and Accept")',
        'button:has-text("Accept and Sign")',
        'button:has-text("I Agree")',
        'button:has-text("Accept")',
        'button:has-text("Sign")',
        'input[value*="Sign"]',
        'input[value*="Accept"]',
        'a:has-text("Sign and Accept")',
        'a:has-text("Accept and Sign")',
        # Checkbox that might need to be checked first
        'input[type="checkbox"]#agree',
        'input[type="checkbox"][name*="agree"]',
    ]

    # Check if there's an agreement checkbox first
    try:
        checkbox = page.locator('input[type="checkbox"]').first
        if checkbox.is_visible(timeout=1000) and not checkbox.is_checked():
            checkbox.check()
            time.sleep(0.5)
    except Exception:
        pass

    for sel in accept_selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=2000):
                el.click()
                _wait(page, 5000)
                return True
        except Exception:
            continue
    return False


_SIGNED_ON_RE = re.compile(r"signed on\s+\d{1,2}/\d{1,2}/\d{4}", re.I)
_LOGIN_HOSTS = ("account.appfolio.com",)


def _on_login_host(page) -> bool:
    """The page sits on AppFolio's Keycloak login host (any step of the login flow)."""
    from urllib.parse import urlparse
    return (urlparse(page.url or "").hostname or "") in _LOGIN_HOSTS


def _success_from_text(text: str, url: str) -> bool:
    """A countersign is done only when the lease page itself says so.

    2026-11-09: the old check matched generic words ("complete", "confirmed",
    "signed") anywhere on the page, which a Keycloak login page also contains,
    so a logged-out run could be logged "Signed successfully". Now: the page
    must be on the tenant subdomain (not account.appfolio.com) and show the
    lease status AppFolio renders after countersigning ("Lease Status: Fully
    Executed" / "Signed on 11/09/2026 ...")."""
    host = re.sub(r"^https?://", "", url or "").split("/")[0].lower()
    if not host.endswith("appfolio.com") or host in _LOGIN_HOSTS:
        return False
    low = (text or "").lower()
    return "fully executed" in low or bool(_SIGNED_ON_RE.search(low))


def _check_success(page) -> bool:
    """Check if the lease page shows the countersigned state."""
    try:
        text = (page.text_content("body") or "") + " " + (page.title() or "")
    except Exception:
        return False
    return _success_from_text(text, page.url)


def _already_executed(page) -> bool:
    """The lease page says "Fully Executed" outright, with no button clicked."""
    try:
        text = page.text_content("body") or ""
    except Exception:
        return False
    return "fully executed" in text.lower() and _success_from_text(text, page.url)


def _launch_context(pw, headless: bool):
    """Launch browser with persistent context (preserves cookies/2FA session)."""
    _BROWSER_STATE.mkdir(parents=True, exist_ok=True)
    # Clear stale lock files from previous runs
    for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        (_BROWSER_STATE / lock).unlink(missing_ok=True)
    ctx = pw.chromium.launch_persistent_context(
        str(_BROWSER_STATE),
        headless=headless,
        viewport={"width": 1024, "height": 768},
    )
    return ctx


def setup_login():
    """Interactive: open browser so user can log in + complete 2FA. Session is saved."""
    print("Opening AppFolio login — complete 2FA manually, then close the browser.")
    with sync_playwright() as p:
        ctx = _launch_context(p, headless=False)
        page = ctx.new_page()
        page.goto(f"https://{APPFOLIO_SUBDOMAIN}.appfolio.com", wait_until="domcontentloaded", timeout=30_000)
        _wait(page, 3000)

        # Auto-fill credentials if on login page
        _login_if_needed(page)

        print("Waiting for you to complete 2FA... (press Enter here when done)")
        input()
        ctx.close()
    print("Session saved. Future sign_lease calls will reuse this session.")


def check_session(headless: bool = True) -> dict:
    """Probe whether the saved AppFolio session still gets us past login.

    Opens the account home in the persistent profile, lets _login_if_needed
    re-submit the password if the session cookie lapsed (device trust makes
    that succeed without 2FA), then looks for the 2FA UI itself — the method
    picker or code box — rather than "login" in the URL, which the passkey
    nag page also contains. Returns {"ok": bool, "url": str, "error": str}.
    Caller must own the profile (no other Chromium on it): lease_signerd runs
    this once a day between polls (2026-11-12).
    """
    if not _BROWSER_STATE.exists():
        return {"ok": False, "url": "", "error": "no browser session — run: python3 lease_signer.py --login"}
    with sync_playwright() as p:
        ctx = _launch_context(p, headless=headless)
        page = ctx.new_page()
        try:
            page.goto(f"https://{APPFOLIO_SUBDOMAIN}.appfolio.com", wait_until="domcontentloaded", timeout=30_000)
            _wait(page, 3000)
            _login_if_needed(page)
            _wait(page, 3000)
            _skip_passkey_prompt(page)
            if page.locator('input[name="twoFactorMethod"], input[name="code"]').count() > 0:
                return {"ok": False, "url": page.url, "error": "2FA session expired — device trust lapsed"}
            try:
                email_visible = page.locator('input[type="email"], input[name="email"], input[name="user[email]"], #user_email').first.is_visible(timeout=1000)
            except Exception:
                email_visible = False
            if email_visible:
                return {"ok": False, "url": page.url, "error": "still on the login form after submitting credentials"}
            if "login-actions" in page.url.lower() or _on_login_host(page):
                # Parked on a Keycloak step it could not get past (2026-11-24: the probe called
                # the unskipped passkey page OK, so the breakage surfaced only at the next lease).
                return {"ok": False, "url": page.url, "error": "parked on a login step: " + page.url.split("?")[0]}
            return {"ok": True, "url": page.url, "error": ""}
        finally:
            ctx.close()


def sign_lease(appfolio_url: str, headless: bool = True) -> dict:
    """
    Navigate to appfolio_url and countersign the lease via Playwright.
    Uses persistent browser context to reuse 2FA session.
    Returns {"status": "success"|"failed"|"timeout"|"blocked", "url": final_url}.
    """
    if not APPFOLIO_PASSWORD:
        return {"status": "failed", "error": "AF_PASSWORD not set"}

    if not _BROWSER_STATE.exists():
        return {"status": "failed", "error": "no browser session — run: python3 lease_signer.py --login"}

    result = {"status": "failed", "url": appfolio_url}

    with sync_playwright() as p:
        ctx = _launch_context(p, headless=headless)
        page = ctx.new_page()

        # Step 1: Navigate to the URL (follows SendGrid redirect)
        try:
            page.goto(appfolio_url, wait_until="domcontentloaded", timeout=30_000)
            _wait(page, 5000)
        except PWTimeout:
            ctx.close()
            return {"status": "failed", "error": "page load timeout"}

        # Step 2: Login if needed (session may have expired)
        if _login_if_needed(page):
            _wait(page, 3000)
            # Check if we hit 2FA
            if "login" in page.url.lower() or "authenticate" in page.url.lower():
                try:
                    page.screenshot(path="/tmp/autosign_debug.png")
                except Exception:
                    pass
                ctx.close()
                return {"status": "failed", "error": "2FA session expired — run: python3 lease_signer.py --login"}

        # Step 3: Find and click countersign/sign
        if not _find_and_click_sign(page):
            # Maybe we're already on the signing page — try accept directly
            pass

        # Step 4: Accept signature at bottom
        if _accept_signature(page):
            _wait(page, 3000)
            if _check_success(page):
                result = {"status": "success", "url": page.url}
            else:
                time.sleep(3)
                if not _check_success(page):
                    # The post-sign view may be a modal; the lease document
                    # page itself carries "Lease Status: Fully Executed".
                    try:
                        page.goto(page.url.split("#")[0], wait_until="domcontentloaded", timeout=30_000)
                        _wait(page, 4000)
                    except Exception:
                        pass
                if _check_success(page):
                    result = {"status": "success", "url": page.url}
                else:
                    try:
                        page.screenshot(path="/tmp/autosign_debug.png")
                    except Exception:
                        pass
                    result = {"status": "failed", "url": page.url,
                              "error": "clicked accept but the lease page never showed Fully Executed"}
        elif _already_executed(page):
            # Nothing to accept because the lease is already countersigned
            # (signed by hand, or by an earlier run whose archive failed).
            # Stricter than _check_success: a bare "Signed on <date>" could be
            # the tenant's signature on a lease still waiting for ours.
            result = {"status": "success", "url": page.url, "already_signed": True}
        else:
            try:
                page.screenshot(path="/tmp/autosign_debug.png")
            except Exception:
                pass
            if _on_login_host(page):
                # Still parked on the login flow: an auth problem, not a lease problem.
                # The "2FA" wording routes it to lease_signerd's auth_failed path
                # (auto-relogin, leases held unread) instead of the manual-sign email.
                result = {"status": "failed", "url": page.url,
                          "error": "2FA session expired — stuck on AppFolio login (" + page.url.split("?")[0] + ")"}
            else:
                result = {"status": "failed", "error": "could not find accept/sign button", "url": page.url}

        ctx.close()

    return result


# ── Helpers for ibx integration ───────────────────────────────────────────────

_APPFOLIO_URL_RE = re.compile(r'https?://(?:sg\.appfolio\.com/ls/click\?[^\s>\"]+|[a-z]+\.appfolio\.com/[^\s>\"]+)', re.I)
_COUNTERSIGN_SUBJECT_RE = re.compile(r'countersign', re.I)
# The unit is whatever follows "countersigned for" in AppFolio's subject:
# "kn47 K1 - L102", "rl16 - C09", "k104- LeFevre - 512-3" (2026-11-09: the old
# pattern needed exactly two words before the dash and left most rows blank).
_UNIT_SUBJECT_RE = re.compile(r'countersigned\s+for\s+(.+?)\s*$', re.I | re.M)
_UNIT_BODY_RE = re.compile(r'\bUnit:?\s+(.+?)\s*(?:\r?\n|View and|$)', re.I)
_TENANT_RE = re.compile(r'Tenants?:?\s+([\w .,\'-]+?)\s*(?:\r?\n|Unit\b|$)', re.I)


def extract_appfolio_url(body: str) -> Optional[str]:
    """Pull the first AppFolio/SendGrid URL out of an email body."""
    m = _APPFOLIO_URL_RE.search(body)
    return m.group(0).rstrip(">") if m else None


def is_autosign_email(item: dict, autosign_senders: list[str]) -> bool:
    """Return True if this ibx item should be auto-signed."""
    if item.get("type") != "email":
        return False
    sender = item.get("from", "").lower()
    if not any(s.lower() in sender for s in autosign_senders):
        return False
    subject = item.get("preview", "")
    body    = item.get("body", "")
    if not _COUNTERSIGN_SUBJECT_RE.search(subject + body):
        return False
    # Check both plaintext and HTML body for the AppFolio URL.
    # Forwarded emails often have the countersign link only in the HTML part
    # (Gmail's text/plain rendering truncates quoted content).
    html_body = item.get("_data", {}).get("email", {}).get("html_body", "")
    if not extract_appfolio_url(body) and not extract_appfolio_url(html_body):
        return False
    return True


def parse_email_metadata(item: dict) -> dict:
    """Extract property/unit/tenants from the email for DB logging."""
    subject = item.get("preview", "")
    body    = item.get("body", "")
    text    = subject + " " + body

    m = _UNIT_SUBJECT_RE.search(subject.splitlines()[0] if subject else "") or _UNIT_BODY_RE.search(body)
    unit = " ".join(m.group(1).split()) if m else ""
    tenants = " ".join((_TENANT_RE.search(body) or [None, ""])[1].split())
    # property code = first token, minus a dash glued on ("k104-" → "k104")
    property_ = unit.split()[0].rstrip("-") if unit else ""
    lease_type = "renewal" if "renewal" in text.lower() else "new"

    return {
        "property":    property_,
        "unit":        unit,
        "tenants":     tenants,
        "lease_type":  lease_type,
    }


# ── CLI entry point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    if "--login" in sys.argv:
        setup_login()
        sys.exit(0)
    if len(sys.argv) < 2:
        print("Usage: python3 lease_signer.py <appfolio_url>")
        print("       python3 lease_signer.py --login  (first-time setup)")
        sys.exit(1)
    url = sys.argv[1]
    headless = "--headless" in sys.argv
    print(f"Signing: {url[:80]}...")
    r = sign_lease(url, headless=headless)
    print(f"Result: {r}")
