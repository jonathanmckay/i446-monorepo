"""Selection generalized beyond calendar events to real Toggl entries and
untracked gaps (user request 2026-07-17: "can we make it so that I can select
toggl time entries as well?" / "I want to be able to select empty components
and fill th[em] with a time entry").

STATE.visible_events / STATE.event_sel are now a discriminated union of THREE
kinds, all cycled by the same Tab/Shift-Tab/Down/Up ring and acted on by the
same Enter key:
  - a raw gcal event dict (no "kind" key — exactly the original shape, so
    every pre-existing event-cursor test/call site keeps working untouched)
  - {"kind": "entry", start_dt, entry_ids, raw_desc, project_id} — a real
    tracked Toggl entry (or a merged span of several same-desc ones). Enter
    loads its description (+ @code) into the input line and arms
    STATE.edit_target; the NEXT Enter applies the (possibly retyped) text as
    an update to every entry_id in the span, rather than falling through to
    the normal create/start path.
  - {"kind": "empty", start_dt, dur_min} — an untracked gap. Enter prefills a
    ready-made "HHMM-HHMM " range and lets the ORDINARY typed-command path
    (already handles "<desc> <start>-<end> @<project>") create it — no new
    backend at all.
"""
import datetime as dtm
import importlib.util
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
TZ = ZoneInfo("America/Los_Angeles")


def _load_tui():
    spec = importlib.util.spec_from_file_location("janus_entrysel", HERE / "janus.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["janus_entrysel"] = mod
    spec.loader.exec_module(mod)
    return mod


_KEY_ALIASES = {"enter": "c-m", "tab": "c-i"}


def _binding(mod, key):
    canon = _KEY_ALIASES.get(key, key)
    hits = [b for b in mod.kb.bindings if b.keys == (canon,)]
    assert hits, f"no binding for {key!r}"
    return hits[0]


class _FakeApp:
    def create_background_task(self, coro):
        coro.close()  # never awaited in tests; close to avoid warnings

    def invalidate(self):
        pass


class _FakeEvent:
    app = _FakeApp()


def _midnight():
    return dtm.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)


def _entry(desc, start, end, project_id=None, running=False, id=1):
    return {"start_dt": start, "end_dt": end, "desc": desc,
            "project_id": project_id, "running": running, "id": id}


def _setup_common(mod):
    mod.STATE.current_known = True
    mod.STATE.current = None
    mod.STATE.entries_known = True
    mod.STATE.block_points = {}
    mod.STATE.day_offset = 0
    mod.STATE.events = []
    mod.STATE.visible_events = []
    mod.STATE.event_sel = None
    mod.STATE.edit_target = None


# ─── _sel_key / prefill / parse helpers ─────────────────────────────────────

def test_sel_key_for_raw_event_matches_event_key():
    mod = _load_tui()
    today = _midnight()
    ev = {"start_dt": today.replace(hour=9), "title": "standup"}
    assert mod._sel_key(ev) == mod._event_key(ev)


def test_sel_key_kinds_never_collide():
    mod = _load_tui()
    today = _midnight()
    ev = {"start_dt": today.replace(hour=9), "title": "standup"}
    entry = {"kind": "entry", "start_dt": today.replace(hour=9), "entry_ids": [1]}
    empty = {"kind": "empty", "start_dt": today.replace(hour=9)}
    keys = {mod._sel_key(ev), mod._sel_key(entry), mod._sel_key(empty)}
    assert len(keys) == 3


def test_entry_edit_prefill_includes_project_code():
    mod = _load_tui()
    item = {"raw_desc": "carolina 1|1", "project_id": mod.PROJECT_MAP["i9"]}
    assert mod._entry_edit_prefill(item) == "carolina 1|1 @i9"


def test_entry_edit_prefill_omits_bare_at_when_no_project():
    mod = _load_tui()
    item = {"raw_desc": "unsorted thing", "project_id": None}
    prefill = mod._entry_edit_prefill(item)
    assert prefill == "unsorted thing"
    assert "@" not in prefill


def test_empty_gap_prefill_is_time_range_with_trailing_space():
    mod = _load_tui()
    today = _midnight()
    item = {"start_dt": today.replace(hour=10), "dur_min": 60}
    assert mod._empty_gap_prefill(item) == "1000-1100 "


def test_parse_edit_text_splits_trailing_code():
    mod = _load_tui()
    assert mod._parse_edit_text("carolina 1:1 sync @i9") == ("carolina 1:1 sync", "i9", None, [])


def test_parse_edit_text_no_code():
    mod = _load_tui()
    assert mod._parse_edit_text("just a rename") == ("just a rename", None, None, [])


# ─── Registration: real entries + gaps become selectable ───────────────────

