"""ctrl-p must reach edit-form as `--focus split`, two words (2026-12-06).

dtd.sh writes its helper scripts as zsh, and zsh does not word-split an
unquoted expansion: "${X:+--focus split}" arrived as ONE argument, matched
nothing in edit-form's parser, and the split form opened on the remainder
name instead of "pts done". Each flag and its value must be its own
expansion."""
import re
import subprocess
from pathlib import Path

DTD = Path(__file__).resolve().parent / "dtd.sh"


def test_no_flag_and_value_inside_one_expansion():
    bad = [(i + 1, line.strip()) for i, line in enumerate(DTD.read_text().splitlines())
           if re.search(r"\$\{[^}]*:\+--[a-z-]+ [^}]+\}", line) and not line.lstrip().startswith("#")]
    assert bad == [], f"flag+value in one ${{X:+...}} expansion (one word in zsh): {bad}"


def test_edit_form_call_gives_two_words_under_zsh():
    line = next(l for l in DTD.read_text().splitlines() if "${DTD_SPLIT_SEED:+--focus}" in l)
    expr = line.split('--timing "\\$TIMING"')[-1] if "--timing" in line else line
    expr = expr.split("<")[0].replace("\\$", "$").strip()
    out = subprocess.run(["zsh", "-c", f'DTD_SPLIT_SEED=1; set -- id split; printf "[%s]" {expr}'],
                         capture_output=True, text=True, check=True).stdout
    assert out == "[--focus][split][--focus][split]"
