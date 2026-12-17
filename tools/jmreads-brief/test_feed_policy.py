"""feed_policy: hidden sources and items, and the per-source daily card cap."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import feed_policy  # noqa: E402
import letters  # noqa: E402
import techmeme_brief  # noqa: E402


def _story(source, day, sections):
    return {"id": f"{source}-{day}", "source": source, "date": day,
            "sections": [{"name": n, "items": [{"title": t} for t in titles]} for n, titles in sections]}


def test_every_source_gets_the_default_cap(monkeypatch):
    monkeypatch.setattr(feed_policy, "CARDS_PER_SOURCE_PER_DAY", 2)
    monkeypatch.setattr(feed_policy, "CARD_CAPS", {})
    got = feed_policy.apply([
        _story("Techmeme", "2026-12-17", [("Techmeme", ["a", "b", "c"])]),
        _story("The Economist", "2026-12-17", [("财新", ["d", "e", "f"]), ("The Economist", ["g"])]),
        _story("Letters", "2026-12-17", [("", ["h", "i", "j"])]),
    ])
    assert [[i["title"] for i in s["items"]] for st in got for s in st["sections"]] == \
        [["a", "b"], ["d", "e"], ["g"], ["h", "i"]]


def test_cap_counts_per_day_and_across_stories_in_display_order(monkeypatch):
    monkeypatch.setattr(feed_policy, "CARDS_PER_SOURCE_PER_DAY", 2)
    monkeypatch.setattr(feed_policy, "CARD_CAPS", {})
    stories = [_story("Letters", "2026-12-17", [("Stratechery", ["a"])]),
               _story("Other", "2026-12-17", [("Stratechery", ["b", "c"])]),
               _story("Letters", "2026-12-16", [("Stratechery", ["d", "e", "f"])])]
    got = feed_policy.apply(stories)
    assert [[i["title"] for s in st["sections"] for i in s["items"]] for st in got] == [["a"], ["b"], ["d", "e"]]
    assert len(stories[1]["sections"][0]["items"]) == 2          # input untouched


def test_per_source_override_and_zero(monkeypatch):
    monkeypatch.setattr(feed_policy, "CARDS_PER_SOURCE_PER_DAY", 1)
    monkeypatch.setattr(feed_policy, "CARD_CAPS", {"Techmeme": 3, "财新": 0})
    got = feed_policy.apply([_story("Techmeme", "2026-12-17", [("", ["a", "b", "c", "d"])]),
                             _story("The Economist", "2026-12-17", [("财新", ["x"]), ("The Economist", ["y", "z"])])])
    assert [i["title"] for i in got[0]["sections"][0]["items"]] == ["a", "b", "c"]
    assert [(s["name"], len(s["items"])) for s in got[1]["sections"]] == [("The Economist", 1)]


def test_vocab_hidden_and_legacy_today_items_cut(monkeypatch):
    monkeypatch.setattr(feed_policy, "HIDDEN_SOURCES", frozenset({"中文词汇"}))
    got = feed_policy.apply([
        _story("Today", "2026-12-16", [("Today", ["Weather · 60° / 50° · 0% rain", "Calendar · 3 events", "Goals · 2 for today"])]),
        _story("中文词汇", "2026-12-16", [("中文词汇", ["维持原判"])]),
    ])
    assert [st["source"] for st in got] == ["Today"]
    assert [i["title"] for i in got[0]["sections"][0]["items"]] == ["Weather · 60° / 50° · 0% rain"]


def test_legacy_items_do_not_use_up_the_cap(monkeypatch):
    monkeypatch.setattr(feed_policy, "CARD_CAPS", {"Today": 1})
    monkeypatch.setattr(feed_policy, "HIDDEN_SOURCES", frozenset())
    got = feed_policy.apply([_story("Today", "2026-12-16", [("Today", ["Calendar · 1 event", "Weather · x"])])])
    assert [i["title"] for i in got[0]["sections"][0]["items"]] == ["Weather · x"]


def test_shipped_defaults():
    """The numbers JM gets; change them here and in feed_policy together."""
    assert feed_policy.CARDS_PER_SOURCE_PER_DAY == 10 and feed_policy.CARD_CAPS == {}
    assert feed_policy.HIDDEN_SOURCES == {"中文词汇", "Today"}     # Today cut 2026-12-17
    assert not feed_policy.apply([_story("Today", "2026-12-16", [("Today", ["Weather · x"])])])
    assert techmeme_brief.TOP_N == 10                             # min(25, the cap)


def test_letters_keep_the_newest_issues_per_newsletter(monkeypatch):
    monkeypatch.setattr(feed_policy, "CARDS_PER_SOURCE_PER_DAY", 2)
    monkeypatch.setattr(feed_policy, "CARD_CAPS", {"Money Stuff": 0})
    items = [{"source": "Calculated Risk", "title": f"cr{n}", "text": "w " * 200,
              "when": datetime(2026, 12, 17, n, tzinfo=timezone.utc)} for n in (3, 1, 2)]
    items.append({"source": "Money Stuff", "title": "ms", "text": "w", "when": datetime(2026, 12, 17, tzinfo=timezone.utc)})
    story = letters.letters_story(items, date(2026, 12, 17))
    assert [(s["name"], [i["title"] for i in s["items"]]) for s in story["sections"]] == [("Calculated Risk", ["cr2", "cr3"])]
    assert story["sections"][0]["sub"] == "2 new"
