"""Regression: 2026-12-08 ps25 D29. The lease link redirected to AppFolio's
Keycloak host (account.appfolio.com/.../openid-connect/auth) after the SSO
session lapsed. _login_if_needed checked is_visible() (which never waits)
before the form rendered, skipped login, and the lease was misfiled as
"could not find accept/sign button": JM and Andrea got manual-sign emails for
what a password re-submit fixes without 2FA."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
ls = pytest.importorskip("lease_signer")

KC_URL = ("https://account.appfolio.com/realms/property/protocol/openid-connect/auth"
          "?client_id=x&state=%2Flease_documents%2F7083")


class _El:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel
        self.first = self

    def wait_for(self, state="visible", timeout=0):
        self.page.waited = True
        self.page.rendered = True  # the form appears once we actually wait

    def is_visible(self, timeout=0):
        return self.page.rendered and any(k in self.sel for k in ("email", "password", "submit"))

    def fill(self, v):
        self.page.filled.append(self.sel)

    def click(self):
        self.page.url = "https://mckay.appfolio.com/lease_documents/7083"

    def count(self):
        return 0


class _Page:
    def __init__(self, url):
        self.url, self.rendered, self.waited, self.filled = url, False, False, []

    def locator(self, sel):
        return _El(self, sel)

    def get_by_text(self, text):
        return _El(self, "")

    def wait_for_load_state(self, *a, **k):
        pass


def test_login_on_keycloak_host_waits_for_form_and_logs_in(monkeypatch):
    monkeypatch.setattr(ls.time, "sleep", lambda s: None)
    page = _Page(KC_URL)
    assert ls._login_if_needed(page) is True
    assert page.waited
    assert page.filled  # credentials went in
    assert page.url.startswith("https://mckay.appfolio.com/")


def test_on_login_host():
    assert ls._on_login_host(_Page(KC_URL))
    assert not ls._on_login_host(_Page("https://mckay.appfolio.com/lease_documents/7083"))
    assert not ls._on_login_host(_Page("https://evil.com/?r=account.appfolio.com"))
