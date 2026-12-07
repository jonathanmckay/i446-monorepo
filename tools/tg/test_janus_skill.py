"""janus_skill: /<skill> in janus's input box opens a Claude session, nothing else does."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import janus_skill as js  # noqa: E402


def _skills(tmp_path, *names):
    for n in names:
        (tmp_path / n).mkdir()
        (tmp_path / n / "SKILL.md").write_text("x")
    return tmp_path


def test_installed_skill_parses(tmp_path):
    d = _skills(tmp_path, "-1l", "1hcb")
    assert js.parse("/-1l", d) == ("-1l", "")
    assert js.parse("  /1hcb week 49 ", d) == ("1hcb", "week 49")


def test_non_skills_fall_through(tmp_path):
    d = _skills(tmp_path, "-1l", "ate", "d", "s")
    assert js.parse("-1l", d) is None            # no slash: a timer
    assert js.parse("/nope", d) is None          # not installed
    assert js.parse("/ate eggs", d) is None      # janus answers itself
    assert js.parse("/d write memo", d) is None
    assert js.parse("/s", d) is None
    assert js.parse("/../etc", d) is None
    assert js.parse("vibing /-1l", d) is None    # slash only at the start


def test_command_quotes_prompt():
    cmd = js.command("-1l", "0612-0631 it's")
    assert cmd.endswith("'/-1l 0612-0631 it'\"'\"'s'")
    assert "claude-tracked" in cmd
