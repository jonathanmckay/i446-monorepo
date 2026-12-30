"""2026-11-05 (JM): xk20 / xk22 / xk26 are sub-projects of xk87. The Toggl
entry stays xk87 (+ a kid tag); logging it credits the kid's own 0n column
("@xk20" to did-fast), never the general xk87 0分!X, and never both.
Toggl and did-fast are mocked."""
import json

import pytest

from test_mobile import jm  # noqa: F401


def _wire(jm, monkeypatch, entry_tags, seen):
    def fake_run(cmd, **kw):
        seen.append(cmd[-1])
        class P:
            returncode = 0
            stdout = json.dumps({"results": [{"name": "x", "step": "variable"}]})
            stderr = ""
        return P()
    monkeypatch.setattr(jm.subprocess, "run", fake_run)
    monkeypatch.setattr(jm, "_entry_range_and_tags", lambda eid, day: ("1500-1530", entry_tags))
    monkeypatch.setattr(jm, "_resolvable_points", lambda d: None)
    monkeypatch.setattr(jm, "_speedy_meeting_pts", lambda *a, **k: None)
    monkeypatch.setattr(jm, "_done_path", lambda *a, **k: jm.janus_done.ASK)
    monkeypatch.setattr(jm, "habit_tags", lambda tags: [t for t in tags if t in ("xk20", "其他人")])


def test_kid_tagged_xk87_entry_logs_to_kid_without_prompt_or_double(jm, monkeypatch):
    seen: list = []
    _wire(jm, monkeypatch, ["xk20"], seen)
    r = jm.log_entry("41", "playground", 30, "xk87", tags=["xk20", "其他人"])
    assert r["ok"] and not r.get("needs_points")
    assert seen == ["playground 1500-1530 @xk20 #xk20, 其他人 30"]


def test_plain_xk87_entry_unchanged(jm, monkeypatch):
    seen: list = []
    _wire(jm, monkeypatch, [], seen)
    r = jm.log_entry("42", "playground", 30, "xk87", tags=[])
    assert r.get("needs_points") and seen == []


def test_kid_route_rules(jm):
    janus_done = jm.janus_done
    assert janus_done.kid_route("xk87", ["xk26", "-1"]) == ("xk26", ["-1"])
    assert janus_done.kid_route("", ["xk22"]) == ("xk22", [])
    assert janus_done.kid_route("i9", ["xk20"]) == ("i9", ["xk20"])  # other parent: untouched
    assert janus_done.kid_route("xk87", []) == ("xk87", [])


def test_toggl_subproject_maps_to_xk87_plus_tag(jm):
    import mcp.toggl_server.config as tcfg
    assert tcfg.split_subproject("xk20") == ("xk87", "xk20")
    assert tcfg.with_subproject_tag("xk26", ["-1"]) == ["-1", "xk26"]
    assert tcfg.with_subproject_tag("xk22", ["xk22"]) == ["xk22"]
    assert tcfg.with_subproject_tag("i9", None) is None
    assert jm._resolve_project("@xk22") == (tcfg.PROJECT_MAP["xk87"], "xk87")


def test_untagged_math_asks_which_kid_when_client_can_answer(jm, monkeypatch):
    """JM 2026-11-07: math / english / 中文 route by kid tag, or ask."""
    seen: list = []
    _wire(jm, monkeypatch, [], seen)
    monkeypatch.setattr(jm, "_done_path", lambda *a, **k: jm.janus_done.TIME)
    r = jm.log_entry("43", "math", 26, "xk87", tags=[], kid_ask=True)
    assert r.get("needs_kid") and "Theo" in r["prompt"] and seen == []
    r = jm.log_entry("43", "math", 26, "xk87", tags=[], kid_ask=True, kid="20")
    assert r["ok"] and seen == ["math 1500-1530 @xk20 #xk20"]


