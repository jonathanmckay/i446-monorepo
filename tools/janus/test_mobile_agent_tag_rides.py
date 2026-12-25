"""A priced entry keeps its 😈 marker: the tag tokens sent to did-fast include it (2026-12-25)."""
from test_mobile import jm  # noqa: F401


def test_agent_tag_rides_in_the_tag_tokens(jm):
    assert jm._tag_tokens(["家", "😈", "xk20", "-2"]) == " #家 #😈 #xk20 #-2"


def test_a_tag_with_a_space_is_still_left_out(jm):
    assert jm._tag_tokens(["two words", "😈"]) == " #😈"
