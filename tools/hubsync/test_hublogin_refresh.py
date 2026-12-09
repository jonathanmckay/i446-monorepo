"""refresh_login edge cases (2026-12-09 review of the hublogin persistent profile):
a headless run that finds the profile locked by `hublogin.py --interactive` must
skip quietly (no backoff, no card), and a hung hublogin must count as a failure
instead of crashing hubsync before the backoff is written."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
hs = pytest.importorskip("hubsync")


@pytest.fixture
def env(tmp_path, monkeypatch):
    flag = tmp_path / "autologin"
    flag.touch()
    monkeypatch.setattr(hs, "AUTOLOGIN_FLAG", flag)
    monkeypatch.setattr(hs, "LOG_PATH", tmp_path / "hubsync.log")
    cards = []
    monkeypatch.setattr(hs, "raise_auth_card", lambda state, detail: cards.append(detail))
    return cards


def _run_returning(rc):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, "", "busy")


def test_locked_profile_skips_without_backoff_or_card(env, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_returning(hs.HUBLOGIN_LOCKED))
    state = {}
    assert hs.refresh_login(state) is False
    assert "login_failed_at" not in state
    assert env == []


def test_timeout_is_a_failure_with_backoff_and_card(env, monkeypatch):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired(a, 180)
    monkeypatch.setattr(subprocess, "run", hang)
    state = {}
    assert hs.refresh_login(state) is False
    assert state.get("login_failed_at")
    assert env and "timed out" in env[0]


def test_locked_code_matches_hublogin():
    hl = pytest.importorskip("hublogin")
    assert hl.LOCKED == hs.HUBLOGIN_LOCKED
