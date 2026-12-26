#!/usr/bin/env python3
"""Feature (2026-12-26): context chips in dtd web ("select an emoji and filter
on that type of task (like embodied)"). One of 💻 📱 🖐️ 🚶 narrows the list to
rows of that context; 💻 is a row with no glyph. The matcher is the page's own
JavaScript, run here under node."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dtd  # noqa: E402

ROWS = [
    {"id": "1", "title": "write memo", "ctx": ""},
    {"id": "2", "title": "call Ticor", "ctx": "📱"},
    {"id": "3", "title": "fold laundry", "ctx": "🖐️"},
    {"id": "4", "title": "kids nature", "ctx": "🖐️🚶"},
    {"id": "5", "title": "old server row"},
]


def _run(pick):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    m = re.search(r"function matchesCtx\(t, c\)\{.*?\n\}\n", dtd.PAGE, re.S)
    assert m, "matchesCtx must be defined in the page script"
    js = m.group(0) + f"\nconst rows = {json.dumps(ROWS)};\n" \
        f"process.stdout.write(JSON.stringify(rows.filter(t => matchesCtx(t, {json.dumps(pick)})).map(t => t.id)));"
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_no_pick_shows_everything():
    assert _run("") == ["1", "2", "3", "4", "5"]


def test_desk_is_a_row_with_no_glyph():
    assert _run("💻") == ["1", "5"]


def test_pick_matches_single_and_double_context_rows():
    assert _run("📱") == ["2"]
    assert _run("🚶") == ["4"]


def test_hand_matches_with_or_without_the_variation_selector():
    assert _run("🖐️") == ["3", "4"]
    assert _run("🖐") == ["3", "4"]


def test_chips_sit_in_the_sticky_header_and_the_pick_is_remembered():
    page = dtd.PAGE
    assert page.count('class="ctxChip"') == 4
    assert page.index('class="ctxChip"') < page.index('<main id="list">')
    assert "localStorage.setItem('dtd.ctx'" in page
    # every re-render goes through the one function that applies both filters
    assert "render(filterTasks(" not in page
    # declared before the first load() runs
    assert page.index("let ctxPick") < page.rindex("load(false)")
