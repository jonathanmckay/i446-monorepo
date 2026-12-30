"""lib/time_shorthand.py: "835-" = started at 08:35, still running
(Todoist 6jGjVHgP42FPh28c, 2026-12-28)."""
import pytest

import time_shorthand as ts


@pytest.mark.parametrize("tok,want", [
    ("835", "0835"), ("0835", "0835"), ("8:35", "0835"), ("2359", "2359"), ("000", "0000"),
    ("860", None), ("2400", None), ("35", None), ("", None), ("abc", None),
])
def test_hhmm4(tok, want):
    assert ts.hhmm4(tok) == want


@pytest.mark.parametrize("text,want", [
    ("835-", "0835"), ("0835-", "0835"), ("835 -", "0835"), (" 835 - ", "0835"),
    ("835", None), ("835- lego", None), ("860-", None), ("835-915", None),
])
def test_bare_start(text, want):
    assert ts.bare_start(text) == want


@pytest.mark.parametrize("text,want", [
    ("835- lego", ("0835", "lego")),
    ("0835- lego", ("0835", "lego")),
    ("835 - lego", ("0835", "lego")),
    ("835-lego", ("0835", "lego")),
    ("0835 lego", ("0835", "lego")),
    ("835 - lego @xk87 #xk22", ("0835", "lego @xk87 #xk22")),
    ("835 lego", None),          # three digits, no dash: a name ("100 pushups")
    ("835-915 lego", None),      # a closed range, not a running start
    ("860- lego", None),
    ("lego 835-", None),
])
def test_leading_start(text, want):
    assert ts.leading_start(text) == want


@pytest.mark.parametrize("text,want", [
    ("lego 835-", ("0835", "lego")),
    ("lego 0835-", ("0835", "lego")),
    ("lego 835 -", ("0835", "lego")),
    ("lego 835 - ", ("0835", "lego")),
    ("lego 0835", ("0835", "lego")),
    ("lego 835- @xk87", ("0835", "lego @xk87")),
    ("中文 835- #xk22", ("0835", "中文 #xk22")),
    ("lego 835- @xk87 #-1", ("0835", "lego @xk87 #-1")),
    ("lego 0835 #xk22", ("0835", "lego #xk22")),
    ("lego 835", None),
    ("lego 860-", None),
    ("task1234", None),
])
def test_trailing_start(text, want):
    assert ts.trailing_start(text) == want


@pytest.mark.parametrize("text,want", [
    ("lego @xk87 835-", ("0835", None, "lego @xk87")),
    ("lego @xk87 0835-", ("0835", None, "lego @xk87")),
    ("835 - ", ("0835", None, "")),
    ("835 - lego", ("0835", None, "lego")),
    ("930-1000", ("0930", "1000", "")),
    ("new desc 0930-1000 @i9", ("0930", "1000", "new desc  @i9")),
    ("ES 1:1", None),
    ("lego 860-", None),
    ("covid-19 notes", None),
])
def test_edit_range(text, want):
    got = ts.edit_range(text)
    if want is None:
        assert got is None
    else:
        assert (got[0], got[1], " ".join(got[2].split())) == (want[0], want[1], " ".join(want[2].split()))