def test_untagged_math_from_old_client_is_not_asked(jm, monkeypatch):
    """The iOS app predates needs_kid: without kid_ask it logs as before,
    instead of reading an unknown answer as success."""
    seen: list = []
    _wire(jm, monkeypatch, [], seen)
    monkeypatch.setattr(jm, "_done_path", lambda *a, **k: jm.janus_done.TIME)
    r = jm.log_entry("44", "math", 26, "xk87", tags=[])
    assert not r.get("needs_kid") and seen == ["math 1500-1530 @xk87"]


def test_bad_kid_answer_logs_nothing(jm, monkeypatch):
    seen: list = []
    _wire(jm, monkeypatch, [], seen)
    monkeypatch.setattr(jm, "_done_path", lambda *a, **k: jm.janus_done.TIME)
    r = jm.log_entry("45", "math", 26, "xk87", tags=[], kid_ask=True, kid="40")
    assert not r["ok"] and seen == []


def test_untagged_nickname_entry_logs_to_that_kid(jm, monkeypatch):
    """JM 2026-11-07: "熙熙" is Rori; her minutes go to xk26 untagged."""
    seen: list = []
    _wire(jm, monkeypatch, [], seen)
    r = jm.log_entry("46", "熙熙", 15, "", tags=[])
    assert r["ok"] and not r.get("needs_points")
    assert seen == ["熙熙 1500-1530 @xk26"]


def test_nickname_gap_fill_files_under_xk87_with_kid_tag(jm, monkeypatch):
    """A bare "熙熙" gap fill used to create a project-less entry."""
    calls = {}
    def fake_create(desc, start, stop, dur, project_id=None, tags=None, **kw):
        calls.update(desc=desc, pid=project_id, tags=tags)
        return {"id": 1}
    monkeypatch.setattr(jm.toggl_api, "create_entry", fake_create)
    r = jm.fill_gap("熙熙", "16:42", "16:57")
    assert r["ok"], r
    assert calls == {"desc": "熙熙", "pid": jm.PROJECT_MAP["xk87"], "tags": ["xk26"]}


@pytest.fixture
def zh(jm, monkeypatch, tmp_path):
    """new-notes, its gate and the pending file in a tmp dir; fake creates."""
    import error_notes
    notes = tmp_path / "new-notes.md"
    monkeypatch.setattr(error_notes, "NEW_NOTES", notes)
    monkeypatch.setattr(error_notes, "STATE", tmp_path / "error-notes.json")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    made = []
    monkeypatch.setattr(jm.toggl_api, "create_entry", lambda *a, **k: made.append((a, k)) or {"id": 71})
    monkeypatch.setattr(jm.toggl_api, "start_timer", lambda *a, **k: made.append((a, k)) or {"id": 72})
    return made, notes


def test_fill_gap_creates_zhongwen_without_a_kid_and_notes_it(jm, zh):
    """JM 2026-12-29: "make this a warning that comes into new-notes rather
    than a blocking error". A caller with no dialog (an older iOS build, a
    queued offline write) gets the entry and the new-notes line."""
    made, notes = zh
    r = jm.fill_gap("中文", "16:00", "16:30")
    assert r["ok"] and "kid_warn" not in r and "new-notes" in r["warning"]
    assert len(made) == 1
    line, = notes.read_text().splitlines()
    assert line.startswith("janus needs you ") and "16:00-16:30" in line and "#xk20 (Theo)" in line
    assert jm.fill_gap("中文", "", "")["ok"] and len(made) == 2          # start-now form
    # A kid named: no warning at all.
    for kw in ({"tags": "#xk22"}, {"project": "xk20"}):
        r = jm.fill_gap("中文", "17:00", "17:30", **kw)
        assert r["ok"] and "warning" not in r and "kid_warn" not in r
    assert "warning" not in jm.fill_gap("math", "16:00", "16:30")      # 中文 only
    assert len(notes.read_text().splitlines()) == 2