def test_render_morning_registers_real_entry_as_selectable():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [_entry("carolina 1|1", today.replace(hour=8),
                                today.replace(hour=8, minute=30), id=101)]
    mod.view_now = lambda: today.replace(hour=12, minute=5)  # 未 current -> 巳 is a past block
    mod.render_morning()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    assert any(it["entry_ids"] == [101] and it["raw_desc"] == "carolina 1|1" for it in entries)


def test_merged_contiguous_same_desc_entries_carry_all_ids():
    """Two real Toggl entries that happen to share a description and be
    contiguous render as ONE row (existing merge behavior) — an edit on that
    row must apply to BOTH underlying entries, not an arbitrary first/last."""
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [
        _entry("0l", today.replace(hour=8), today.replace(hour=8, minute=15), id=201),
        _entry("0l", today.replace(hour=8, minute=15), today.replace(hour=8, minute=30), id=202),
    ]
    mod.view_now = lambda: today.replace(hour=12, minute=5)
    mod.render_morning()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    matches = [it for it in entries if set(it["entry_ids"]) == {201, 202}]
    assert matches, f"expected one merged row carrying both ids, got {entries!r}"


def test_merged_gapless_entries_are_marked_contiguous():
    """Regression (2026-09-10): "select a generic placeholder from janus,
    and try and edit it, it doesn't pull in the time for that placeholder."
    Two back-to-back same-desc entries (the common shape for a recurring
    filler like "generic placeholder", started right as the previous one
    stopped) merge into one row -- that merge must be marked "contiguous"
    since there's exactly one well-defined span to retime."""
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [
        _entry("deep work", today.replace(hour=7, minute=41),
               today.replace(hour=7, minute=48), id=201),
        _entry("deep work", today.replace(hour=7, minute=48),
               today.replace(hour=7, minute=49), id=202),
    ]
    mod.view_now = lambda: today.replace(hour=12, minute=5)
    mod.render_morning()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    match = next(it for it in entries if set(it["entry_ids"]) == {201, 202})
    assert match["contiguous"] is True, (
        "a gapless merge must be marked contiguous so its time is retimeable")


def test_merged_entries_with_a_gap_are_not_contiguous():
    """Same desc, same block, but a real untracked (or other-content) gap
    between the two occurrences -- there is NOT one well-defined span to
    retime to, so this must stay marked non-contiguous."""
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [
        _entry("deep work", today.replace(hour=7, minute=0),
               today.replace(hour=7, minute=10), id=301),
        _entry("deep work", today.replace(hour=7, minute=40),
               today.replace(hour=7, minute=50), id=302),
    ]
    mod.view_now = lambda: today.replace(hour=12, minute=5)
    mod.render_morning()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    match = next(it for it in entries if set(it["entry_ids"]) == {301, 302})
    assert match["contiguous"] is False, (
        "a merge spanning a real gap must not be marked contiguous")


def test_entry_edit_prefill_includes_time_for_contiguous_merge():
    """The actual bug: entry_ids length > 1 used to blank the prefill's time
    unconditionally, even for a gapless (contiguous) merge. (Since
    2026-09-28 a placeholder prefills the time ALONE — the description is
    what the user is about to replace — so the assertion is on the range
    being present, not the old "desc range" form.)"""
    mod = _load_tui()
    today = _midnight()
    item = {"raw_desc": "generic placeholder", "project_id": None,
            "entry_ids": [201, 202], "contiguous": True,
            "start_dt": today.replace(hour=7, minute=41), "dur_min": 8}
    assert mod._entry_edit_prefill(item) == "0741-0749 "
    item["raw_desc"] = "ibx i9"
    assert mod._entry_edit_prefill(item) == "ibx i9 0741-0749"


def test_entry_edit_prefill_omits_time_for_gapped_merge():
    """Regression guard: a merge that spans a real gap must still show no
    time (unchanged behavior) -- only gaplessness unlocks the prefill."""
    mod = _load_tui()
    today = _midnight()
    item = {"raw_desc": "generic placeholder", "project_id": None,
            "entry_ids": [301, 302], "contiguous": False,
            "start_dt": today.replace(hour=7), "dur_min": 10}
    assert mod._entry_edit_prefill(item) == "generic placeholder"


def test_enter_with_armed_edit_time_range_on_contiguous_merged_row_is_allowed():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [201, 202], "date": today.date(), "contiguous": True}
    mod.input_buffer.text = "0741-0749"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "merged" not in mod.STATE.flash
    assert "0741-0749" in mod.STATE.flash


