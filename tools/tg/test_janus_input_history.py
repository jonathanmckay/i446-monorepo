"""JM 2026-12-12: ↑ in the ❯ box brings back the previous command, like a
shell. Row navigation keeps the arrows whenever a row is selected or the box
holds hand-typed text (the 2026-12-01 rule)."""
import asyncio
import datetime as dt
import importlib.util
import sys
import time
from pathlib import Path

from prompt_toolkit.keys import Keys

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_hist", HERE / "janus.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


J = _load()
NOW = J.view_now().replace(microsecond=0)


def _item(i):
    return {"kind": "entry", "start_dt": NOW - dt.timedelta(hours=3 - i),
            "dur_min": 30, "entry_ids": [100 + i], "raw_desc": f"e{i}", "project_id": None}


def _press(key):
    from prompt_toolkit.key_binding.key_processor import KeyPress, _Flush
    from prompt_toolkit.application.current import set_app
    with set_app(J.app):
        J.app.key_processor.feed(KeyPress(key))
        if key == Keys.Escape:  # a lone Esc waits for a sequence until flushed
            J.app.key_processor.feed(_Flush)
        J.app.key_processor.process_keys()


def _run(body):
    async def wrap():
        J.app.loop = asyncio.get_running_loop()
        J.STATE.visible_events = [_item(0), _item(1), _item(2)]
        J.STATE.event_sel = None
        J.STATE.edit_target = J.STATE.split_target = None
        J.STATE.points_edit_target = J.STATE.done_target = None
        J.STATE.block_view = None
        J.input_buffer.text = ""
        J.HIST.items, J.HIST.recalled = ["first @hcb", "second @i9"], None
        return await body()
    return asyncio.run(wrap())


def test_history_is_not_persisted_under_test():
    assert J.HIST.persist is False


def test_up_walks_back_and_down_returns_to_empty():
    async def body():
        _press(Keys.Up)
        assert J.input_buffer.text == "second @i9"
        assert J.input_buffer.cursor_position == len("second @i9")
        assert J.STATE.event_sel is None, "recall must not also move the row cursor"
        _press(Keys.Up)
        assert J.input_buffer.text == "first @hcb"
        _press(Keys.Up)
        assert J.input_buffer.text == "first @hcb", "clamped at the oldest"
        _press(Keys.Down)
        assert J.input_buffer.text == "second @i9"
        _press(Keys.Down)
        assert J.input_buffer.text == "" and not J.HIST.browsing()
        _press(Keys.Down)
        assert J.STATE.event_sel is not None, "↓ on an empty box selects rows again"
    _run(body)


def test_selected_row_keeps_the_arrows():
    async def body():
        J.STATE.event_sel = J._sel_key(_item(2))
        _press(Keys.Up)
        assert J.STATE.event_sel == J._sel_key(_item(1))
        assert J.input_buffer.text == ""
    _run(body)


def test_typed_text_still_navigates_even_if_it_matches_history():
    async def body():
        J.input_buffer.text = "second @i9"  # hand-typed, not recalled
        _press(Keys.Up)
        assert J.STATE.event_sel is not None
        assert J.input_buffer.text == "second @i9"
    _run(body)


def test_edited_recall_hands_the_arrows_back_to_rows():
    async def body():
        _press(Keys.Up)
        J.input_buffer.text = "second @i9 1200-1230"
        _press(Keys.Up)
        assert J.input_buffer.text == "second @i9 1200-1230"
        assert J.STATE.event_sel is not None
    _run(body)


def test_escape_dismisses_a_recalled_line():
    async def body():
        _press(Keys.Up)
        _press(Keys.Escape)
        assert J.input_buffer.text == "" and not J.HIST.browsing()
    _run(body)


def test_add_dedupes_and_caps():
    h = J._InputHistory()
    for t in ["a", "a", "b", ""]:
        h.add(t)
    assert h.items == ["a", "b"]
    for i in range(J.HISTORY_MAX + 5):
        h.add(f"c{i}")
    assert len(h.items) == J.HISTORY_MAX and h.items[-1] == f"c{J.HISTORY_MAX + 4}"


def test_enter_records_the_command_and_clears_the_row_cursor(monkeypatch):
    async def body():
        J.STATE.boot_time = time.monotonic() - 60  # past the boot grace
        J.STATE.event_sel = J._sel_key(_item(1))
        monkeypatch.setattr(J.janus_ate, "parse", lambda t: (_ for _ in ()).throw(RuntimeError("stop")))
        J.input_buffer.text = "third @hcm"
        try:
            _press(Keys.Enter)
        except RuntimeError:
            pass
        assert J.HIST.items[-1] == "third @hcm"
        assert J.STATE.event_sel is None
        _press(Keys.Up)
        assert J.input_buffer.text == "third @hcm"
    _run(body)
