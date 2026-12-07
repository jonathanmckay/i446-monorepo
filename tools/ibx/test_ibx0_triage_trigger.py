"""New-mail triage trigger in the 60 s counts cycle (JM 2026-12-07: run the
inbox filter when mail arrives instead of every 5 min, "but still gives me the
right freshness")."""
import fcntl
import json
from datetime import datetime

import pytest

import ibx0

DAY = datetime(2026, 12, 7, 12, 0)
OK = {"gmail:m5c7": True, "gmail:gmail": True}


def _mail(acct, mid):
    return {"type": "email", "_data": {"email": {"_account": acct, "id": mid}}}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(ibx0, "TRIAGE_STATE", tmp_path / "trigger.json")
    monkeypatch.setattr(ibx0, "TRIAGE_LOCK", tmp_path / "agent_triage.{}.lock")
    return tmp_path


def _run(items, ok=OK, now=DAY):
    got = []
    out = ibx0._trigger_triage(items, ok, now=now, spawn=got.append)
    return out, got


def test_new_id_starts_only_that_account_and_is_remembered(state):
    out, got = _run([_mail("m5c7", "a"), _mail("gmail", "b"), {"type": "slack"}])
    assert out == ["m5x2", "jbm"] and got == [["m5x2", "jbm"]]
    assert json.loads((state / "trigger.json").read_text()) == {"m5c7": ["a"], "gmail": ["b"]}
    assert _run([_mail("m5c7", "a"), _mail("gmail", "b")]) == ([], [])          # nothing new: nothing runs
    assert _run([_mail("gmail", "b"), _mail("gmail", "c")])[0] == ["jbm"]       # a new jbm message only
    assert _run([_mail("gmail", "c")]) == ([], [])                               # filed away: nothing new


def test_failed_fetch_does_not_trigger_or_record(state):
    assert _run([_mail("m5c7", "a")], ok={"gmail:m5c7": False}) == ([], [])
    assert not (state / "trigger.json").exists()


def test_overnight_mail_waits_for_six_and_then_triggers(state):
    assert _run([_mail("m5c7", "a")], now=datetime(2026, 12, 7, 23, 30)) == ([], [])
    assert _run([_mail("m5c7", "a")], now=datetime(2026, 12, 8, 5, 59)) == ([], [])
    assert _run([_mail("m5c7", "a")], now=datetime(2026, 12, 8, 6, 0))[0] == ["m5x2"]


def test_running_triage_skips_and_retries_next_cycle(state):
    # a manual /ibxm5x2 holds agent_triage's lock: the new id stays unrecorded
    with open(state / "agent_triage.m5x2.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _run([_mail("m5c7", "a")]) == ([], [])
    assert _run([_mail("m5c7", "a")])[0] == ["m5x2"]                            # lock gone: it runs


def test_the_scripts_own_recount_never_triggers(monkeypatch):
    src = (ibx0.TRIAGE_SCRIPT).read_text()
    assert "IBX_NO_TRIGGER=1 python3 ibx0.py --counts" in src
    assert 'if not os.environ.get("IBX_NO_TRIGGER")' in (ibx0.Path(ibx0.__file__)).read_text()