def test_apply_edit_time_range_on_contiguous_merge_collapses_to_first_and_deletes_rest(monkeypatch):
    """The full end-to-end fix: retiming a contiguous multi-id row must not
    loop update_entry with the SAME new range over every id (that would
    leave duplicate overlapping entries) -- it applies the new span to the
    first id and deletes the rest."""
    mod = _load_tui()
    today = _midnight()
    calls = []

    class _FakeToggl:
        def trim_range(self, start_dt, end_dt, exclude_ids=None):
            calls.append(("trim", start_dt, end_dt, exclude_ids))
            return []

        def update_entry(self, entry_id, **fields):
            calls.append(("update", entry_id, fields))

        def delete_entry(self, entry_id):
            calls.append(("delete", entry_id))

    monkeypatch.setattr(mod, "toggl_api", _FakeToggl())
    monkeypatch.setattr(mod, "fetch_current", lambda *a, **k: None)
    monkeypatch.setattr(mod, "fetch_today", lambda *a, **k: None)

    mod.STATE.edit_target = {"ids": [201, 202], "date": today.date(), "contiguous": True}
    mod.input_buffer.text = "0741-0749"
    _binding(mod, "enter").handler(_CapturingEvent())

    updates = [c for c in calls if c[0] == "update"]
    deletes = [c for c in calls if c[0] == "delete"]
    assert len(updates) == 1 and updates[0][1] == 201, (
        f"exactly one update, on the first id, expected: {calls!r}")
    assert deletes == [("delete", 202)], (
        f"every OTHER id must be deleted, not also updated: {calls!r}")


def test_render_morning_registers_gap_as_selectable_empty():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [_entry("kids out the door", today.replace(hour=8),
                                today.replace(hour=8, minute=15), id=301)]
    mod.view_now = lambda: today.replace(hour=12, minute=5)
    mod.render_morning()
    empties = [it for it in mod.STATE.visible_events if it.get("kind") == "empty"]
    assert empties, "an untracked >= GAP_MIN stretch must register as a selectable empty item"


def test_sleep_synthetic_pick_is_not_selectable():
    """_block_sleep_item has no real Toggl id behind it — must never become
    an "entry" selection target (there's nothing to update_entry on)."""
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [_entry("睡觉", today.replace(hour=0),
                                today.replace(hour=6, minute=30), id=401)]
    mod.view_now = lambda: today.replace(hour=12, minute=5)
    mod.render_morning()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    assert not any(it.get("raw_desc") == "睡觉" and 401 not in it.get("entry_ids", [])
                   for it in entries)


def test_running_entry_is_selectable():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    start = today.replace(hour=9, minute=2)
    now = today.replace(hour=9, minute=10)
    mod.STATE.entries = [_entry("0t", start, now, running=True, id=501)]
    mod.STATE.current = {"start": start.isoformat(), "description": "0t", "project_id": None}
    mod.view_now = lambda: now
    mod.render_focus_compact()
    entries = [it for it in mod.STATE.visible_events if it.get("kind") == "entry"]
    assert any(it["entry_ids"] == [501] for it in entries), \
        "the live running row must be selectable for edit too, not just completed entries"


# ─── Highlight styling ───────────────────────────────────────────────────────

def test_selected_entry_row_gets_full_row_background_band():
    mod = _load_tui()
    today = _midnight()
    # A decoy at the block's own :00 (2026-08-06: the chronologically-first
    # real entry now rides the header — see test_janus_compact_blocks.py's
    # widened header-promotion rule) keeps "carolina" itself as an ordinary
    # BODY row, which is what this test is actually about: an isolated,
    # separately-styled time fragment on a body row, not the header's fused
    # `blk_name + time` fragment.
    decoy = {"start_dt": today.replace(hour=8), "time_str": "08:00", "label": "standup",
             "style": "", "dur_min": 10, "entry_ids": [0], "raw_desc": "standup",
             "project_id": None}
    pick = {"start_dt": today.replace(hour=9), "time_str": "09:00", "label": "carolina 1|1 · i9",
            "style": "fg:#2979ff", "dur_min": 15, "entry_ids": [1], "raw_desc": "carolina 1|1",
            "project_id": None}
    mod.STATE.event_sel = mod._sel_key({"kind": "entry", "start_dt": pick["start_dt"], "entry_ids": [1]})
    frags = mod._compact_block_lines("巳", 8, [decoy, pick], 0, "", max_rows=8, track_selection=True)
    assert any(s == "class:selected_accent" and t.strip() == "09:00" for s, t, *_ in frags)
    assert any("bg:#3a3a3a" in s and "carolina" in t for s, t, *_ in frags)
    assert any(s == "class:selected_bg" for s, t, *_ in frags)
    assert not any("reverse" in s for s, t, *_ in frags)


