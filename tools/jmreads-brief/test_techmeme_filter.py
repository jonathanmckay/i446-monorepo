"""techmeme_brief.prefilter: small funding/valuation stories out, the rest in."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import techmeme_brief as t  # noqa: E402


def c(headline, excerpt=""):
    return {"headline": headline, "excerpt": excerpt, "source": "X", "url": "", "more": []}


def test_small_raise_dropped():
    assert t.is_small_funding(c("Atom Computing raises $355M Series C led by Founders Fund"))
    assert t.is_small_funding(c("Startup Foo raises funding at a $900M valuation"))


def test_exceptional_amount_kept():
    assert not t.is_small_funding(c("Anthropic raises $13B at a $183B valuation"))
    assert not t.is_small_funding(c("Mistral raises €1.7B Series C"))


def test_product_deal_or_result_kept():
    assert not t.is_small_funding(c("NYT buys Letterboxd; the startup had raised $50M"))
    assert not t.is_small_funding(c("Cohere releases an open speech model after its $500M round",
                                    "funding round"))


def test_non_funding_raise_kept():
    assert not t.is_small_funding(c("Netflix raises prices in the US"))
    assert not t.is_small_funding(c("Congress cuts NSF funding by $500M"))


def test_prefilter_keeps_order():
    pool = [c("A ships X"), c("B raises $20M seed round"), c("C launches Y")]
    assert [x["headline"] for x in t.prefilter(pool)] == ["A ships X", "C launches Y"]


def test_select_returns_fewer_without_topup(monkeypatch):
    pool = [c(f"S{i}") for i in range(1, 11)]
    monkeypatch.setattr(t, "_claude", lambda *a, **k: "[1, 2, 4, 5, 7, 9]")
    assert [x["headline"] for x in t.select(pool, [], 8)] == ["S1", "S2", "S4", "S5", "S7", "S9"]


def test_select_falls_back_on_garbage(monkeypatch):
    pool = [c(f"S{i}") for i in range(1, 11)]
    monkeypatch.setattr(t, "_claude", lambda *a, **k: "nope")
    assert len(t.select(pool, [], 8)) == 8


def test_verge_clusters_are_dropped():
    """2026-12-17, JM: "I don't think I need the verge"."""
    import techmeme_brief as tb
    keep = {"headline": "Apple ships a thing", "excerpt": "", "url": "https://www.theregister.com/x", "more": []}
    verge = {"headline": "A culture piece", "excerpt": "", "url": "https://www.theverge.com/x", "more": []}
    assert tb.prefilter([keep, verge]) == [keep]
