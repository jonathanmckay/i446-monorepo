"""Skills that read new-notes must open pasted image embeds (2026-12-05:
"most important is that the agent can read it"). The phone pastes a
screenshot as `![[z_ibx--phone--….jpg]]`, a file in root z_asts/; an agent
with no rule for that line skips or misroutes the picture."""
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "skills" / "claude-skills"


def _text(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text()


def test_notes_skill_opens_image_embeds_from_z_asts():
    s = _text("notes")
    assert "![[" in s and "~/vault/z_asts/<name>" in s and "Read tool" in s


def test_inkwelltodo_skill_opens_image_embeds_from_z_asts():
    s = _text("inkwelltodo")
    assert "~/vault/z_asts/<name>" in s and "task description" in s