def test_selection_of_entry_row_never_shifts_horizontal_position():
    mod = _load_tui()
    today = _midnight()
    pick = {"start_dt": today.replace(hour=9), "time_str": "09:00", "label": "carolina 1|1 · i9",
            "style": "fg:#2979ff", "dur_min": 15, "entry_ids": [1], "raw_desc": "carolina 1|1",
            "project_id": None}
    mod.STATE.event_sel = None
    unselected = "".join(t for _, t, *_ in mod._compact_block_lines("巳", 8, [pick], 0, "",
                                                                  max_rows=8, track_selection=True))
    mod.STATE.event_sel = mod._sel_key({"kind": "entry", "start_dt": pick["start_dt"], "entry_ids": [1]})
    selected = "".join(t for _, t, *_ in mod._compact_block_lines("巳", 8, [pick], 0, "",
                                                               max_rows=8, track_selection=True))
    assert selected == unselected, "highlighting must not change any character or width, only color"


def test_selected_gap_row_gets_highlight():
    mod = _load_tui()
    today = _midnight()
    gap = {"start_dt": today.replace(hour=9), "time_str": "09:00", "label": "",
          "style": "", "dur_min": 45, "is_gap": True}
    mod.STATE.event_sel = mod._sel_key({"kind": "empty", "start_dt": gap["start_dt"]})
    frags = mod._compact_block_lines("巳", 8, [gap], 0, "", max_rows=8, track_selection=True)
    assert any(s == "class:selected_bg" for s, t, *_ in frags)
    assert any(s == "class:selected_accent" for s, t, *_ in frags)


# ─── Enter handler: arm-edit / prefill-empty / apply-edit ───────────────────

def test_enter_on_selected_entry_arms_edit_and_prefills_input():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    item = {"kind": "entry", "start_dt": today.replace(hour=9), "entry_ids": [7],
            "raw_desc": "carolina 1|1", "project_id": mod.PROJECT_MAP["i9"]}
    mod.STATE.visible_events = [item]
    mod.STATE.event_sel = mod._sel_key(item)
    mod.input_buffer.text = ""
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.event_sel is None
    assert mod.STATE.edit_target == {"ids": [7], "date": today.date(), "start_dt": today.replace(hour=9),
                                     "contiguous": True}
    assert mod.input_buffer.text == "carolina 1|1 @i9"


def test_enter_on_selected_empty_prefills_without_arming_edit():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    item = {"kind": "empty", "start_dt": today.replace(hour=14), "dur_min": 30}
    mod.STATE.visible_events = [item]
    mod.STATE.event_sel = mod._sel_key(item)
    mod.input_buffer.text = ""
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.event_sel is None
    assert mod.STATE.edit_target is None, "filling an empty slot must NOT arm an edit target"
    assert mod.input_buffer.text == "1400-1430 "


def test_enter_with_armed_edit_and_empty_text_cancels():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = ""
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "cancelled" in mod.STATE.flash


def test_enter_with_armed_edit_and_unknown_code_guesses_and_drops_target(monkeypatch):
    # 2026-11-12: an unmatched @code is guessed from the description (or
    # dropped), never rejected; the flash shows the substitution.
    mod = _load_tui()
    today = _midnight()
    known = next(iter(mod._known_project_codes()), None) or "i9"
    monkeypatch.setattr(mod, "_guess_project_code", lambda raw: known)
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "renamed thing @notarealcode"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None, \
        "the target is consumed unconditionally at the top -- an error must not resurrect it"
    assert "unknown project code" not in mod.STATE.flash
    assert f"@notarealcode→@{known}" in mod.STATE.flash


def test_enter_with_armed_edit_and_unguessable_code_drops_the_code_only(monkeypatch):
    mod = _load_tui()
    today = _midnight()
    monkeypatch.setattr(mod, "_guess_project_code", lambda raw: "")
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "renamed thing @notarealcode"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "unknown project code" not in mod.STATE.flash
    assert "@notarealcode→(dropped)" in mod.STATE.flash
    assert "renamed thing" in mod.STATE.flash, "the description edit still goes through"


def test_enter_with_armed_edit_and_valid_text_flashes_edit_command():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7, 8], "date": today.date()}
    mod.input_buffer.text = "carolina 1:1 sync @i9"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert mod.STATE.flash.startswith("$ edit carolina 1:1 sync @i9")


# ─── Open-ended ("HHMM-", blank end = now) retime of the running entry ─────
# (user request 2026-08-11: "bring in the start time, but end time should be
# blank, which implicitly means now" — replaces the old range-less prefill
# for a running row, which read exactly like starting a brand-new command)

def test_enter_on_selected_running_entry_prefills_open_ended_range():
    mod = _load_tui()
    today = _midnight()
    _setup_common(mod)
    item = {"kind": "entry", "start_dt": today.replace(hour=7, minute=0),
            "entry_ids": [9], "raw_desc": "eat", "project_id": None,
            "dur_min": 5, "running": True}
    mod.STATE.visible_events = [item]
    mod.STATE.event_sel = mod._sel_key(item)
    mod.input_buffer.text = ""
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target == {"ids": [9], "date": today.date(), "start_dt": today.replace(hour=7, minute=0),
                                     "contiguous": True}
    assert mod.input_buffer.text == "eat 0700-"


