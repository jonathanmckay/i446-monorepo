"""Pictures for want-to-read essays and papers (2026-12-17). No network: every
fetch is stubbed."""
import jmreads as j

JPG = b"\xff\xd8\xff" + b"x" * 3000
PNG = b"\x89PNG" + b"x" * 3000


def quiet(monkeypatch):
    """Every catalogue and paper source comes back empty."""
    for name in ("_ol_search", "_itunes", "_gbooks_thumb"):
        monkeypatch.setattr(j, name, lambda *a, **k: None)
    monkeypatch.setattr(j, "_ol_isbns", lambda *a, **k: [])
    monkeypatch.setattr(j, "_paper_page", lambda b: None)
    monkeypatch.setattr(j, "_image", lambda url: JPG if url else None)


def test_link_image_reads_og_tag_in_either_attribute_order(monkeypatch):
    pages = {
        "https://a.example/post/": b'<meta content="/img/card.jpg?a=1&amp;b=2" property="og:image">',
        "https://b.example/": b"<meta name='twitter:image' content='https://cdn.example/t.png'>",
        "https://c.example/": b"<meta property='og:title' content='no picture here'>",
    }
    monkeypatch.setattr(j, "_get", lambda url, **k: pages.get(url))
    assert j._link_image("https://a.example/post/") == "https://a.example/img/card.jpg?a=1&b=2"
    assert j._link_image("https://b.example/") == "https://cdn.example/t.png"
    assert j._link_image("https://c.example/") is None
    assert j._link_image(None) is None


def test_essay_row_gets_its_links_picture(monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(j, "_link_image", lambda link: "https://cdn.example/card.jpg")
    row = {"title": "Malleable Software", "author": "Litt et al.", "note": "", "isbn": "",
           "link": "https://www.inkandswitch.com/essay/malleable-software/"}
    assert j.fetch_cover(row) == (JPG, "link-image")


def test_catalogue_cover_beats_the_link_picture(monkeypatch):
    """A book row with a publisher link keeps its real cover: the cache key is
    shared with a later review of the same title."""
    quiet(monkeypatch)
    monkeypatch.setattr(j, "_ol_search", lambda t, a: "https://covers.example/real.jpg")
    monkeypatch.setattr(j, "_link_image", lambda link: 1 / 0)
    row = {"title": "1873", "author": "Liaquat Ahamed", "note": "", "isbn": "", "link": "https://p.example/1873"}
    assert j.fetch_cover(row)[1] == "openlibrary-search"


def test_review_books_never_use_the_essay_sources(monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(j, "_link_image", lambda link: 1 / 0)
    monkeypatch.setattr(j, "_paper_page", lambda b: 1 / 0)
    assert j.fetch_cover({"title": "Obscure", "author": "Nobody", "isbn": ""}) == (None, "none")


def test_translator_is_tried_as_the_author(monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(j, "_ol_search", lambda t, a: "https://covers.example/x.jpg" if a == "Sherman Jackson" else None)
    row = {"title": "On the Boundaries of Theological Tolerance in Islam", "author": "Al-Ghazali",
           "note": "Faysal al-Tafriqa; tr. Sherman Jackson", "isbn": "", "link": None}
    assert j.fetch_cover(row)[1] == "openlibrary-translator"
    assert j._translator("tr. T.J. Winter") == "T.J. Winter"
    assert j._translator("Ihya Book 38") == ""


def test_paper_first_page_is_used_as_bytes(monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(j, "_paper_page", lambda b: PNG)
    row = {"title": "Attention Is All You Need", "author": "Vaswani et al 2017", "note": "", "isbn": "", "link": None}
    assert j.fetch_cover(row) == (PNG, "paper-first-page")


def test_author_guard_ignores_et_al_and_years():
    assert j._author_tokens("Vaswani et al 2017") == ["vaswani"]
    assert j._author_ok("Vaswani et al 2017", ["Ashish Vaswani", "Noam Shazeer"])
    assert not j._author_ok("Vaswani et al 2017", ["Cem Subakan", "Et Al"])


def test_openalex_title_search_needs_title_and_author(monkeypatch):
    works = {"results": [
        {"title": "Attention Is All You Need In Speech Separation",
         "authorships": [{"author": {"display_name": "Cem Subakan"}}],
         "best_oa_location": {"pdf_url": "https://x.example/wrong.pdf"}},
        {"title": "Attention Is All You Need",
         "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
         "best_oa_location": {"pdf_url": "https://x.example/right.pdf"}, "locations": []},
    ]}
    monkeypatch.setattr(j, "_json", lambda url: works)
    assert j._openalex_pdf("Attention Is All You Need", "Vaswani et al 2017", None) == ["https://x.example/right.pdf"]
    # A DOI link is trusted as is (OpenAlex titles it "XIV—Cluelessness").
    doi = {"results": [{"title": "XIV—Cluelessness", "authorships": [],
                        "best_oa_location": {"pdf_url": "https://x.example/c.pdf"}}]}
    monkeypatch.setattr(j, "_json", lambda url: doi)
    assert j._openalex_pdf("Cluelessness", "Hilary Greaves", "https://doi.org/10.1093/arisoc/aow018") == ["https://x.example/c.pdf"]


def test_to_read_rows_are_never_fetched_inline(monkeypatch, tmp_path):
    """Their lookups fetch pages and PDFs; /api/reads must not wait on them."""
    monkeypatch.setattr(j, "COVER_DIR", tmp_path / "covers")
    monkeypatch.setattr(j, "load_to_read", lambda: [
        {"id": "", "title": "An Essay", "author": "Someone", "note": "", "isbn": "", "link": "https://e.example/"}])
    inline, background = [], []
    monkeypatch.setattr(j, "fill_covers", lambda books, **k: inline.extend(books) or {})
    monkeypatch.setattr(j, "_background_fill", lambda books: background.extend(books))
    j.build(reviews_dir=tmp_path / "reviews", blog_dir=tmp_path / "blog", stories_dir=tmp_path / "stories")
    assert inline == [] and [b["title"] for b in background] == ["An Essay"]


def test_retry_looks_again_at_recorded_misses(monkeypatch, tmp_path):
    monkeypatch.setattr(j, "COVER_DIR", tmp_path)
    calls = []
    monkeypatch.setattr(j, "fetch_cover", lambda b: (calls.append(b["title"]), (JPG, "link-image"))[1])
    row = {"title": "An Essay", "author": "Someone", "isbn": "", "link": None}
    j._save_index({j.cover_key(row): {"src": "none", "t": j.time.time(), "title": "An Essay"}})
    assert j.fill_covers([row]) == {} and calls == []
    assert j.fill_covers([row], retry=True) == {"link-image": 1}
    assert j.cover_path(j.cover_key(row))
