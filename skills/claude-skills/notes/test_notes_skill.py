"""Regression tests for the notes skill (SKILL.md)."""
from pathlib import Path

SKILL_MD = Path(__file__).parent / "SKILL.md"


def test_empty_inbox_still_marks_habit_done():
    """
    Bug: When the inbox was empty, Step 1 said "stop" — so the final
    step (mark notes habit done) was never reached and the habit never
    got marked done. Regressed 2026-06-27 when Steps 7-8 (action items,
    archive) were inserted and renumbered "mark habit done" to Step 9,
    but Step 1's empty-inbox wording reverted to "stop" (fixed 2026-09-15).

    Fix: Step 1 must skip to the mark-habit-done step instead of stopping
    entirely, whatever that step is currently numbered.
    """
    text = SKILL_MD.read_text()
    # Find the Step 1 instruction about empty inbox
    # It must NOT say "and stop" — it must reference marking the habit done
    import re
    step1_match = re.search(
        r"nothing to sort.*?\.", text
    )
    assert step1_match, "Step 1 must mention the empty-inbox case"
    step1_sentence = step1_match.group(0)
    assert "stop" not in step1_sentence.lower(), (
        "Step 1 empty-inbox case must not say 'stop' — it must skip to the "
        "mark-habit-done step"
    )
    assert re.search(r"step \d+", step1_sentence.lower()) or "mark" in step1_sentence.lower(), (
        "Step 1 empty-inbox case must reference a specific step number or "
        "marking the habit done"
    )


def test_jmreads_marker_is_an_app_block():
    """
    JM 2026-12-31: paragraphs under a `<jmreads>` marker in new-notes are
    requested changes to the jm reads app and go through /inkwelltodo, like
    the iOS app headings. Before this, /inkwelltodo counted only numbered or
    bulleted items and ended a block at the first plain paragraph, so a
    `<jmreads>` block had zero items and fell to /notes as ambiguous text.
    """
    notes = SKILL_MD.read_text()
    inkwell = (SKILL_MD.parent.parent / "inkwelltodo" / "SKILL.md").read_text()
    assert "<jmreads>" in notes, "/notes Step 1b must name the <jmreads> marker"
    assert "<jmreads>" in inkwell, "/inkwelltodo must name the <jmreads> marker"
    assert "blank-line-separated paragraph" in inkwell, (
        "/inkwelltodo must count plain paragraphs under a marker as requests"
    )
    assert "runs to the next blank-line-separated non-list" not in inkwell, (
        "the old rule ended every app block at the first plain paragraph"
    )
    assert "toread-add.py" in inkwell, (
        "a link to read under <jmreads> goes to /toread, not to a code task"
    )
    assert "**jm reads**" in inkwell, "/inkwelltodo needs a jm reads lane"
