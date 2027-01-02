"""verge_brief.py: which front-page stories count as main, the card shape,
and the writer-failed fallback. No network, no model."""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verge_brief as vb  # noqa: E402

TODAY = date(2027, 1, 2)


def _page(hero, popular):
    data = {"props": {"pageProps": {
        "hydration": {"responses": [{"data": {"resource": {"hero": {"posts": {"nodes": hero}}}}}]},
        "mostPopularArticles": popular}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


HERO = [{"title": "What to expect at CES 2027", "permalink": "https://www.theverge.com/tech/1063871/ces-2027-what-to-expect",
         "dek": {"html": "A lot of <b>laptops</b> &amp; TVs."}},
        {"title": "Meet the new tech laws of 2027", "permalink": "https://www.theverge.com/policy/1062472/state-tech-ai-laws-2027?x=1#c",
         "dek": None}]
POPULAR = [{"title": "Google raises Pixel 11 prices by up to $350", "url": "/tech/1063999/google-pixel-11-price-hike",
            "publishDate": "2027-01-01T18:03:32"},
           {"title": "What to expect at CES 2027", "url": "/tech/1063871/ces-2027-what-to-expect", "publishDate": "2027-01-01T13:00:00"},
           {"title": "An evergreen piece from years ago", "url": "/2019/6/27/18760896/deepfake-app", "publishDate": "2019-06-27T10:00:00"},
           {"title": "The Verge's gaming section front", "url": "/games", "publishDate": "2027-01-01T10:00:00"},
           {"title": "A story on another site entirely", "url": "https://evil.example/tech/1063999/x", "publishDate": "2027-01-01T10:00:00"}]


def test_main_stories_are_the_hero_block_then_this_weeks_most_popular():
    s = vb.main_stories(_page(HERO, POPULAR), today=TODAY)
    assert [(x["where"], x["url"]) for x in s] == [
        ("top", "https://www.theverge.com/tech/1063871/ces-2027-what-to-expect"),
        ("top", "https://www.theverge.com/policy/1062472/state-tech-ai-laws-2027"),       # query and fragment dropped
        ("popular", "https://www.theverge.com/tech/1063999/google-pixel-11-price-hike")]  # no repeat, no 2019, no section, no other host
    assert s[0]["excerpt"] == "A lot of laptops & TVs." and s[1]["excerpt"] == ""
    assert all(x["source"] == "The Verge" and x["more"] == [] and x["id"] == x["url"] for x in s)


def test_html_fallback_when_next_data_is_gone():
    page = ('<div id="topStories-panel"><a class="x" href="/tech/1063871/ces-2027-what-to-expect">What to expect at <i>CES</i> 2027</a>'
            '<a href="/tech/1063871/ces-2027-what-to-expect"><img></a><a href="/authors/someone">Some Author Name Here</a></div>'
            '<div id="storyStream-panel"><a href="/tech/1/not-in-the-panel-at-all">Latest stream story, not a main one</a></div>')
    s = vb.main_stories(page, today=TODAY)
    assert [(x["headline"], x["url"]) for x in s] == [("What to expect at CES 2027", "https://www.theverge.com/tech/1063871/ces-2027-what-to-expect")]
    assert vb.main_stories("<html>nothing</html>", today=TODAY) == []


def test_write_makes_link_free_cards_that_keep_the_article_url_for_reports():
    s = vb.main_stories(_page(HERO, POPULAR), today=TODAY)[:2]
    reply = json.dumps([{"title": "CES preview", "text": "Laptops and TVs. https://x.y"}, {"title": "", "text": "New laws."}])
    items = vb.write(s, ["article", ""], ask=lambda p: reply)
    assert items[0] == {"title": "CES preview", "text": "Laptops and TVs.", "url": "",
                        "src": ["https://www.theverge.com/tech/1063871/ces-2027-what-to-expect"]}
    assert items[1]["title"] == "Meet the new tech laws of 2027" and items[1]["text"] == "New laws."


def test_write_falls_back_to_headline_and_dek_when_the_writer_fails_or_miscounts():
    s = vb.main_stories(_page(HERO, POPULAR), today=TODAY)[:2]
    for reply in ("", "not json", json.dumps([{"title": "only one", "text": "x"}])):
        items = vb.write(s, ["", ""], ask=lambda p: reply)
        assert [(i["title"], i["text"]) for i in items] == [("What to expect at CES 2027", "A lot of laptops & TVs."),
                                                            ("Meet the new tech laws of 2027", "")]


def test_build_story_is_the_feed_schema_and_under_the_source_cap():
    story = vb.build_story([{"title": "A", "text": "b c", "url": "", "src": []}], TODAY)
    assert story["source"] == "The Verge" and story["date"] == "2027-01-02" and story["title"] == "The Verge · Jan 2"
    assert story["sections"][0]["name"] == "The Verge" and story["sections"][0]["items"][0]["title"] == "A"
    assert vb.TOP_N <= vb.feed_policy.cap_for("The Verge")


def test_main_writes_the_day_file_skips_seen_and_a_second_run_adds(tmp_path, monkeypatch):
    out = tmp_path / "state" / "stories"
    monkeypatch.setattr(vb.tb, "fetch", lambda url, timeout=12: _page(HERO, POPULAR))
    monkeypatch.setattr(vb.tb, "gather", lambda c: "")
    monkeypatch.setattr(vb.tb, "_claude", lambda *a, **k: "")          # writer down: headlines only
    assert vb.main(["--out", str(out), "--top", "2"]) == 0
    path = out / f"verge-{date.today().isoformat()}.json"
    first = json.loads(path.read_text())
    assert [i["title"] for i in first["sections"][0]["items"]] == ["What to expect at CES 2027", "Meet the new tech laws of 2027"]
    assert len(json.loads((tmp_path / "state" / "verge-seen.json").read_text())) == 2
    assert vb.main(["--out", str(out), "--top", "2"]) == 0             # only the Pixel story is new
    second = json.loads(path.read_text())
    assert [i["title"] for i in second["sections"][0]["items"]] == [
        "What to expect at CES 2027", "Meet the new tech laws of 2027", "Google raises Pixel 11 prices by up to $350"]
    assert vb.main(["--out", str(out)]) == 0 and json.loads(path.read_text()) == second   # nothing new: untouched


def test_the_desktop_reader_loads_a_verge_file(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "personal-dashboard"))
    import jmreads_stories as js
    d = tmp_path / "state" / "stories"
    d.mkdir(parents=True)
    story = vb.build_story([{"title": "A", "text": "b c", "url": "", "src": ["https://www.theverge.com/tech/1/a"]}], TODAY)
    (d / "verge-2027-01-02.json").write_text(json.dumps(story))
    (d / "techmeme-2027-01-02.json").write_text(json.dumps({**story, "source": "Techmeme"}))
    got = js.load_stories(today=TODAY, stories_dir=d)
    assert [s["source"] for s in got] == ["Techmeme", "The Verge"]     # the morning brief still leads the day
    assert got[1]["sections"][0]["items"][0].keys() == {"title", "text", "url", "key", "vote", "report"}   # src stays on disk
