import signin_tabs as st

NOW = 10_000.0
TTL = 600


def test_no_tab_opens_even_with_fresh_marker():
    # Positively no tab: the user finished or closed it.
    assert st.decide([], NOW - 10, NOW, TTL) == st.OPEN


def test_fresh_tab_refuses():
    assert st.decide(["https://accounts.google.com/x"], NOW - 10, NOW, TTL) == st.REFUSE


def test_stale_tab_is_replaced():
    assert st.decide(["https://accounts.google.com/x"], NOW - 601, NOW, TTL) == st.REPLACE


def test_tab_without_marker_is_replaced():
    # Left over from before the guard or a restart: can't be completed.
    assert st.decide(["https://accounts.google.com/x"], None, NOW, TTL) == st.REPLACE


def test_blind_scan_refuses_while_marker_exists_even_if_stale():
    # Can't see or close the old tab, so opening after expiry would make two.
    assert st.decide(st.UNKNOWN, NOW - 10, NOW, TTL) == st.REFUSE
    assert st.decide(st.UNKNOWN, NOW - 86_400, NOW, TTL) == st.REFUSE
    assert st.decide(st.UNKNOWN, None, NOW, TTL) == st.OPEN


def test_condition_all_of_with_any_of():
    c = st._condition(["accounts.google.com", ("a", "b")])
    assert c == '(u contains "accounts.google.com") and (u contains "a" or u contains "b")'


def test_marker_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    assert st.marked_at("x") is None
    st.mark("x", email="e")
    assert st.marked_at("x") is not None
    st.clear("x")
    assert st.marked_at("x") is None


def test_scan_skips_browsers_not_running(monkeypatch):
    monkeypatch.setattr(st, "_running", lambda app: False)
    assert st.scan(["x"]) == []


def test_scan_unknown_when_browser_unreadable(monkeypatch):
    monkeypatch.setattr(st, "_running", lambda app: app == "Google Chrome")
    monkeypatch.setattr(st, "_osascript", lambda s: None)
    assert st.scan(["x"]) == st.UNKNOWN


def _check_env(monkeypatch, tmp_path, tabs):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    monkeypatch.setattr(st, "scan", lambda n: tabs)
    closed = []
    monkeypatch.setattr(st, "close", lambda n: closed.append(n) or 1)
    return closed


def test_check_no_tab_goes_and_marks(monkeypatch, tmp_path):
    _check_env(monkeypatch, tmp_path, [])
    assert st.check("a", st.MS_NEEDLES, 900, 900, now=NOW, log=lambda m: None)
    assert st.marked_at("a") is not None


def test_check_fresh_tab_refuses(monkeypatch, tmp_path):
    closed = _check_env(monkeypatch, tmp_path, ["https://login.microsoftonline.com/x"])
    st.mark("a")
    msgs = []
    assert not st.check("a", st.MS_NEEDLES, 900, 900, log=msgs.append)
    assert "max one" in msgs[0] and not closed


def test_check_stale_tab_closed_then_goes(monkeypatch, tmp_path):
    closed = _check_env(monkeypatch, tmp_path, ["https://login.microsoftonline.com/x"])
    assert st.check("a", st.MS_NEEDLES, 900, 900, log=lambda m: None)  # no marker = stale
    assert closed


def test_check_blind_interactive_uses_blind_ttl(monkeypatch, tmp_path):
    _check_env(monkeypatch, tmp_path, st.UNKNOWN)
    st.mark("a")
    t = st.marked_at("a")
    assert not st.check("a", st.MS_NEEDLES, 900, 900, now=t + 60, log=lambda m: None)
    assert st.check("a", st.MS_NEEDLES, 900, 900, now=t + 901, log=lambda m: None)
