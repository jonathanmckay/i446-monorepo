#!/usr/bin/env python3
"""Regression (JM 2026-12-16): "make the ontime task only pop the survey when
it's done".

The `ontime` card (kids dressed and ready on time) used to open its y/n survey
on Enter and never start a timer. JM times the morning, so Enter must behave
as on any task (start the timer) and the survey belongs to alt-enter: answer,
then the form's did-fast call writes 20 or 15, closes the card and stops the
timer.

Run: python3 -m pytest tools/did/test_dtd_ontime_survey_on_done.py -v
"""
import json
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = (HERE / "dtd.sh").read_text()
DTD_ID = "testontime"


def _heredoc(var: str, eof: str) -> str:
    m = re.search(r'cat > "\$%s" << %s\n(.*?)\n%s\n' % (var, eof, eof), SRC, re.S)
    assert m, f"could not find the {var} heredoc in dtd.sh"
    return m.group(1)


def _generate_router(tmp_path, cache_path) -> Path:
    """Source the real DTD_DONE_ROUTER generator out of dtd.sh (heredoc
    escaping is the thing under test) and return the generated script."""
    lines = SRC.split("\n")
    start = next(i for i, l in enumerate(lines) if l.startswith("DTD_DONE_ROUTER="))
    end = next(i for i, l in enumerate(lines) if l.strip() == "ROUTEREOF")
    setup = f"""#!/bin/zsh
DTD_ID="{DTD_ID}"
DTD_CACHE_FILE="{cache_path}"
DTD_DONE_HIDE="/bin/echo"
DTD_DONE="/bin/echo"
DTD_FORM="/tmp/FORMWRAP"
DTD_REMOVED="{tmp_path}/removed"
DTD_RESOLVED_DIR="{tmp_path}"
DTD_EVENTS="/dev/null"
DTD_RECLOG="/dev/null"
DTD_ORDER="/dev/null"
DTD_QUERY="/dev/null"
DTD_VAR1N_PAT="xxxNOMATCH"
"""
    gen = tmp_path / "gen.zsh"
    gen.write_text(setup + "\n".join(lines[start:end + 1]))
    subprocess.run(["zsh", str(gen)], check=True, capture_output=True, text=True)
    router = Path(f"/tmp/dtd-{DTD_ID}.done-router.sh")
    assert router.exists()
    router.chmod(0o755)
    return router


def _route(tmp_path, content: str) -> str:
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"today": [{"id": "id-card", "content": content}]}))
    router = _generate_router(tmp_path, cache)
    try:
        return subprocess.run(["zsh", str(router), "id-card"],
                              capture_output=True, text=True, check=True).stdout
    finally:
        router.unlink()


def test_enter_on_ontime_is_a_plain_timer_start():
    """No `ontime)` arm in Enter's card -> form case: the card falls through
    to $DTD_ENTER, which starts the timer and nothing else."""
    body = _heredoc("DTD_PICKENTER", "PICKENTEREOF")
    case = body[body.index('case "\\$_clean" in'):]
    case = case[:case.index("esac")]
    assert "0l)" in case, "sanity: this is the card -> form case"
    assert "ontime" not in case, "Enter on ontime must not open the survey"


def test_alt_enter_on_ontime_opens_the_survey(tmp_path):
    out = _route(tmp_path, "ontime (5) [15]")
    assert out.startswith("execute(/tmp/FORMWRAP id-card "), out
    assert "/tools/ontime/ontime.py)" in out, out
    # No unconditional exclude: Esc in the survey must keep the row. The row
    # goes only once the form recorded the id in $REMOVED.ids.
    assert not out.startswith("exclude+"), out
    assert "+transform(if grep -qxF -- id-card %s/removed.ids" % tmp_path in out, out
    # ...and it is the form, not a silent completion at the default 15.
    assert "execute-silent" not in out, out


def test_alt_enter_on_a_dated_ontime_copy_also_asks(tmp_path):
    out = _route(tmp_path, "ontime (5) [15] 12.15")
    assert "/tools/ontime/ontime.py)" in out, out


def test_other_cards_still_complete_silently(tmp_path):
    out = _route(tmp_path, "ontime report for CAIS (10) [10]")
    assert out.startswith("exclude+execute-silent("), out


def test_form_wrapper_starts_no_timer_for_ontime():
    """The survey now opens at DONE: a timer start here would restart
    "ontime" while the form's did-fast call is stopping it."""
    body = _heredoc("DTD_FORM", "FORMEOF")
    assert '[[ "\\${form:t}" == ontime.py ]] || DTD_SKIP_TTY_DRAIN=1 "$DTD_ENTER"' in body
