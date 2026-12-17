"""videos.py: trailer title parsing, the gross filter, merge-not-rebuild."""
import json
from datetime import date, datetime, timezone

import videos

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


def v(vid, title, desc="Synopsis: a film.\nWatch More:\nboilerplate"):
    return {"vid": vid, "title": title, "when": NOW, "desc": desc}


def test_film_key_keeps_new_trailers_only():
    assert videos.film_key("Mr. Irrelevant Final Trailer (2026)") == ("mr irrelevant 2026", "Mr. Irrelevant")
    assert videos.film_key("Narnia: The Magician's Nephew Trailer #2 (2027)")[1] == "Narnia: The Magician's Nephew"
    assert videos.film_key("The Young People Teaser Trailer (2027)")[1] == "The Young People"
    for junk in ("New Trailers This Week | Week 50", "The Prestige 20th Anniversary Re-Release Trailer (2027)",
                 "Werwulf Featurette - Cast (2026)", "The Debut - Nosy Neighbors Now Playing! (2026)",
                 "Puella Magi Madoka Magica the Movie: Rebellion Re-Release Trailer (2027)  | Jan 2"):
        assert videos.film_key(junk) is None, junk


def test_clean_cuts_boilerplate_links_and_chapters():
    d = "Summary line one.\nhttps://x.y\n00:00 Intro\n► Buy: https://f.com\nPatreon: https://p\nafter"
    assert videos.clean(d, r"patreon") == "Summary line one."


def test_build_keeps_big_films_and_remembers_only_yes():
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return json.dumps([{"i": 1, "gross_musd": 650, "why": "Narnia franchise, Gerwig"},
                           {"i": 2, "gross_musd": 12, "why": "small drama"}, {"i": 9, "gross_musd": 900, "why": "bogus"}])

    trailers = [v("a", "Narnia: The Magician's Nephew Trailer #2 (2027)"), v("b", "Karōshi Trailer #2 (2027)"),
                v("c", "Werwulf Featurette - Cast (2026)")]
    new, settled, films = videos.build([v("p", "Frontlines And Lies", "Sum.\nPatreon: x")], trailers, set(), {}, ask)
    assert [i["vid"] for i in new["Trailers"]] == ["a"] and new["Trailers"][0]["text"].startswith("Est. $650m worldwide.")
    assert new["Trailers"][0]["url"] == "https://www.youtube.com/watch?v=a"
    assert [i["text"] for i in new["Perun"]] == ["Sum."]
    assert settled == {"a", "b", "c", "p"} and list(films) == ["narnia the magician s nephew 2027"]
    # A later trailer of a remembered film ships with no call; seen videos are skipped.
    asked.clear()
    new2, _, _ = videos.build([], [v("d", "Narnia: The Magician's Nephew Final Trailer (2027)"), trailers[0]], {"a"}, films, ask)
    assert [i["vid"] for i in new2["Trailers"]] == ["d"] and not asked


def test_failed_call_leaves_trailers_unseen_but_ships_perun():
    new, settled, films = videos.build([v("p", "Perun video")], [v("a", "Big Film Trailer (2027)")], set(), {}, lambda _: "")
    assert settled == {"p"} and not new["Trailers"] and len(new["Perun"]) == 1 and films == {}


def test_merge_appends_and_never_rewrites_existing_items():
    day = date(2026, 12, 17)
    first = videos.merge(None, {"Perun": [videos._item(v("p", "T"), "old text")], "Trailers": []}, day)
    again = videos.merge(first, {"Perun": [videos._item(v("p", "T"), "EDITED")],
                                 "Trailers": [videos._item(v("a", "X Trailer (2027)"), "t")]}, day)
    assert [s["name"] for s in again["sections"]] == ["Perun", "Trailers"]
    assert again["sections"][0]["items"][0]["text"] == "old text"
    assert videos.merge(None, {"Perun": [], "Trailers": []}, day) is None
