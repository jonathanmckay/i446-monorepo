"""Anki review session on /jmreads (2026-12-17). anki_link is stubbed: no
collection, no network."""
import subprocess
import types

import pytest

import jmreads


@pytest.fixture
def client(monkeypatch):
    import dashboard
    calls = []
    replies = {"session": (True, {"sync": "in sync", "due": 3, "cards": [{"id": "7", "front": "f", "back": "b", "next": ["1m", "6m", "10m", "3d"]}]}),
               "answer": (True, {"ok": True, "left": 0}), "finish": (True, {"sync": "merged"})}
    monkeypatch.setattr(jmreads, "anki", lambda *a, **k: (calls.append(a), replies[a[0]])[1])
    return dashboard.app.test_client(), calls, replies


def test_session_answer_finish_round_trip(client):
    c, calls, _ = client
    assert c.post("/jmreads/anki/session").get_json()["cards"][0]["id"] == "7"
    assert c.post("/jmreads/anki/answer", json={"id": "7", "grade": 3, "ms": 4200.0}).get_json() == {"ok": True, "left": 0}
    assert c.post("/jmreads/anki/finish").get_json() == {"sync": "merged"}
    assert calls == [("session", "10"), ("answer", "7", "3", "4200"), ("finish",)]


def test_every_route_is_post_only(client):
    """session syncs and records what it handed out; a stray GET must not."""
    c, calls, _ = client
    for cmd in ("session", "answer", "finish"):
        assert c.get(f"/jmreads/anki/{cmd}").status_code == 405
    assert c.post("/jmreads/anki/upload").status_code == 404
    assert calls == []


@pytest.mark.parametrize("body", [{}, {"id": "7"}, {"id": "7", "grade": 5}, {"id": "7", "grade": True},
                                  {"id": "7; rm", "grade": 3}, {"id": "7", "grade": "3"}])
def test_a_malformed_answer_never_reaches_anki(client, body):
    c, calls, _ = client
    assert c.post("/jmreads/anki/answer", json=body).status_code == 400
    assert calls == []


def test_anki_link_failure_is_a_502_with_its_reason(client):
    c, _, replies = client
    replies["session"] = (False, {"error": "anki_link: not logged in; run `anki_link.py login`"})
    r = c.post("/jmreads/anki/session")
    assert r.status_code == 502 and "not logged in" in r.get_json()["error"]


def test_anki_helper_reports_exit_code_and_bad_json(monkeypatch):
    run = lambda rc, out, err="": lambda *a, **k: types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)
    monkeypatch.setattr(subprocess, "run", run(0, '{"sync": "in sync"}'))
    assert jmreads.anki("finish") == (True, {"sync": "in sync"})
    monkeypatch.setattr(subprocess, "run", run(1, "", "Traceback\nanki_link: not logged in"))
    assert jmreads.anki("session") == (False, {"error": "anki_link: not logged in"})
    monkeypatch.setattr(subprocess, "run", run(0, "not json"))
    assert jmreads.anki("session")[0] is False


def test_page_carries_the_review_block_with_a_script_less_iframe():
    html = jmreads.page("")
    assert 'id="ankiStart"' in html and "/jmreads/anki/" in html
    assert 'sandbox="allow-same-origin"' in html and "allow-scripts" not in html
    assert "ev.repeat" in html and "INPUT|TEXTAREA" in html      # typing in the draft box never grades a card


def test_the_first_card_loads_itself_but_keys_wait_for_a_click():
    """2026-12-18: the session starts on page load, so space (page scroll)
    must not reveal and grade a card until JM has clicked on it."""
    html = jmreads.page("")
    assert "\nankiStart();\n" in html
    assert "!ANKI.active || !ANKI.keys" in html and "ANKI.keys = true" in html
