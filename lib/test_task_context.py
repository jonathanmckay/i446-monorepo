"""lib/task_context.py: inference, fit and state (JM 2026-12-05)."""
import json
import time

import task_context as tc


def test_infer_keeps_screen_work_on_desk():
    for text in ("fix bug in janus", "clean up the code", "review retention deck",
                 "follow-ups for Ian", "install the app"):
        assert tc.infer(text) is None, text


def test_infer_embodied():
    assert tc.infer("invites for Dune pt. 3") == tc.PHONE
    assert tc.infer("call dentist about Theo") == tc.PHONE
    assert tc.infer("pick up dry cleaning") == tc.OUT
    assert tc.infer("buy groceries") == tc.OUT
    assert tc.infer("fix the faucet") == tc.HANDS
    assert tc.infer("clean the garage") == tc.HANDS


def test_context_of_ignores_variation_selector():
    assert tc.context_of({"labels": ["i9"]}) == tc.DESK
    assert tc.context_of({"labels": ["\U0001F590"]}) == tc.HANDS        # no U+FE0F
    assert tc.context_of({"labels": ["\U0001F590️"]}) == tc.HANDS


def test_phone_fits_every_state():
    phone = {"labels": [tc.PHONE]}
    for state in tc.CONTEXTS:
        assert tc.fits(phone, state)
    assert tc.fits({"labels": []}, tc.DESK)
    assert not tc.fits({"labels": []}, tc.HANDS)
    assert not tc.fits({"labels": [tc.OUT]}, tc.DESK)


def test_sort_after_priority():
    tasks = [{"id": 1, "priority": 1, "labels": [tc.HANDS]},
             {"id": 2, "priority": 4, "labels": []},           # p1 desk task
             {"id": 3, "priority": 1, "labels": []}]
    out = sorted(tasks, key=lambda t: (t["priority"] != 4, tc.unfit(t, tc.HANDS)))
    assert [t["id"] for t in out] == [2, 1, 3]


def test_state_override_and_expiry(tmp_path, monkeypatch):
    f = tmp_path / "jm-context.json"
    monkeypatch.setattr(tc, "STATE_FILE", f)
    assert tc.current("tui") == tc.DESK and tc.current("web") == tc.PHONE
    tc.set_state(tc.HANDS, 1)
    assert tc.current("tui") == tc.HANDS and tc.current("web") == tc.HANDS
    st = json.loads(f.read_text())
    assert tc.current("tui", now=st["until"] + 1) == tc.DESK
    tc.set_state(None)
    assert tc.current("web", now=time.time()) == tc.PHONE


def test_unlabelled_task_falls_back_to_inference():
    assert tc.context_of({"labels": [], "content": "1 groceries (15) [20]"}) == tc.OUT
    assert tc.context_of({"labels": [], "content": "fix the bug"}) == tc.DESK


def test_desk_label_overrides_inference():
    assert tc.context_of({"labels": ["💻"], "content": "call mom"}) == tc.DESK


def test_urls_never_trigger_inference():
    t = {"labels": [], "content": "review deck [(link)](https://x.com/call/buy-now)"}
    assert tc.context_of(t) == tc.DESK


def test_ping_is_not_phone():
    assert tc.infer("ingest china docs then ping on next steps") is None


def test_kids_clean_card_is_embodied():
    # JM 2026-12-17: "1 xk87 kids clean should be an embodied task". The card
    # carries only its domain label, so the text has to say it.
    t = {"labels": ["xk87"], "content": "1 xk87 kids clean (15) [20]"}
    assert tc.contexts_of(t) == (tc.HANDS,)
    assert tc.glyphs(t) == tc.HANDS
    assert tc.infer("clean up the kids table in neon") is None


def test_two_labels_fit_either_state():
    t = {"labels": ["1neon", tc.OUT, "\U0001F590"], "content": "1 kids nature"}
    assert tc.contexts_of(t) == (tc.HANDS, tc.OUT)
    assert tc.fits(t, tc.HANDS) and tc.fits(t, tc.OUT)
    assert not tc.fits(t, tc.DESK)
    assert tc.glyphs(t) == tc.HANDS + tc.OUT


def test_glyphs_hide_desk():
    assert tc.glyphs({"labels": [], "content": "fix the bug"}) == ""
    assert tc.glyphs({"labels": [tc.OUT, tc.DESK]}) == tc.OUT
    assert tc.fits({"labels": [tc.OUT, tc.DESK]}, tc.DESK)
