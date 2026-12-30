"""Running-entry notation "835-" (Todoist 6jGjVHgP42FPh28c, 2026-12-28).

JM: "notation for currently running events (ie 835- ) seems to be misparsed".
Every pattern in tg-fast wanted four digits, so "835- lego" started a timer
NOW named "835- lego". HMM- and HHMM- both mean "started then, still running".
Toggl is never reached: the cmd_* functions are replaced.
"""
import importlib.util
from pathlib import Path

import pytest

SRC = Path(__file__).parent / "tg-fast.py"


def _mod(monkeypatch):
    spec = importlib.util.spec_from_file_location("tg_fast_rn", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []
    monkeypatch.setattr(mod, "cmd_backdated", lambda b, d, p, t: calls.append(("back", b, d, p, t)) or "ok")
    monkeypatch.setattr(mod, "cmd_start", lambda d, p, t: calls.append(("start", d, p, t)) or "ok")
    monkeypatch.setattr(mod, "cmd_create_range", lambda d, p, t, s, e: calls.append(("range", d, p, t, s, e)) or "ok")
    monkeypatch.setattr(mod, "cmd_retime_running", lambda b: calls.append(("retime", b)) or "ok")
    return mod, calls


@pytest.mark.parametrize("text", [
    "835- lego", "0835- lego", "835 - lego", "835-lego",
    "lego 835-", "lego 0835-", "lego 835 -", "lego 835 - ",
])
def test_open_start_with_description_backdates(monkeypatch, text):
    mod, calls = _mod(monkeypatch)
    mod._process_entry(text)
    assert calls == [("back", "0835", "lego", "xk87", [])], (text, calls)   # lego is an xk87 shortcode


def test_open_start_keeps_project_and_tags(monkeypatch):
    mod, calls = _mod(monkeypatch)
    mod._process_entry("835 - 中文 @xk87 #xk22")
    assert calls == [("back", "0835", "中文", "xk87", ["xk22"])]
    calls.clear()
    mod._process_entry("lego 835- @xk87")
    assert calls == [("back", "0835", "lego", "xk87", [])]


@pytest.mark.parametrize("text", ["835-", "0835-", "835 - ", "835 -"])
def test_bare_open_start_retimes_the_running_entry(monkeypatch, text):
    """No description: the time belongs to what is running now. It used to
    start a new timer named "835-"."""
    mod, calls = _mod(monkeypatch)
    mod._process_entry(text)
    assert calls == [("retime", "0835")], (text, calls)


def test_three_digit_leading_range_is_a_range(monkeypatch):
    mod, calls = _mod(monkeypatch)
    mod._process_entry("835-915 lego")
    assert calls == [("range", "lego", "xk87", [], "08:35", "09:15")]


@pytest.mark.parametrize("text,want", [
    ("860- lego", ("start", "860- lego", "", [])),       # not a time: stays a name
    ("100 pushups", ("start", "100 pushups", "", [])),   # three digits, no dash
])
def test_non_times_still_start_a_timer(monkeypatch, text, want):
    mod, calls = _mod(monkeypatch)
    mod._process_entry(text)
    assert calls == [want]


def test_open_start_refused_on_a_past_day(monkeypatch):
    mod, calls = _mod(monkeypatch)
    import datetime as dt
    monkeypatch.setattr(mod, "_DATE_OVERRIDE", dt.date(2026, 12, 1))
    assert mod._process_entry("835-").startswith("err")
    assert mod._process_entry("835- lego").startswith("err")
    assert calls == []


# ── cmd_retime_running against a fake Toggl ─────────────────────────────────

class _FakeApi:
    def __init__(self):
        self.updated, self.trimmed = [], []

    def trim_range(self, start, end, exclude_ids=None):
        self.trimmed.append((start, end, set(exclude_ids or ())))
        return []

    def update_entry(self, entry_id, **fields):
        self.updated.append((entry_id, fields))
        return {"id": entry_id, **fields}


def _real(monkeypatch, current, now_hm=(9, 0)):
    spec = importlib.util.spec_from_file_location("tg_fast_rn2", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import datetime as dt
    import json
    api = _FakeApi()
    now = dt.datetime(2026, 12, 28, *now_hm, tzinfo=mod._tz())
    monkeypatch.setattr(mod, "_toggl_api", lambda: api)
    monkeypatch.setattr(mod, "_now", lambda: now)
    monkeypatch.setattr(mod, "_run_cli", lambda *a: json.dumps(current) if a[:1] == ("current",) else "")
    monkeypatch.setattr(mod, "_update_cache", lambda *a, **k: None)
    return mod, api, now


def test_retime_running_moves_the_start_and_keeps_it_running(monkeypatch):
    cur = {"id": 77, "description": "lego", "start": "2026-12-28T08:50:00-08:00", "duration": -1}
    mod, api, now = _real(monkeypatch, cur)
    out = mod.cmd_retime_running("0835")
    assert not out.startswith("err"), out
    (eid, fields), = api.updated
    start = now.replace(hour=8, minute=35)
    assert eid == 77 and fields["start"] == start.isoformat()
    assert fields["duration"] == -int(start.timestamp())   # Toggl's live-entry shape
    assert "stop" not in fields
    # MECE: the minutes it now covers are cleared, the entry itself excluded.
    assert api.trimmed and api.trimmed[0][0] == start and 77 in api.trimmed[0][2]


def test_retime_running_refuses_a_future_start_and_no_timer(monkeypatch):
    cur = {"id": 77, "description": "lego", "start": "2026-12-28T08:50:00-08:00", "duration": -1}
    mod, api, _ = _real(monkeypatch, cur)
    assert mod.cmd_retime_running("0930").startswith("err")
    mod, api2, _ = _real(monkeypatch, {})
    assert mod.cmd_retime_running("0835").startswith("err")
    assert api.updated == [] and api2.updated == []


# ── a #tag typed after the time (2026-12-29) ────────────────────────────────

@pytest.mark.parametrize("text,want", [
    # Seen in tmux against a fake Toggl: "lego 835-915 #xk22" started a timer
    # NOW named "lego 835-915". Only a trailing @code was peeled off before
    # the time patterns ran, so a trailing #tag hid the time from all of them.
    ("中文 835- #xk22", ("back", "0835", "中文", "xk87", ["xk22"])),
    ("中文 0835 #xk22", ("back", "0835", "中文", "xk87", ["xk22"])),
    ("lego 835- @xk87 #-1 #deep", ("back", "0835", "lego", "xk87", ["-1", "deep"])),
    ("lego 835-915 #xk22", ("range", "lego", "xk87", ["xk22"], "08:35", "09:15")),
    ("lego 0835-0915 @xk87 #xk22", ("range", "lego", "xk87", ["xk22"], "08:35", "09:15")),
    ("0835-0915 lego #xk22", ("range", "lego", "xk87", ["xk22"], "08:35", "09:15")),
    # No time: still a plain start, tag kept.
    ("中文 #xk22", ("start", "中文", "xk87", ["xk22"])),
])
def test_tag_after_the_time_keeps_the_time(monkeypatch, text, want):
    mod, calls = _mod(monkeypatch)
    mod._process_entry(text)
    assert calls == [want], (text, calls)


# ── 中文 with no kid: created, then a warning (6jGjVHcR6cf4fP36, 2026-12-29) ──
# A refusal for one day. JM 2026-12-29: "make this a warning that comes into
# new-notes rather than a blocking error, and wherever I input it there
# should be a dismissable dialog".

def _zh(monkeypatch, tmp_path, out="Started: 中文 → xk87 [id:55]"):
    import error_notes
    mod, calls = _mod(monkeypatch)
    for fn in ("cmd_backdated", "cmd_start", "cmd_create_range"):
        monkeypatch.setattr(mod, fn, lambda *a, _fn=fn: calls.append(_fn) or out)
    notes = tmp_path / "new-notes.md"
    monkeypatch.setattr(error_notes, "NEW_NOTES", notes)
    monkeypatch.setattr(error_notes, "STATE", tmp_path / "error-notes.json")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("JM_KID_DIALOG", raising=False)
    return mod, calls, notes


@pytest.mark.parametrize("text", [
    "中文", "中文 835-", "835- 中文", "中文 0900-0930", "中文 @xk87", "中文 #xk26", "中文 #-1",
])
def test_zhongwen_without_a_kid_is_created_and_noted(monkeypatch, tmp_path, text):
    mod, calls, notes = _zh(monkeypatch, tmp_path)
    out = mod._process_entry(text)
    assert len(calls) == 1, (text, calls)                       # created, not refused
    assert out.startswith("Started: 中文") and "no kid tag" in out and "new-notes" in out
    line, = notes.read_text().splitlines()
    assert line.startswith("janus needs you ") and "中文" in line and "#xk20 (Theo) or #xk22 (Ren)" in line
    assert not (tmp_path / "jm" / "zhongwen-pending.json").exists()


def test_zhongwen_for_a_caller_with_a_dialog_marks_the_line_and_holds_the_note(monkeypatch, tmp_path):
    import json
    import janus_done
    mod, calls, notes = _zh(monkeypatch, tmp_path)
    monkeypatch.setenv("JM_KID_DIALOG", "1")
    out = mod._process_entry("中文")
    assert janus_done.ZHONGWEN_MARK_RE.search(out).group(1) == "55"
    assert out.endswith("[kid:55]") and not notes.exists()
    assert list(json.loads((tmp_path / "jm" / "zhongwen-pending.json").read_text())) == ["55"]
    # Nobody answers: the next tg-fast run after the grace writes the note.
    assert janus_done.zhongwen_sweep() == 0 and not notes.exists()
    monkeypatch.setattr(janus_done, "ZHONGWEN_GRACE", 0.0)
    mod._process_entry("lego")
    assert "中文" in notes.read_text() and len(notes.read_text().splitlines()) == 1


def test_zhongwen_that_was_not_created_says_nothing(monkeypatch, tmp_path):
    mod, calls, notes = _zh(monkeypatch, tmp_path, out="err: AM overwrite")
    assert mod._process_entry("中文 0900-0930") == "err: AM overwrite"
    assert not notes.exists()


def test_two_untagged_zhongwen_are_two_notes(monkeypatch, tmp_path):
    """error_notes folds digits, so a second 中文 used to be 'the same line'."""
    import janus_done
    mod, calls, notes = _zh(monkeypatch, tmp_path)
    stamps = iter(["12-29 16:35 (中文)", "12-29 17:40 (中文)"])
    monkeypatch.setattr(janus_done, "zhongwen_stamp", lambda what="": next(stamps))
    mod._process_entry("中文"); mod._process_entry("中文")
    assert len(notes.read_text().splitlines()) == 2


@pytest.mark.parametrize("text,want", [
    ("中文 #xk22", ("start", "中文", "xk87", ["xk22"])),
    ("中文 @xk20", ("start", "中文", "xk20", [])),
    ("中文 835- #xk20", ("back", "0835", "中文", "xk87", ["xk20"])),
    ("中文 0900-0930 #xk22", ("range", "中文", "xk87", ["xk22"], "09:00", "09:30")),
    ("math", ("start", "math", "xk87", [])),            # the rule is 中文 only
])
def test_zhongwen_with_a_kid_goes_through(monkeypatch, text, want):
    mod, calls = _mod(monkeypatch)
    mod._process_entry(text)
    assert calls == [want], (text, calls)