def test_open_ended_edit_on_a_non_running_entry_reopens_it():
    """Was: rejected as a fat-finger guard ("open-ended time only applies to
    the running entry"). Since 2026-09-24 a dangling dash on a COMPLETED
    entry deliberately re-opens it as the running timer from that start
    (user report: "it gave me an error rather than just make that open
    ended time the current entry")."""
    mod = _load_tui()
    if dtm.datetime.now(TZ).hour < 8:
        import pytest
        pytest.skip("needs 07:00 to be in the past for a stable assert")
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [_entry("eat", today.replace(hour=7), today.replace(hour=7, minute=30),
                                id=9, running=False)]
    mod.STATE.entries_yday = []
    mod.STATE.edit_target = {"ids": [9], "date": today.date()}
    mod.input_buffer.text = "eat 0700-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "only applies to the running entry" not in mod.STATE.flash
    assert mod.STATE.flash.startswith("$ edit eat 0700-now")


def test_open_ended_edit_accepted_for_the_running_entry():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.entries = [_entry("eat", today.replace(hour=7), today.replace(hour=7, minute=5),
                                id=9, running=True)]
    mod.STATE.entries_yday = []
    mod.STATE.edit_target = {"ids": [9], "date": today.date()}
    mod.input_buffer.text = "eat 0700-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert mod.STATE.flash.startswith("$ edit eat")
    assert "0700-now" in mod.STATE.flash


# ─── Time-range retype retimes, doesn't pollute the description ────────────
# (user request 2026-07-18: "if I edit an event with a new time seris [sic]
# (i.e. hhmm-hhmm) it updates the time not the description")

def test_parse_edit_text_extracts_bare_time_range_leaves_desc_none():
    mod = _load_tui()
    desc, code, time_range, _tags = mod._parse_edit_text("0930-1000")
    assert desc is None, "a bare time range must not become the new description"
    assert code is None
    assert time_range == ("0930", "1000")


def test_parse_edit_text_extracts_time_range_alongside_desc_and_code():
    mod = _load_tui()
    desc, code, time_range, _tags = mod._parse_edit_text("carolina sync 0930-1000 @i9")
    assert desc == "carolina sync"
    assert code == "i9"
    assert time_range == ("0930", "1000")


# ─── Open-ended "HHMM-" retime (blank end = now) for the running entry ──────
# (user request 2026-08-11: editing the running entry's prefill should carry
# its start time with the end left blank, since "now" is implicit)

def test_parse_edit_text_extracts_open_ended_range_leaves_desc_none():
    mod = _load_tui()
    desc, code, time_range, _tags = mod._parse_edit_text("0700-")
    assert desc is None
    assert time_range == ("0700", None)


def test_parse_edit_text_extracts_open_ended_range_alongside_desc_and_code():
    mod = _load_tui()
    desc, code, time_range, _tags = mod._parse_edit_text("eat @hcb 0700-")
    assert desc == "eat"
    assert code == "hcb"
    assert time_range == ("0700", None)


def test_parse_edit_text_rejects_malformed_partial_end():
    """A dash followed by fewer than 4 digits (not open-ended, not a full
    range — e.g. a fat-fingered "0700-1" with two digits missing) must not
    be misread as either form; the text falls through untouched."""
    mod = _load_tui()
    desc, code, time_range, _tags = mod._parse_edit_text("eat 0700-1 more")
    assert time_range is None
    assert desc == "eat 0700-1 more"


def test_enter_with_armed_edit_bare_time_range_updates_time_only():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "0930-1000"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "0930-1000" in mod.STATE.flash
    assert "(desc unchanged)" in mod.STATE.flash


def test_enter_with_armed_edit_time_range_on_merged_row_is_refused():
    """A merged multi-entry row spanning a real gap has no single
    well-defined new time to retime ALL of them to -- must refuse, not
    silently corrupt one of them."""
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7, 8], "date": today.date()}
    mod.input_buffer.text = "0930-1000"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert "can't retime it" in mod.STATE.flash


def test_rejected_edit_restores_typed_text_and_explains_recovery():
    """Regression (2026-09-10): "can't retime a merged multi-entry row? I
    don't even know what that means, I wanted to add a time entry for
    740-750." The chokepoint clears edit_target AND wipes input_buffer
    (input_buffer.reset()) before this rejection ever fires, so a user who
    had a stale edit armed (an earlier, possibly-forgotten row selection)
    and just typed a plain new time range lost that text entirely, with a
    jargon error and no hint that retyping it would now work fine (the
    target is already cleared by the time the message shows). Every reject
    path here must restore the exact text so nothing is lost, and say so."""
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7, 8], "date": today.date()}
    mod.input_buffer.text = "0740-0750"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert mod.input_buffer.text == "0740-0750", (
        "the user's typed entry must not silently vanish on rejection")
    assert "press enter again" in mod.STATE.flash
    assert "merged multi-entry row" not in mod.STATE.flash, (
        "the message must not assume the user knows internal jargon")


