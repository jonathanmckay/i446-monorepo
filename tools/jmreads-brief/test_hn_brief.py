"""hn_brief.py: ranking, the card shape, and the writer-failed fallback."""
import json

import hn_brief

HITS = {"hits": [
    {"objectID": "2", "title": "Tell HN: a text post", "points": 50, "num_comments": 9, "url": None, "story_text": "<p>Body &amp; more</p>"},
    {"objectID": "1", "title": "A big story", "points": 3741, "num_comments": 989, "url": "https://www.example.com/a"},
    {"objectID": "3", "title": "", "points": 9999},
]}


def test_top_stories_ranks_by_points_and_reads_text_posts():
    s = hn_brief.top_stories(10, now=1e9, get=lambda u: json.dumps(HITS))
    assert [x["id"] for x in s] == ["1", "2"]
    assert s[0]["source"] == "example.com" and s[1]["source"] == "news.ycombinator.com"
    assert s[1]["excerpt"] == "Body & more"


def test_write_puts_stats_first_and_links_the_discussion():
    s = hn_brief.top_stories(10, now=1e9, get=lambda u: json.dumps(HITS))
    reply = json.dumps([{"title": "Big", "text": "It happened. https://x.y"}, {"title": "", "text": "Second."}])
    items = hn_brief.write(s, ["article", ""], ask=lambda p: reply)
    assert items[0] == {"title": "Big", "text": "3,741 points · 989 comments · example.com\nIt happened.",
                        "url": "https://news.ycombinator.com/item?id=1",
                        "src": ["https://www.example.com/a"]}   # the article, for story_report.py
    assert items[1]["title"] == "Tell HN: a text post"


def test_write_falls_back_to_headlines_when_the_writer_fails_or_miscounts():
    s = hn_brief.top_stories(10, now=1e9, get=lambda u: json.dumps(HITS))
    for reply in ("", json.dumps([{"title": "only one", "text": "x"}])):
        items = hn_brief.write(s, ["", ""], ask=lambda p: reply)
        assert [i["title"] for i in items] == ["A big story", "Tell HN: a text post"]
        assert items[0]["text"] == "3,741 points · 989 comments · example.com"
