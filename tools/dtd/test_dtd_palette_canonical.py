#!/usr/bin/env python3
"""Regression: the dtd server's COLORS (what the web page and the iOS app draw,
via each row's `color`) must match the canonical domain palette, the same one
terminal dtd is pinned to (tools/did/test_dtd_colors.py).

Bug (JM 2026-12-26): "family should be teal in dtd". 家 rows were Pool Party
teal (#00b8d4) in terminal dtd, the ticker, janus and the app's own
ProjectColors, and red (#ff4136) on the phone: dtd.py kept the value every
other surface dropped. It was the only entry that had drifted.
"""
import importlib.util
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("dtd_palette", HERE / "dtd.py")
dtd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dtd)

TEAL = "#00b8d4"   # Pool Party


def _canonical() -> dict:
    src = (HERE.parent / "tg" / "janus.py").read_text()
    block = src[src.index("PROJECT_COLORS = {"):]
    block = block[:block.index("}")]
    return {m.group(1): "#" + m.group(2).lower()
            for m in re.finditer(r'"([^"]+)":\s*"#([0-9a-fA-F]{6})"', block)}


def test_family_rows_are_teal():
    assert dtd.COLORS["家"] == TEAL
    assert dtd.color_of(["1neon", "家"], "family (120) [40]") == (TEAL, "家")
    assert TEAL != dtd.COLORS["hci"]


def test_server_palette_matches_canonical():
    canon = _canonical()
    assert canon, "failed to parse the canonical palette"
    assert not sorted(set(canon) - set(dtd.COLORS)), "domains missing from dtd.py COLORS"
    drift = {k: (dtd.COLORS[k], canon[k]) for k in canon if dtd.COLORS[k].lower() != canon[k]}
    assert not drift, f"dtd.py colours diverge from the canonical palette: {drift}"