def test_fill_gap_for_a_client_with_a_dialog_asks_and_holds_the_note(jm, zh, monkeypatch):
    made, notes = zh
    r = jm.fill_gap("中文", "16:00", "16:30", tags=["xk26"], kid_ask=True)   # Rori is not a 中文 kid
    assert r["ok"] and r["kid_warn"]["id"] == "71" and "Theo" in r["kid_warn"]["prompt"]
    assert [k["code"] for k in r["kid_warn"]["kids"]] == ["xk20", "xk22"]
    assert not notes.exists()
    # Theo: the tag is added to what the entry has, and no note is ever written.
    updates = []
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **k: [{"id": 71, "description": "中文", "tags": ["xk26"]}])
    monkeypatch.setattr(jm.toggl_api, "update_entry", lambda eid, **f: updates.append((eid, f)))
    assert jm.kid_tag("71", "xk20") == {"ok": True, "msg": "中文 → #xk20 (Theo)"}
    assert updates == [(71, {"tags": ["xk26", "xk20"]})]
    monkeypatch.setattr(jm.janus_done, "ZHONGWEN_GRACE", 0.0)
    assert jm.janus_done.zhongwen_sweep() == 0 and not notes.exists()


def test_dismissing_the_dialog_writes_the_note_and_so_does_silence(jm, zh, monkeypatch):
    made, notes = zh
    jm.fill_gap("中文", "16:00", "16:30", kid_ask=True)
    assert jm.kid_tag("71", None)["ok"]
    assert len(notes.read_text().splitlines()) == 1
    assert jm.kid_tag("71", None)["ok"] and len(notes.read_text().splitlines()) == 1   # once
    # Page closed before any answer: the grace runs out, the note is written.
    jm.fill_gap("中文", "", "", kid_ask=True)
    assert jm.janus_done.zhongwen_sweep() == 0
    monkeypatch.setattr(jm.janus_done, "ZHONGWEN_GRACE", 0.0)
    assert jm.janus_done.zhongwen_sweep() == 1 and len(notes.read_text().splitlines()) == 2


def test_a_pick_that_cannot_be_applied_says_so_and_notes(jm, zh, monkeypatch):
    made, notes = zh
    jm.fill_gap("中文", "16:00", "16:30", kid_ask=True)
    monkeypatch.setattr(jm.toggl_api, "get_entries", lambda **k: [])     # replaced since
    r = jm.kid_tag("71", "xk22")
    assert not r["ok"] and "not tagged" in r["error"]
    assert len(notes.read_text().splitlines()) == 1
    assert not jm.kid_tag("71", "xk26")["ok"]                           # Rori is not offered


def test_command_bar_passes_the_marker_on_as_kid_warn(jm, monkeypatch):
    seen = {}

    class P:
        returncode = 0
        stdout = "Started: 中文 → xk87 [id:9] ⚠ 中文: no kid tag [kid:9]\n"
        stderr = ""
    monkeypatch.setattr(jm.subprocess, "run", lambda *a, **k: seen.update(env=k.get("env")) or P())
    r = jm._run_tg_cmd("中文", kid_ask=True)
    assert seen["env"]["JM_KID_DIALOG"] == "1"
    assert r["ok"] and r["msg"] == "Started: 中文 → xk87 [id:9]" and r["kid_warn"]["id"] == "9"
    jm._run_tg_cmd("中文")
    assert seen["env"] is None                                           # tg-fast notes it itself


def test_run_command_reports_a_tg_fast_refusal_as_an_error(jm, monkeypatch):
    """tg-fast prints "err: ..." and exits 0. The command bar used to show
    that as success ("err: ... ✓", headless Chrome 2026-12-29) and clear the
    typed text."""
    class P:
        returncode = 0
        stdout = "err: tg-fast could not reach Toggl\n"
        stderr = ""
    monkeypatch.setattr(jm.subprocess, "run", lambda *a, **k: P())
    assert jm._run_tg_cmd("lego") == {"ok": False, "error": "tg-fast could not reach Toggl"}
    P.stdout = "Started: lego → xk87 [id:1]\n"
    assert jm._run_tg_cmd("lego") == {"ok": True, "msg": "Started: lego → xk87 [id:1]"}
