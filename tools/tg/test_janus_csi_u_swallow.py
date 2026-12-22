"""A modified key janus has no binding for must not type its CSI-u tail.

Bug 2026-12-17: Ctrl+Shift+T in cmux/Ghostty arrives as ESC[116;6u.
prompt_toolkit did not know the sequence, so it read ESC as Escape and typed
"[116;6u" into janus's command line.
"""
import re
from pathlib import Path

from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.keys import Keys

SRC = Path(__file__).with_name("janus.py").read_text()


def _parse(data, table):
    saved = dict(ANSI_SEQUENCES)
    ANSI_SEQUENCES.clear()
    ANSI_SEQUENCES.update(table)
    try:
        out = []
        p = Vt100Parser(out.append)
        p.feed(data)
        p.flush()
        return out
    finally:
        ANSI_SEQUENCES.clear()
        ANSI_SEQUENCES.update(saved)


def _janus_table():
    table = dict(ANSI_SEQUENCES)
    for line in re.findall(r'^ANSI_SEQUENCES\["[^"]+"\] = Keys\.F\d+', SRC, re.M):
        exec(line, {"ANSI_SEQUENCES": table, "Keys": Keys})
    block = re.search(r"# CSI_U_SWALLOW_BEGIN\n(.*?)# CSI_U_SWALLOW_END", SRC, re.S)
    assert block, "swallow block missing from janus.py"
    exec(block.group(1), {"ANSI_SEQUENCES": table, "Keys": Keys})
    return table


def test_unpatched_prompt_toolkit_types_the_tail():
    # ANSI_SEQUENCES is process-global: once another test has imported
    # janus.py its swallow entry is already in there, so take it back out to
    # get the stock table (this test passed alone and failed in the full run).
    stock = dict(ANSI_SEQUENCES)
    if stock.get("\x1b[116;6u") == Keys.Ignore:
        del stock["\x1b[116;6u"]
    keys = _parse("\x1b[116;6u", stock)
    assert "".join(k.data for k in keys if k.key != Keys.Escape) == "[116;6u"


def test_ctrl_shift_t_is_swallowed():
    keys = _parse("\x1b[116;6u", _janus_table())
    assert [k.key for k in keys] == [Keys.Ignore]


def test_text_after_the_sequence_still_types():
    keys = _parse("\x1b[116;6u/tg", _janus_table())
    assert [k.key for k in keys] == [Keys.Ignore, "/", "t", "g"]


def test_existing_aliases_survive():
    table = _janus_table()
    assert table["\x1b[61;5u"] == Keys.F23
    assert table["\x1b[45;5u"] == Keys.F24
    assert table["\x1b[47;5u"] == Keys.F22