# ─── Cancellation on day-nav / escape ───────────────────────────────────────

def test_escape_clears_armed_edit_and_resets_input():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "carolina 1|1 @i9"
    _binding(mod, "escape").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert mod.input_buffer.text == ""
    assert "cancelled" in mod.STATE.flash


def test_escape_clears_armed_selection_even_without_edit_target():
    mod = _load_tui()
    mod.STATE.edit_target = None
    mod.STATE.event_sel = ("event", "key")
    _binding(mod, "escape").handler(_FakeEvent())
    assert mod.STATE.event_sel is None


def test_day_back_clears_armed_edit_and_resets_input():
    mod = _load_tui()
    today = _midnight()
    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "carolina 1|1 @i9"
    mod.STATE.day_offset = 0
    _binding(mod, "c-left").handler(_FakeEvent())
    assert mod.STATE.edit_target is None
    assert mod.input_buffer.text == ""


# ─── MECE: a retimed entry must trim/split whatever it now overlaps ────────
# (user request 2026-07-19: "if I make an edit to time entries, I want to
# make sure the time entries for that period are MECE... shorten [an
# overlapping entry] to make room, or delete the old one if full overlap")

class _CapturingApp:
    """Unlike _FakeApp, actually RUNS the background coroutine (via
    asyncio.run) instead of discarding it — needed to verify what happens
    INSIDE _apply_edit_and_refresh, not just the synchronous setup before it."""

    def create_background_task(self, coro):
        import asyncio
        asyncio.run(coro)

    def invalidate(self):
        pass


class _CapturingEvent:
    def __init__(self):
        self.app = _CapturingApp()


def test_apply_edit_with_time_range_trims_before_updating(monkeypatch):
    mod = _load_tui()
    today = _midnight()
    calls = []

    class _FakeToggl:
        def trim_range(self, start_dt, end_dt, exclude_ids=None):
            calls.append(("trim", start_dt, end_dt, exclude_ids))
            return ["Trimmed: something"]

        def update_entry(self, entry_id, **fields):
            calls.append(("update", entry_id, fields))

    monkeypatch.setattr(mod, "toggl_api", _FakeToggl())
    monkeypatch.setattr(mod, "fetch_current", lambda *a, **k: None)
    monkeypatch.setattr(mod, "fetch_today", lambda *a, **k: None)

    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "0930-1000"
    _binding(mod, "enter").handler(_CapturingEvent())

    assert calls[0][0] == "trim"
    _, start_dt, end_dt, exclude_ids = calls[0]
    assert start_dt == today.replace(hour=9, minute=30)
    assert end_dt == today.replace(hour=10)
    assert exclude_ids == {7}, "the entry being retimed must not trim itself"
    assert calls[1] == ("update", 7, {"start": start_dt.isoformat(), "stop": end_dt.isoformat(),
                                       "duration": 1800})


def test_apply_edit_without_time_range_never_calls_trim(monkeypatch):
    mod = _load_tui()
    today = _midnight()
    calls = []

    class _FakeToggl:
        def trim_range(self, *a, **k):
            calls.append("trim")
            return []

        def update_entry(self, entry_id, **fields):
            calls.append(("update", entry_id, fields))

    monkeypatch.setattr(mod, "toggl_api", _FakeToggl())
    monkeypatch.setattr(mod, "fetch_current", lambda *a, **k: None)
    monkeypatch.setattr(mod, "fetch_today", lambda *a, **k: None)

    mod.STATE.edit_target = {"ids": [7], "date": today.date()}
    mod.input_buffer.text = "just a rename @i9"
    _binding(mod, "enter").handler(_CapturingEvent())

    assert "trim" not in calls, "a plain desc/project edit must not touch other entries at all"
    assert calls == [("update", 7, {"description": "just a rename", "project_id": mod.PROJECT_MAP["i9"]})]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))


# ─── Open-ended edit on a COMPLETED entry re-opens it (2026-09-24) ──────────
# Bug report: "when I tried to enter an open ended time (for current entry)
# in Janus it gave me an error rather than just make that open ended time
# the current entry". The old guard flashed "open-ended time only applies to
# the running entry"; a dangling "HHMM-" on a completed entry must instead
# turn it into the running timer from that start.

def _armed_completed_entry(mod, hour=9):
    today = _midnight()
    _setup_common(mod)
    mod.STATE.entries = [{"id": 7, "desc": "write", "project_id": None, "running": False,
                          "start_dt": today.replace(hour=hour),
                          "end_dt": today.replace(hour=hour, minute=30)}]
    mod.STATE.entries_yday = []
    mod.STATE.edit_target = {"ids": [7], "date": today.date(), "start_dt": today.replace(hour=9),
                                     "contiguous": True}
    return today


