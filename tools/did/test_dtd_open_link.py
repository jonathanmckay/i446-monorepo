#!/usr/bin/env python3
"""Regression: task links show as (link) and ctrl-l opens them in the task's
Chrome profile (2026-10-13: "m5x2, i9, everything else goes to 个")."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from test_dtd_running_highlight_by_id import _listgen_payload, _row_for_id

HERE = Path(__file__).parent
MONO = HERE.parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("dtd_open_link", HERE / "dtd-open-link.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_profile_by_domain():
    mod = _load()
    assert mod.profile_for({"labels": ["m5x2"]})[1] == "m5c7.com"
    assert mod.profile_for({"labels": ["i9", "#-1g"]})[1] == "MSFT"
    assert mod.profile_for({"labels": ["xk87"]})[1] == "个"
    assert mod.profile_for({})[1] == "个"


def test_first_url_from_markdown_bare_or_description():
    mod = _load()
    assert mod.first_url({"content": "pay [(link)](https://a.com/x) (5) [3]"}) == "https://a.com/x"
    assert mod.first_url({"content": "read https://b.org/p?q=1 (5)"}) == "https://b.org/p?q=1"
    assert mod.first_url({"content": "x", "description": "see https://c.io"}) == "https://c.io"
    assert mod.first_url({"content": "no link"}) is None


def _main(tmp_path, monkeypatch, host, task):
    mod = _load()
    cache = tmp_path / "c.json"
    cache.write_text(json.dumps({"today": [task]}))
    calls = []
    monkeypatch.setattr(mod.socket, "gethostname", lambda: host)
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    hdr = tmp_path / "hdr"
    rc = mod.main([task["id"], str(cache), str(hdr)])
    return rc, calls, hdr.read_text() if hdr.exists() else ""


def test_on_straylight_opens_locally_in_profile(tmp_path, monkeypatch):
    rc, calls, hdr = _main(tmp_path, monkeypatch, "Straylight-Refit.local",
                           {"id": "t", "content": "lease [(link)](https://m.com) (5)", "labels": ["m5x2"]})
    assert rc == 0 and calls == [["open", "-na", "Google Chrome", "--args",
                                  "--profile-directory=Profile 11", "--new-window", "https://m.com"]]
    assert "m5c7.com" in hdr


def test_on_ix_opens_on_straylight_over_ssh(tmp_path, monkeypatch):
    rc, calls, _ = _main(tmp_path, monkeypatch, "ix.local",
                         {"id": "t", "content": "read https://n.com/a (5)", "labels": ["i9"]})
    assert rc == 0 and calls[0][:4] == ["ssh", "-o", "BatchMode=yes", "-o"]
    assert "straylight-refit" in calls[0] and "'--profile-directory=Profile 1' --new-window https://n.com/a" in calls[0][-1]


def test_no_link_says_so(tmp_path, monkeypatch):
    rc, calls, hdr = _main(tmp_path, monkeypatch, "ix.local", {"id": "t", "content": "plain (5)"})
    assert rc == 1 and calls == [] and "no link" in hdr


def test_dtd_binds_ctrl_l_to_open_link():
    dtd = (HERE / "dtd.sh").read_text()
    assert '--bind "ctrl-l:execute-silent(python3 $DTD_OPEN_LINK {2} $DTD_CACHE_FILE $DTD_HDR)' in dtd


# ── list display ──

def _rows(tasks):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        home = tmp / "home"
        (home / "vault/z_ibx/agent-claims").mkdir(parents=True)
        (home / "i446-monorepo").symlink_to(MONO)

        def w(name, text):
            (tmp / name).write_text(text)
            return str(tmp / name)
        args = [w("cache.json", json.dumps({"updated": "2026-10-11T10:00:00", "today": tasks})),
                w("done.json", json.dumps({"date": "2026-10-11", "names": [], "ids": {}})),
                w("removed", ""), "2026-10-11", "120", w("skipped", ""),
                w("timer", f"x\t{int(time.time())}\tnone"), w("view", "")]
        (tmp / "removed.ids").write_text("")
        (tmp / "lg.py").write_text(_listgen_payload())
        env = {**os.environ, "HOME": str(home), "XDG_STATE_HOME": str(home / ".local/state")}
        r = subprocess.run([sys.executable, str(tmp / "lg.py"), *args], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout


def _t(tid, content, short=None):
    t = {"id": tid, "content": content, "labels": ["i9"], "priority": 1, "due": "2026-10-11", "recurring": False}
    if short:
        t["short"] = short
    return t


def test_every_link_shows_as_link():
    out = _rows([_t("B", "read https://example.com/very/long/path?x=1 (5) [3]"),
                 _t("S", "review the long design doc for the new storage tier [(link)](https://d.com) (30) [20]",
                    short="review storage tier design doc (30) [20]"),
                 _t("N", "call [Bob](https://bob.com) re lease (15) [10]")])
    b, s, n = (_row_for_id(out, i) for i in "BSN")
    assert "🔗" in b and "example.com" not in re.sub(r"\x1b\]8;;[^\x1b]*", "", b)
    # the click target opens the task's profile (i9 -> Profile 1) in a new window
    assert "\x1b]8;;hammerspoon://dtdlink?p=Profile%201&u=https%3A%2F%2Fexample.com%2Fvery%2Flong%2Fpath%3Fx%3D1\x1b" in b
    assert "🔗" in s and s.index("🔗") < s.index("(30)")      # short name dropped it; re-added before estimates
    assert "Bob" in n and "🔗" in n


# Bug 2026-12-02 ("the link in this task is not showing top level"): the only
# link was an obsidian:// one in the description, and cache rows carried no
# description, so the row had no 🔗 and ctrl-l said "no link on this task".
OBS = "obsidian://open?vault=vault&file=i447%2Fi444%2Fwhats-in-my-bags"


def test_task_link_reads_description_and_obsidian():
    sys.path.insert(0, str(HERE))
    from dtd_link import task_link
    assert task_link({"content": "streamline bags (20) [20]",
                      "description": f"Obsidian: [Whats in my bags?]({OBS})"}) == {"link": OBS}
    assert task_link({"content": "x [(link)](https://a.com)", "description": OBS}) == {"link": "https://a.com"}
    assert task_link({"content": "x", "description": "see https://c.io then " + OBS}) == {"link": "https://c.io"}
    assert task_link({"content": "no link"}) == {}
    assert task_link({"content": "shaped", "link": OBS}) == {"link": OBS}   # already-shaped row keeps it


def test_refresh_cache_shape_keeps_the_description_link():
    spec = importlib.util.spec_from_file_location("refresh_cache", HERE / "refresh-cache.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    row = mod._shape({"id": "1", "content": "streamline bags (20) [20]", "labels": ["i447"],
                      "description": f"[bags]({OBS})", "due": {"date": "2026-12-02"}})
    assert row["link"] == OBS and "description" not in row


def test_did_fast_row_writers_carry_the_link():
    src = (HERE / "did-fast.py").read_text()
    assert src.count("**_pid(t)") == src.count("**_pid(t), **_link(t)") >= 5


def test_description_obsidian_link_shows_on_the_row_and_opens_in_obsidian():
    t = _t("O", "streamline bags (20) [20]")
    t["link"] = OBS
    row = _row_for_id(_rows([t]), "O")
    assert "🔗" in row and "\x1b]8;;" + OBS + "\x1b" in row
    mod = _load()
    assert mod.first_url(t) == OBS
    calls = []
    mod.on_ix = lambda: False
    mod.subprocess.run = lambda cmd, **k: calls.append(cmd) or type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    ok, msg = mod.open_url(OBS, ["i447"])
    assert ok and calls == [["open", OBS]] and "Obsidian" in msg


# ── -1ibx: ctrl-l opens the busiest inbox (2026-12-16) ────────────────────────

RITUAL = {"id": "r", "content": "😈 -1ibx", "labels": ["-1neon"]}


def _ritual(tmp_path, monkeypatch, host, link):
    sys.path.insert(0, str(MONO / "tools" / "ibx"))
    import inbox_counts as ic
    monkeypatch.setattr(ic, "read_badges", lambda **k: {"x": {}})
    monkeypatch.setattr(ic, "ritual_link", lambda name, badges: link)
    return _main(tmp_path, monkeypatch, host, RITUAL)


def test_ritual_ibx_opens_busiest_inbox_in_its_profile(tmp_path, monkeypatch):
    rc, calls, hdr = _ritual(tmp_path, monkeypatch, "Straylight-Refit.local",
                             ("https://mail.google.com/mail/u/0/#inbox", ["m5x2"]))
    assert rc == 0 and calls == [["open", "-na", "Google Chrome", "--args", "--profile-directory=Profile 11",
                                  "--new-window", "https://mail.google.com/mail/u/0/#inbox"]]
    assert "m5c7.com" in hdr


def test_ritual_ibx_app_links_open_the_app(tmp_path, monkeypatch):
    rc, calls, hdr = _ritual(tmp_path, monkeypatch, "Straylight-Refit.local", ("imessage://", []))
    assert rc == 0 and calls == [["open", "imessage://"]] and "Messages" in hdr
    rc, calls, hdr = _ritual(tmp_path, monkeypatch, "ix.local", ("slack://open", []))
    assert rc == 0 and calls[0][0] == "ssh" and calls[0][-1] == "open slack://open" and "Slack" in hdr


def test_ritual_ibx_with_nothing_unread_has_no_link(tmp_path, monkeypatch):
    rc, calls, hdr = _ritual(tmp_path, monkeypatch, "ix.local", None)
    assert rc == 1 and calls == [] and "no link" in hdr


def test_list_row_uses_the_ritual_link():
    assert "_ritual_link = _ic.ritual_link('-1ibx', _ibx_badges)" in DTD_SRC
    assert "link_url, _link_labels = _ritual_link" in DTD_SRC
    assert "_dl.click_url(link_url, _link_labels)" in DTD_SRC


DTD_SRC = (HERE / "dtd.sh").read_text()
