"""JM 2026-12-12: ⌥↓ focuses the calendar (cursor on the row nearest now, so
↑/↓ walk events, not history); ⌥↑ returns to the text input."""
import asyncio
import datetime as dt
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("janus_altarrow", HERE / "janus.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


J = _load()
NOW = J.view_now().replace(microsecond=0)


def _item(i):
    return {"kind": "entry", "start_dt": NOW - dt.timedelta(hours=3 - i),
            "dur_min": 30, "entry_ids": [100 + i], "raw_desc": f"e{i}", "project_id": None}


def _press(*keys):
    from prompt_toolkit.key_binding.key_processor import KeyPress
    from prompt_toolkit.application.current import set_app
    with set_app(J.app):
        for k in keys:
            J.app.key_processor.feed(KeyPress(k))
        J.app.key_processor.process_keys()


def _run(coro):
    async def wrap():
        J.app.loop = asyncio.get_running_loop()
        return await coro()
    return asyncio.run(wrap())


def test_alt_down_enters_calendar_then_up_walks_rows_not_history():
    from prompt_toolkit.keys import Keys

    async def body():
        J.HIST.items = ["hcb gym"]
        J.HIST.recalled = None
        J.input_buffer.reset()
        J.STATE.visible_events = [_item(0), _item(1), _item(2)]
        J.STATE.event_sel = None
        _press(Keys.Escape, Keys.Down)
        assert J.STATE.event_sel == J._sel_key(_item(2)), "⌥↓ lands on the row nearest now"
        _press(Keys.Up)
        assert J.STATE.event_sel == J._sel_key(_item(1)), "↑ then walks rows"
        assert J.input_buffer.text == "", "history was not recalled"
        _press(Keys.Escape, Keys.Down)
        assert J.STATE.event_sel == J._sel_key(_item(1)), "⌥↓ keeps an existing selection"
        _press(Keys.Escape, Keys.Up)
        assert J.STATE.event_sel is None, "⌥↑ drops the cursor"
        _press(Keys.Up)
        assert J.input_buffer.text == "hcb gym", "↑ is history again"
    _run(body)


def test_alt_down_leaves_history_browsing():
    from prompt_toolkit.keys import Keys

    async def body():
        J.HIST.items = ["hcb gym"]
        J.HIST.recalled = None
        J.input_buffer.reset()
        J.STATE.visible_events = [_item(0), _item(1)]
        J.STATE.event_sel = None
        _press(Keys.Up)
        assert J.HIST.browsing()
        _press(Keys.Escape, Keys.Down)
        assert not J.HIST.browsing() and J.input_buffer.text == ""
        assert J.STATE.event_sel == J._sel_key(_item(1))
        _press(Keys.Down)
        assert J.STATE.event_sel == J._sel_key(_item(1)), "↓ clamps at the last row, no history"
    _run(body)