def test_open_ended_on_completed_entry_reopens_instead_of_rejecting():
    mod = _load_tui()
    now = dtm.datetime.now(TZ)
    if now.hour < 10:
        import pytest
        pytest.skip("needs 09:00 to be in the past for a stable assert")
    _armed_completed_entry(mod)
    mod.input_buffer.text = "write 0900-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert "only applies to the running entry" not in mod.STATE.flash
    assert mod.STATE.flash.startswith("$ edit write 0900-now"), mod.STATE.flash
    assert mod.STATE.edit_target is None


def test_open_ended_reopen_rejects_future_start():
    mod = _load_tui()
    now = dtm.datetime.now(TZ)
    if now.hour >= 22:
        import pytest
        pytest.skip("no future HHMM left today")
    _armed_completed_entry(mod)
    future = (now + dtm.timedelta(hours=1)).strftime("%H%M")
    mod.input_buffer.text = f"write {future}-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert "must be in the past" in mod.STATE.flash
    assert mod.input_buffer.text == f"write {future}-", "rejects must restore the typed text"


def test_open_ended_reopen_rejects_past_day():
    mod = _load_tui()
    today = _armed_completed_entry(mod)
    mod.STATE.edit_target = {"ids": [7], "date": (today - dtm.timedelta(days=1)).date(),
                             "contiguous": True}
    mod.input_buffer.text = "write 0900-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert "today's entries" in mod.STATE.flash


def test_open_ended_fields_null_stop_only_when_reopening():
    mod = _load_tui()
    start = _midnight().replace(hour=9)
    running = mod._open_ended_fields(start, reopen=False)
    assert running["duration"] == -int(start.timestamp()) and "stop" not in running
    reopened = mod._open_ended_fields(start, reopen=True)
    assert reopened["stop"] is None and reopened["start"] == start.isoformat()


def test_running_entry_open_ended_edit_still_allowed():
    """The pre-existing path (2026-08-11): retime the RUNNING entry's start."""
    mod = _load_tui()
    today = _armed_completed_entry(mod)
    mod.STATE.entries[0]["running"] = True
    mod.STATE.current = {"id": 7}
    mod.input_buffer.text = "write 0845-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.flash.startswith("$ edit write 0845-now"), mod.STATE.flash


# ── placeholder rows prefill the time only (user request 2026-09-28) ─────────

def _placeholder_item(mod, desc="generic placeholder", running=False, contiguous=True):
    today = _midnight()
    item = {"kind": "entry", "raw_desc": desc, "project_id": mod.PROJECT_MAP["infra"],
            "start_dt": today.replace(hour=7, minute=40), "entry_ids": [1],
            "contiguous": contiguous}
    if running:
        item["running"] = True
    else:
        item["dur_min"] = 56
    return item


def test_placeholder_prefill_is_time_range_only_with_trailing_space():
    mod = _load_tui()
    assert mod._entry_edit_prefill(_placeholder_item(mod)) == "0740-0836 "
    assert mod._entry_edit_prefill(_placeholder_item(mod, desc="?")) == "0740-0836 "


def test_placeholder_prefill_running_is_open_ended():
    mod = _load_tui()
    assert mod._entry_edit_prefill(_placeholder_item(mod, running=True)) == "0740- "


def test_placeholder_prefill_falls_back_to_full_form_without_a_range():
    mod = _load_tui()
    item = _placeholder_item(mod, contiguous=False)
    item["entry_ids"] = [1, 2]
    assert mod._entry_edit_prefill(item) == "generic placeholder @infra"


def test_non_placeholder_prefill_keeps_description_and_code():
    mod = _load_tui()
    assert mod._entry_edit_prefill(_placeholder_item(mod, desc="ibx i9")) == "ibx i9 @infra 0740-0836"


def test_placeholder_prefill_round_trips_through_parse_edit_text():
    """Typing the new description after the prefilled time must parse as a
    retime + rename + reproject in one submit."""
    mod = _load_tui()
    body, code, time_range, tags = mod._parse_edit_text("0740-0836 fix bike @家")
    assert (body, code, time_range, tags) == ("fix bike", "家", ("0740", "0836"), [])


