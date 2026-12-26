#!/usr/bin/env python3
"""Bug (2026-12-25, JM: "the spinner should be on the task not in general on
dtd"): the web page drew one ◐ 😈 ×N spinner in the tally whenever any claim
was working. The spinner now rides on the claimed row's title instead, and
the tally carries none."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dtd  # noqa: E402


def test_no_global_agent_spinner_in_tally():
    page = dtd.PAGE
    assert "agentSpin" not in page
    assert "agentN" not in page
    tally = re.search(r'<div class="tally">.*?</div>', page, re.S).group(0)
    assert "◐" not in tally


def test_make_row_spins_only_agent_rows():
    page = dtd.PAGE
    body = re.search(r"function makeRow\(t\)\{.*?\n\}\n", page, re.S).group(0)
    # the spinner element is created under an `if (t.agent)` guard and put in the title
    m = re.search(r"if \(t\.agent\) \{[^}]*aspin[^}]*ttl\.prepend\(sp\)", body)
    assert m, "makeRow must prepend the .aspin spinner to a working claim's title"
    assert ".ttl i.aspin" in page


def test_spinner_is_the_shifting_star_not_a_rotating_glyph():
    """JM 2026-12-26: the web spinner matches terminal dtd and the iOS app,
    Claude Code's star frames stepped by a timer, not a CSS-rotated half-circle."""
    page = dtd.PAGE
    assert "\u25d0" not in page and "animation:spin" not in page
    assert "'\u00b7\u2722\u2733\u2736\u273b\u273d\u273b\u2736\u2733\u2722'" in page
    body = re.search(r"function makeRow\(t\)\{.*?\n\}\n", page, re.S).group(0)
    assert "sp.textContent = spinFrame()" in body
    assert re.search(r"setInterval\(.*?querySelectorAll\('\.aspin'\).*?, 100\)", page, re.S)
