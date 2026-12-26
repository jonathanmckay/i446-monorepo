"""The phone/web tag chips (tools/janus/mobile.py tag_chip) must match the
terminal's (_tag_chip_style): same fill, same ink, for every tag family.
JM 2026-12-26: a tag is the colour of what it stands for, not of the entry's
project; mobile.py mirrors the palette because janus.py pulls prompt_toolkit."""
import importlib.util
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TAGS = ["-1", "-2", "-3", "xk20", "XK22", "xk26", "家", "xk87", "hcmc", "i9", "s897",
        "自然", "其他人", "业写", "relax", "放松", "auto", "nonsense"]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_mobile_tag_chip_matches_the_terminal():
    tui = _load("janus_tui_parity", HERE / "janus.py")
    mob = _load("janus_mobile_parity", HERE.parent / "janus" / "mobile.py")
    for t in TAGS:
        style = tui._tag_chip_style(t)
        chip = mob.tag_chip(t)
        m = re.search(r"bg:(#[0-9a-fA-F]{6}) (#[0-9a-fA-F]{6})", style)
        want = (m.group(1), m.group(2)) if m else ("", "")
        assert (chip["bg"], chip["ink"]) == want, (t, style, chip)
        assert chip["text"] == (tui.TAG_GLYPHS.get(t, t) if (m or t in tui.TAG_GLYPHS) else "#" + t)


def test_a_tag_is_not_painted_with_the_entry_project():
    mob = _load("janus_mobile_parity", HERE.parent / "janus" / "mobile.py")
    assert mob.tag_chip("xk20")["bg"] != mob.COLORS["xk87"]
    assert mob.tag_chip("家")["bg"] == mob.COLORS["家"]
