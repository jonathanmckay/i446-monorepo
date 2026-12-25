"""The 😈 agent marker on an entry survives the log that prices it.

2026-12-25: /-1l priced a /-1t fill ("gi + friend #😈"); did-fast's #tag
pattern was \\w only, so the marker was dropped and the rewritten entry read
as one JM made himself.
"""
import importlib.util
import sys
from pathlib import Path

DID_FAST = Path(__file__).resolve().parent / "did-fast.py"


def _load():
    spec = importlib.util.spec_from_file_location("did_fast_agent_tag", DID_FAST)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod   # dataclasses resolve field types through sys.modules
    spec.loader.exec_module(mod)
    return mod


df = _load()


def test_agent_tag_is_parsed_as_a_toggl_tag_and_leaves_the_name():
    (item,) = df.parse_input("gi + friend 1050-1122 [32] @s897 #😈")
    assert item.toggl_tags == ["😈"]
    assert "😈" not in item.name and "#" not in item.name


def test_agent_tag_beside_ordinary_tags():
    (item,) = df.parse_input("tennis 1314-1354 [41] @hcbp #其他人 #家 #😈 #-2")
    assert item.toggl_tags == ["其他人", "家", "😈", "-2"]


def test_a_ritual_card_name_is_untouched():
    (item,) = df.parse_input("😈 -1g")
    assert not item.toggl_tags