def test_open_ended_edit_of_the_running_entry_rejects_a_past_day():
    """Bug 2026-10-24 ("nothing from janus made it to toggl from the last 40
    minutes"): in yesterday's view, "2112-" on the RUNNING timer retimed it to
    21:12 last night → now, and trim_range deleted everything in between
    (sleep, wake up, ibx, vibing, -1g, 0t). The completed-entry re-open path
    already refused a past day; the running entry has to as well."""
    mod = _load_tui()
    today = _armed_completed_entry(mod)
    mod.STATE.entries[0]["running"] = True
    mod.STATE.current = {"id": 7}
    mod.STATE.edit_target = {"ids": [7], "date": (today - dtm.timedelta(days=1)).date(),
                             "contiguous": True}
    mod.input_buffer.text = "write 2112-"
    _binding(mod, "enter").handler(_FakeEvent())
    assert "has to start today" in mod.STATE.flash, mod.STATE.flash
    assert not mod.STATE.flash.startswith("$ edit"), "the edit (and its trim) must not run"
    assert mod.input_buffer.text == "write 2112-", "rejects must restore the typed text"


def test_closed_range_on_a_past_day_still_allowed():
    mod = _load_tui()
    today = _armed_completed_entry(mod)
    mod.STATE.edit_target = {"ids": [7], "date": (today - dtm.timedelta(days=1)).date(),
                             "contiguous": True}
    mod.input_buffer.text = "write 2112-2132"
    _binding(mod, "enter").handler(_FakeEvent())
    assert mod.STATE.flash.startswith("$ edit write 2112-2132"), mod.STATE.flash


def test_open_ended_retime_on_gapped_merge_retimes_nearest_occurrence(monkeypatch):
    """Bug 2026-12-06: "1532- vibing @i9" on the day's merged vibing row
    (four occurrences with gaps between them) was refused with "covered more
    than one entry with a gap between them, can't retime it". JM: "I should
    be able to do that time entry." The retime must land on the ONE
    occurrence nearest the new span (the latest, here), leave the others'
    times alone, and let the MECE trim cut any of them inside the new range."""
    mod = _load_tui()
    today = _midnight()
    now = dtm.datetime.now(TZ)
    calls = []

    class _FakeToggl:
        def trim_range(self, start_dt, end_dt, exclude_ids=None):
            calls.append(("trim", start_dt, end_dt, exclude_ids))
            return []

        def update_entry(self, entry_id, **fields):
            calls.append(("update", entry_id, fields))

        def delete_entry(self, entry_id):
            calls.append(("delete", entry_id))

        def stop_timer(self, entry_id):
            calls.append(("stop", entry_id))

    monkeypatch.setattr(mod, "toggl_api", _FakeToggl())
    monkeypatch.setattr(mod, "fetch_current", lambda *a, **k: None)
    monkeypatch.setattr(mod, "fetch_today", lambda *a, **k: None)
    _setup_common(mod)
    early = now - dtm.timedelta(minutes=30)
    start = early - dtm.timedelta(minutes=1)
    mod.STATE.entries = [
        _entry("vibing", today, today + dtm.timedelta(minutes=1), id=11),
        _entry("vibing", early, early + dtm.timedelta(minutes=5), id=12),
    ]
    mod.STATE.edit_target = {"ids": [11, 12], "date": today.date(), "contiguous": False}
    mod.input_buffer.text = f"{start:%H%M}- vibing @i9"
    if start.date() != today.date():
        return  # test run in the first half hour after midnight
    import asyncio
    try:
        _binding(mod, "enter").handler(_CapturingEvent())
    finally:
        asyncio.set_event_loop(asyncio.new_event_loop())  # asyncio.run left none (py3.9)

    assert "can't retime" not in mod.STATE.flash, mod.STATE.flash
    updates = [c for c in calls if c[0] == "update"]
    assert [u[1] for u in updates] == [12], f"only the nearest occurrence is retimed: {calls!r}"
    assert not [c for c in calls if c[0] == "delete"], calls
    trims = [c for c in calls if c[0] == "trim"]
    assert trims and trims[0][3] == {12}, "the other occurrences stay subject to the MECE trim"


def test_parse_edit_text_reads_three_digit_running_start():
    """JM 2026-12-28: "notation for currently running events (ie 835- ) seems
    to be misparsed". The running row prefills "deep work @i9 0850-"; retyped
    as "835-" the whole line became the description (seen in tmux 2026-12-29:
    Toggl got description "deep work @i9 835-" and no start). Same grammar as
    tg-fast now (lib/time_shorthand.py)."""
    mod = _load_tui()
    assert mod._parse_edit_text("deep work @i9 835-") == ("deep work", "i9", ("0835", None), [])
    assert mod._parse_edit_text("835-") == (None, None, ("0835", None), [])
    assert mod._parse_edit_text("deep work @i9 835 - ") == ("deep work", "i9", ("0835", None), [])
    assert mod._parse_edit_text("deep work @i9 835-915") == ("deep work", "i9", ("0835", "0915"), [])
    # Not times: left in the description, as before.
    assert mod._parse_edit_text("lego 860-")[2] is None
    assert mod._parse_edit_text("covid-19 notes")[2] is None
