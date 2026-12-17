"""JM 2026-12-17: "decouple the 'sh' task from s+hcbp, since one is scheduling
the other is doing. The task's points can go in hcb"; "and we should remove
the survey from it".

The weekly card "schedule 社+hcbp" was aliased to the 1n+ header s+hcbp
(12-10), so closing it wrote the s+hcbp week cell and, because s+hcbp is a
per-minute habit, dtd asked it for minutes. It is an ordinary task now.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("df_sched_hcbp", HERE / "did-fast.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


df = _load()
CARDS = ("schedule 社+hcbp", "社+hcbp")


def test_scheduling_card_is_not_an_alias_of_the_doing_habit():
    for name in CARDS:
        assert name not in df.ONENEON_ALIASES
    assert "s+hcbp" in df.VARIABLE_1N                      # the doing habit is untouched
    assert df.SOCIAL_HCBP_HABIT == "s+hcbp"


def test_scheduling_card_gets_no_minutes_prompt():
    """dtd (dtd.sh's DTD_VAR1N_PAT, dtd.py's VARIABLE_1N_NAMES) prompts for
    minutes on VARIABLE_1N plus every alias that points at one."""
    norm = {df.header_normalize(n) for n in df.VARIABLE_1N}
    prompted = {n.lower() for n in df.VARIABLE_1N}
    prompted |= {a.lower() for a, t in df.ONENEON_ALIASES.items() if df.header_normalize(t) in norm}
    for name in CARDS:
        assert name not in prompted
    assert "s+hcbp" in prompted
