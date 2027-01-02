"""jmreads: a Goodreads-style reading page for the personal dashboard.

Data source: the hcmc reviews database (~/vault/hcmc/reviews/<year>/*.md),
which is what the o315 blog publishes from. Each file's YAML frontmatter is a
book (or film); /book and /bookreview write these files. The o315 blog's own
content/reviews/ is used to link a published review.

Served by dashboard.py at /jmreads (page) and /api/reads (JSON). Mostly
read-only; the two writes are save_draft (append jotted thoughts to a review
file as a dated blockquote) and delete_record (remove a book's file),
both behind POST endpoints (2026-10-18).
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import jmreads_stories

REVIEWS_DIR = Path.home() / "vault" / "hcmc" / "reviews"
BLOG_REVIEWS_DIR = Path.home() / "vault" / "hcmp" / "o315" / "blog" / "content" / "reviews"
BLOG_URL = "https://jonathanmckay.com/reviews/{slug}/"
TO_READ_FILE = Path.home() / "vault" / "hcmc" / "to-read.md"

# Annual book goal for the reading challenge. Placeholder until JM sets it.
READING_GOALS = {2026: 60}   # matches the Goodreads 2026 challenge (2026-10-05)
DEFAULT_GOAL = 52

FEED_LIMIT = 60
API_TTL = 600            # seconds; the vault changes a few times a day at most
COVER_MISS_RETRY_DAYS = 7
SYNC_COVER_LIMIT = 5        # new covers fetched inline before responding

_cache: dict = {"t": 0.0, "data": None}
_cache_lock = threading.Lock()
_cover_lock = threading.Lock()


# --- parsing -----------------------------------------------------------------

def _parse_scalar(v: str):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def parse_file(path: Path) -> tuple[dict, str] | None:
    """Minimal frontmatter reader: flat `key: value` lines are all this
    database uses for the fields jmreads needs (lists like tags/related are
    skipped). Returns (frontmatter, body) or None if there is no frontmatter."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    fm: dict = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m and m.group(2) and not m.group(2).startswith("["):
            fm[m.group(1)] = _parse_scalar(m.group(2))
    body = text[end + 4:].lstrip("\n")
    return fm, body


def _date(v) -> date | None:
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        try:
            return datetime.strptime(v[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def review_excerpt(body: str, limit: int = 320) -> str:
    """Plain-text start of the review. Drops the stub's 'Subjects:' line, the
    bold title line that opens every /bookreview review, and markdown."""
    lines = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith("Subjects:") or s.startswith("<!--") or s.startswith(">"):
            continue
        if re.fullmatch(r"\*\*[^*]+\*\*", s):      # the bold title line
            continue
        if s.startswith("#"):
            continue
        lines.append(s)
    text = " ".join(lines)
    text = re.sub(r"!\[\[[^\]]*\]\]", "", text)
    text = re.sub(r"\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_`]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def headline(body: str) -> str:
    m = re.search(r"^\s*\*\*([^*]+)\*\*\s*$", body, re.M)
    return m.group(1).strip() if m else ""


# --- covers ------------------------------------------------------------------
#
# Covers are resolved server-side and cached on disk, then served from
# /jmreads/cover/<key>, so the page never waits on Open Library's slow
# redirects. Lookup order per book: Open Library by ISBN, Google Books by
# ISBN, Open Library title+author search, Google Books title+author search.
# A background thread fills misses so /api/reads never blocks on the network.

COVER_DIR = Path.home() / ".cache" / "jmreads-covers"
_UA = {"User-Agent": "jmreads/1.0 (personal dashboard)"}
_filling = threading.Event()


def cover_key(b: dict) -> str:
    import hashlib
    raw = (b.get("isbn") or f"{b['title']}|{b.get('author', '')}").lower()
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def cover_path(key: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-f]{16}", key or ""):
        return None
    p = COVER_DIR / f"{key}.jpg"
    return p if p.exists() else None


def _get(url: str, timeout: float = 6.0, headers: dict | None = None,
         cap: int | None = None, deadline: float | None = None) -> bytes | None:
    """GET a URL. `cap` stops reading after that many bytes (the truncated body
    is returned); `deadline` bounds the whole download in seconds, where
    `timeout` only bounds each socket read."""
    try:
        req = urllib.request.Request(url, headers=headers or _UA)
        end = time.time() + deadline if deadline else None
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if cap is None and end is None:
                return r.read()
            buf = bytearray()
            while chunk := r.read(65536):
                buf += chunk
                if cap and len(buf) >= cap:
                    break
                if end and time.time() > end:
                    return None
            return bytes(buf)
    except Exception:
        return None


def _json(url: str):
    raw = _get(url)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _image(url: str | None) -> bytes | None:
    """Download and sanity-check an image (real covers are several KB)."""
    if not url:
        return None
    data = _get(url, timeout=10)
    if data and len(data) > 2500 and data[:3] in (b"\xff\xd8\xff", b"\x89PN", b"GIF", b"RIF"):
        return data
    return None


def _gbooks_thumb(query: str) -> str | None:
    d = _json("https://www.googleapis.com/books/v1/volumes?maxResults=5&q=" + urllib.parse.quote(query))
    for item in (d or {}).get("items", []):
        links = item.get("volumeInfo", {}).get("imageLinks", {})
        url = links.get("thumbnail") or links.get("smallThumbnail")
        if url:
            url = url.replace("http://", "https://").replace("&edge=curl", "")
            return re.sub(r"zoom=\d", "zoom=1", url)
    return None


def _ol_search(title: str, author: str) -> str | None:
    q = {"title": re.sub(r":.*$", "", title).strip(), "limit": "5", "fields": "cover_i"}
    if author:
        q["author"] = author.split(",")[0].strip()
    d = _json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(q))
    for doc in (d or {}).get("docs", []):
        if doc.get("cover_i"):
            return f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-M.jpg"
    return None


def _isbn10(isbn: str) -> str | None:
    isbn = re.sub(r"[^0-9Xx]", "", isbn or "")
    if len(isbn) == 10:
        return isbn.upper()
    if len(isbn) == 13 and isbn.startswith("978"):
        core = isbn[3:12]
        ck = (11 - sum((10 - i) * int(c) for i, c in enumerate(core)) % 11) % 11
        return core + ("X" if ck == 10 else str(ck))
    return None


def _amazon(isbn: str) -> str | None:
    """Amazon's public cover image by ISBN-10. A missing cover comes back as a
    tiny placeholder, which _image()'s size check rejects."""
    i10 = _isbn10(isbn)
    return f"https://images-na.ssl-images-amazon.com/images/P/{i10}.01.LZZZZZZZ.jpg" if i10 else None


def _ol_isbns(title: str, author: str) -> list[str]:
    """ISBNs of editions matching title AND author (never title alone)."""
    if not author:
        return []
    q = {"title": title, "author": author, "limit": "3", "fields": "isbn"}
    d = _json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(q))
    out: list[str] = []
    for doc in (d or {}).get("docs", []):
        for i in doc.get("isbn", []):
            if _isbn10(i) and i not in out:
                out.append(i)
    return out[:6]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _itunes(title: str, author: str) -> str | None:
    """Apple Books (ebook, then audiobook) cover, matched on title AND author.
    Finds covers Open Library and Amazon lack: new fiction, Great Courses
    lectures, photo books (2026-10-05: Teo's Durumi, Understanding Japan,
    Dune: Exposures, Dad Brain, The Virtues all hit)."""
    if not author:
        return None
    last = _norm(author).split()[-1]
    want = _norm(title)
    for media in ("ebook", "audiobook"):
        q = urllib.parse.urlencode({"media": media, "limit": "5", "term": f"{title} {author}"})
        d = _json("https://itunes.apple.com/search?" + q)
        for x in (d or {}).get("results", []):
            name = _norm(x.get("trackName") or x.get("collectionName"))
            if last in _norm(x.get("artistName")) and (name.startswith(want) or want.startswith(name)):
                art = x.get("artworkUrl100") or ""
                if art:
                    return re.sub(r"/\d+x\d+bb\.", "/600x600bb.", art)
    return None


# --- pictures for essays and papers (want-to-read rows, 2026-12-17) ----------
#
# A to-read row carries a "link" key (load_books dicts do not). Rows the book
# catalogues miss get, in order: the linked page's social-card image, then
# the first page of an open-access PDF of the paper.

_BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
               "Accept": "text/html,application/pdf,*/*"}
_META_IMAGE = ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src")
PDF_CAP = 30 * 1024 * 1024


def _link_image(link: str | None) -> str | None:
    """The og:image / twitter:image a page advertises, as an absolute URL."""
    if not link:
        return None
    raw = _get(link, timeout=10, headers=_BROWSER_UA, cap=400_000, deadline=15)
    if not raw:
        return None
    found: dict = {}
    for tag in re.findall(r"<meta\b[^>]*>", raw.decode("utf-8", "replace"), re.I):
        name = re.search(r"""(?:property|name)\s*=\s*["']([^"']+)["']""", tag, re.I)
        content = re.search(r"""content\s*=\s*["']([^"']+)["']""", tag, re.I)
        if name and content and name[1].lower() in _META_IMAGE:
            found.setdefault(name[1].lower(), html.unescape(content[1]).strip())
    for key in _META_IMAGE:
        if found.get(key):
            return urllib.parse.urljoin(link, found[key])
    return None


def _translator(note: str | None) -> str:
    """"tr. Sherman Jackson" out of a row's parenthetical: catalogues often file
    a translation under the translator."""
    m = re.search(r"\btr\.\s+([^;)]+)", note or "")
    return m[1].strip() if m else ""


def _author_tokens(author: str) -> list[str]:
    """Surname-ish words of an author cell ("Vaswani et al 2017" -> vaswani)."""
    return [w for w in _norm(author).split() if len(w) >= 4 and w.isalpha()]


def _author_ok(author: str, names: list[str]) -> bool:
    want = _author_tokens(author)
    have = set(_norm(" ".join(names)).split())
    return not want or any(w in have for w in want)


def _arxiv_pdf(title: str, author: str) -> list[str]:
    q = urllib.parse.urlencode({"search_query": f'ti:"{title}"', "max_results": "5"})
    raw = _get("https://export.arxiv.org/api/query?" + q, timeout=15)
    out = []
    for entry in re.findall(r"<entry>(.*?)</entry>", (raw or b"").decode("utf-8", "replace"), re.S):
        t = re.search(r"<title>(.*?)</title>", entry, re.S)
        i = re.search(r"<id>https?://arxiv\.org/abs/([^<v]+)", entry)
        if t and i and _norm(html.unescape(t[1])) == _norm(title) \
                and _author_ok(author, re.findall(r"<name>(.*?)</name>", entry)):
            out.append(f"https://arxiv.org/pdf/{i[1]}")
    return out


def _openalex_pdf(title: str, author: str, link: str | None) -> list[str]:
    """Open-access PDF URLs for a paper: by DOI when the row links to one
    (trusted as is), else by title search, which must match title and author."""
    doi = re.search(r"doi\.org/(10\.[^\s?#]+)", link or "")
    flt = f"doi:{doi[1]}" if doi else "title.search:" + re.sub(r"[,:|]", " ", title)
    q = urllib.parse.urlencode({"filter": flt, "per-page": "5",
                                "select": "title,authorships,best_oa_location,locations"})
    d = _json("https://api.openalex.org/works?" + q) or {}
    out: list[str] = []
    for w in d.get("results", []):
        if not doi:
            names = [a.get("author", {}).get("display_name", "") for a in w.get("authorships", [])]
            if not _norm(w.get("title")).startswith(_norm(title)) or not names \
                    or not _author_ok(author, names) or not _author_tokens(author):
                continue
        for loc in [w.get("best_oa_location")] + (w.get("locations") or []):
            u = (loc or {}).get("pdf_url")
            if u and u not in out:
                out.append(u)
    return out[:4]


def _pdf_first_page(pdf: bytes) -> bytes | None:
    """Page 1 of a PDF as a PNG, rendered by macOS sips."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "in.pdf", Path(tmp) / "out.png"
            src.write_bytes(pdf)
            subprocess.run(["/usr/bin/sips", "-s", "format", "png", "-Z", "600", str(src), "--out", str(dst)],
                           capture_output=True, timeout=30, check=True)
            data = dst.read_bytes()
            return data if len(data) > 2500 and data[:3] == b"\x89PN" else None
    except Exception:
        return None


def _paper_page(b: dict) -> bytes | None:
    title, author = b["title"], b.get("author", "")
    for find in (lambda: _arxiv_pdf(title, author), lambda: _openalex_pdf(title, author, b.get("link"))):
        for url in find():
            pdf = _get(url, timeout=15, headers=_BROWSER_UA, cap=PDF_CAP, deadline=45)
            if pdf and pdf[:4] == b"%PDF" and len(pdf) < PDF_CAP:
                if png := _pdf_first_page(pdf):
                    return png
    return None


def fetch_cover(b: dict) -> tuple[bytes | None, str]:
    title = re.sub(r":.*$", "", b["title"]).strip()
    author = (b.get("author") or "").split(",")[0].strip()
    isbn = b.get("isbn")
    steps = []
    if isbn:
        steps.append(("openlibrary-isbn", lambda: f"https://covers.openlibrary.org/b/isbn/{isbn}-M.jpg?default=false"))
        steps.append(("amazon-isbn", lambda: _amazon(isbn)))
        steps.append(("google-isbn", lambda: _gbooks_thumb(f"isbn:{isbn}")))
    # Title variants: the part before a colon (subtitle dropped), the part
    # after it (review titles are "<headline>: <book>"), and with any
    # "(Series, #n)" suffix removed.
    variants = []
    for t in (b["title"], b["title"].split(":", 1)[-1], re.sub(r"\s*\([^)]*#\d+\)\s*$", "", b["title"])):
        t = re.sub(r":.*$", "", t).strip()
        if t and t not in variants:
            variants.append(t)
    for t in variants:
        steps.append(("openlibrary-search", lambda t=t: _ol_search(t, b.get("author", ""))))
    # Editions found by title+author, tried on Amazon (covers OL lacks).
    for t in variants:
        steps.append(("amazon-ol-edition", lambda t=t: next(
            (u for u in (_amazon(i) for i in _ol_isbns(t, author)) if u and _image(u)), None)))
    for t in variants:
        steps.append(("apple-books", lambda t=t: _itunes(t, author)))
    # Last resort, by hand: Goodreads blocks scripted downloads, so a cover
    # only Goodreads has is captured from the book page in Chrome and saved
    # into COVER_DIR with src "goodreads-capture" (done for Understanding
    # Japan, 2026-10-05).
    # No title-only search: without the author it matched the wrong book 4 of 4
    # times (2026-10-05). A text card beats a wrong cover.
    steps.append(("google-search", lambda: _gbooks_thumb(
        f'intitle:"{title}"' + (f' inauthor:"{author}"' if author else ""))))
    if tr := _translator(b.get("note")):
        for t in variants:
            steps.append(("openlibrary-translator", lambda t=t: _ol_search(t, tr)))
        for t in variants:
            steps.append(("amazon-ol-translator", lambda t=t: next(
                (u for u in (_amazon(i) for i in _ol_isbns(t, tr)) if u and _image(u)), None)))
    if "link" in b:
        # Essays and papers. After the catalogues on purpose: a review of the
        # same title+author shares this cache key, and a book should keep its
        # real cover rather than a publisher's social card.
        steps.append(("link-image", lambda: _link_image(b.get("link"))))
        steps.append(("paper-first-page", lambda: _paper_page(b)))
    for name, url_fn in steps:
        try:
            got = url_fn()   # a URL to download, or image bytes already in hand
            data = got if isinstance(got, bytes) else _image(got)
        except Exception:
            data = None
        if data:
            return data, name
    return None, "none"


def _index() -> dict:
    try:
        return json.loads((COVER_DIR / "index.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_index(idx: dict) -> None:
    COVER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = COVER_DIR / "index.json.tmp"
    tmp.write_text(json.dumps(idx, indent=0))
    tmp.replace(COVER_DIR / "index.json")


def fill_covers(books: list[dict], limit: int | None = None, retry: bool = False) -> dict:
    """Download covers for books that don't have one yet. Misses are retried
    after COVER_MISS_RETRY_DAYS, or at once with retry=True. Returns counts
    by source."""
    with _cover_lock:
        COVER_DIR.mkdir(parents=True, exist_ok=True)
        idx = _index()
        now = time.time()
        todo = []
        for b in books:
            k = cover_key(b)
            if cover_path(k):
                continue
            hit = idx.get(k)
            if hit and not retry and now - hit.get("t", 0) < COVER_MISS_RETRY_DAYS * 86400:
                continue
            todo.append((k, b))
        if limit:
            todo = todo[:limit]
        counts: dict = {}

        def work(item):
            k, b = item
            data, src = fetch_cover(b)
            return k, b, data, src

        with ThreadPoolExecutor(max_workers=6) as ex:
            for k, b, data, src in ex.map(work, todo):
                if data:
                    (COVER_DIR / f"{k}.jpg").write_bytes(data)
                idx[k] = {"src": src, "t": now, "title": b["title"]}
                counts[src] = counts.get(src, 0) + 1
        _save_index(idx)
        return counts


def attach_covers(books: list[dict]) -> list[dict]:
    """Point each book at its cached cover (or None) and return the ones still
    missing so a background fill can fetch them."""
    missing = []
    for b in books:
        k = cover_key(b)
        if cover_path(k):
            b["cover"] = f"/jmreads/cover/{k}"
        else:
            b["cover"] = None
            missing.append(b)
    return missing


def _background_fill(books: list[dict]) -> None:
    if _filling.is_set():
        return
    _filling.set()

    def run():
        try:
            if fill_covers(books):
                invalidate()   # next page load picks up the new covers
        finally:
            _filling.clear()
    threading.Thread(target=run, daemon=True).start()


# --- model -------------------------------------------------------------------

def load_books(reviews_dir: Path = REVIEWS_DIR, blog_dir: Path = BLOG_REVIEWS_DIR) -> list[dict]:
    books = []
    for path in sorted(reviews_dir.glob("*/*.md")):
        if not re.fullmatch(r"\d{4}", path.parent.name):
            continue
        parsed = parse_file(path)
        if not parsed:
            continue
        fm, body = parsed
        # Only real entries: year/folder index notes ("Reviews — 2099") are
        # type: index, and films/other media live in the same folders.
        if fm.get("type") != "review" or fm.get("media", "book") != "book":
            continue
        title = str(fm.get("title") or path.stem)
        slug = str(fm.get("slug") or path.stem)
        published = (blog_dir / f"{slug}.md").exists() and fm.get("draft") is not True
        excerpt = review_excerpt(body)
        hl = headline(body)
        # A stub's title is the book; a review's title is "<Title Line>: <Book>".
        book_title = title
        if hl and title.startswith(hl.rstrip(".?!")):
            book_title = title[len(hl.rstrip(".?!")):].lstrip(":?! ").strip() or title
        books.append({
            "id": path.stem,
            "title": book_title,
            "headline": hl,
            "author": str(fm.get("author") or ""),
            "isbn": str(fm.get("isbn") or ""),
            "pages": fm.get("pages") if isinstance(fm.get("pages"), int) else None,
            "score": fm.get("score") if isinstance(fm.get("score"), int) else None,
            "status": str(fm.get("status") or ""),
            "source": str(fm.get("source") or ""),
            "date": _date(fm.get("date")),
            "finished": _date(fm.get("finished")),
            "series": str(fm.get("series") or ""),
            "series_number": fm.get("series_number"),
            "excerpt": excerpt if len(excerpt) > 40 else "",
            "url": BLOG_URL.format(slug=slug) if published else None,
            "goodreads": fm.get("goodreads_review"),
            "reviewed": bool((excerpt if len(excerpt) > 40 else "") or isinstance(fm.get("score"), int)),
        })
    return books


def load_to_read(path: Path = TO_READ_FILE) -> list[dict]:
    """The want-to-read shelf, from the hcmc/to-read.md table
    (| Title | Link | 分 | Time | Area |). Only rows whose title cell reads
    `Title — Author` count as reading material; emails and chores in the same
    table are skipped, as are rows whose Link is "Done". Kept out of the
    reviews database so unread books never count toward the challenge."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or " — " not in cells[0] or cells[1].lower() == "done":
            continue
        title, author = (x.strip() for x in cells[0].rsplit(" — ", 1))
        note = ""
        m = re.match(r"^(.*?)\s*\((.+)\)\s*$", author)
        if m:   # "Al-Ghazali (tr. T.J. Winter)": keep the name clean for cover search
            author, note = m[1], m[2]
        link = re.search(r"\((https?://[^)]+)\)", cells[1])
        out.append({"id": "", "title": title, "author": author, "note": note,
                    "isbn": "", "link": link[1] if link else None})
    return out


def read_date(b: dict) -> date | None:
    """When the book counts as read, or None if it hasn't been."""
    if b["status"] == "reading":
        return None
    return b["finished"] or b["date"]


def build_events(books: list[dict]) -> list[dict]:
    ev = []
    for b in books:
        d, fin = b["date"], b["finished"]
        if b["source"] == "openlibrary":
            # Created by /book: the date is when it was added / started.
            if d:
                ev.append({"type": "started", "date": d, "book": b})
            if fin:
                ev.append({"type": "reviewed" if b["excerpt"] or b["score"] else "finished",
                           "date": fin, "book": b})
        elif d:
            # Written by /bookreview or imported: one event, read + rated/reviewed.
            ev.append({"type": "reviewed" if b["excerpt"] or b["score"] else "finished",
                       "date": d, "book": b})
    ev.sort(key=lambda e: (e["date"], {"started": 0, "finished": 1, "reviewed": 2}[e["type"]]),
            reverse=True)
    return ev


def build(today: date | None = None, reviews_dir: Path = REVIEWS_DIR,
          blog_dir: Path = BLOG_REVIEWS_DIR, covers: bool = True,
          stories_dir: Path | None = None) -> dict:
    today = today or date.today()
    books = load_books(reviews_dir, blog_dir)
    year = today.year
    read = [b for b in books if (rd := read_date(b)) and rd.year == year]
    read.sort(key=lambda b: read_date(b), reverse=True)
    reading = sorted([b for b in books if b["status"] == "reading"],
                     key=lambda b: b["date"] or date.min, reverse=True)
    events = build_events(books)[:FEED_LIMIT]
    to_read = load_to_read()

    shown = {id(b) for b in reading} | {id(b) for b in read} | {id(e["book"]) for e in events}
    if covers:
        shown_books = [b for b in books if id(b) in shown] + to_read
        missing = attach_covers(shown_books)
        if missing:
            # A few new books (the usual case: one just added via /book) are
            # fetched inline so the very next page load has their covers;
            # a large backlog goes to the background thread instead.
            # To-read rows never go inline: their essay/paper lookups fetch
            # pages and PDFs, far too slow to hold /api/reads for.
            inline = [b for b in missing if "link" not in b]
            if inline and len(inline) <= SYNC_COVER_LIMIT and not _filling.is_set():
                fill_covers(inline)
                missing = attach_covers(shown_books)
            if missing:
                _background_fill(missing)

    goal = READING_GOALS.get(year, DEFAULT_GOAL)
    day_of_year = (today - date(year, 1, 1)).days + 1
    days_in_year = (date(year + 1, 1, 1) - date(year, 1, 1)).days
    expected = goal * day_of_year / days_in_year
    rated = [b["score"] for b in read if b["score"]]

    def card(b):
        return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in b.items()}

    # Daily brief stories (jmreads_stories.py, 2026-11-21) are built apart from
    # the book events and merged only here, on ISO-date strings. Bodies ride
    # along inline so "Read" works from the offline archive (no fetch on click).
    feed = [{"type": e["type"], "date": e["date"].isoformat(), "book": card(e["book"])}
            for e in events]
    try:
        stories = jmreads_stories.load_stories(today=today, stories_dir=stories_dir)
    except Exception:
        stories = []
    feed += [{"type": "story", "date": s["date"], "story": s} for s in stories]
    feed.sort(key=lambda e: (e["date"], e["type"] == "story"), reverse=True)   # stable: books keep their order

    return {
        "year": year,
        "challenge": {
            "goal": goal,
            "read": len(read),
            "pct": round(100 * len(read) / goal) if goal else 0,
            "ahead": round(len(read) - expected),
            "pages": sum(b["pages"] or 0 for b in read),
            "avg_rating": round(sum(rated) / len(rated), 1) if rated else None,
            "reviews": sum(1 for b in read if b["excerpt"]),
        },
        "reading": [card(b) for b in reading],
        "to_read": [card(b) for b in to_read],
        "read": [card(b) for b in read],
        "feed": feed,
    }


# --- Anki sessions (2026-12-17) ------------------------------------------------
#
# The page reviews ten due cards through tools/jmreads-brief/anki_link.py, a
# CLI over a headless AnkiWeb-synced collection. It lives in its own venv, so
# every call is a subprocess; anki_link serialises them with a file lock.

ANKI_LINK = Path(__file__).resolve().parents[1] / "jmreads-brief" / "anki_link.py"


def anki(*args: str, timeout: float = 120) -> tuple[bool, dict]:
    """Run one anki_link command and return (ok, its JSON or {"error": ...})."""
    import sys
    try:
        r = subprocess.run([sys.executable, str(ANKI_LINK), *args], capture_output=True,
                           text=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, {"error": f"anki_link did not finish ({type(e).__name__})"}
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()
        return False, {"error": tail[-1] if tail else "anki_link failed"}
    try:
        return True, json.loads(r.stdout)
    except ValueError:
        return False, {"error": "anki_link returned no JSON"}


LAUNCHER = Path(__file__).with_name("open-claude-tab.sh")


NEW_NOTES = Path.home() / "vault/z_ibx/new-notes.md"
NEW_NOTES_URL = "obsidian://open?vault=vault&file=z_ibx%2Fnew-notes"


def request_review(book_id: str) -> tuple[bool, str]:
    """'Write review' (2026-11-04): seed a heading for the book in the notes
    inbox and hand back the Obsidian link that opens it. The heading carries
    an iw01 route to the book's own file, so /notes appends what JM writes
    under it to the review. (Was: ssh to Straylight to open a /bookreview
    Claude tab, which broke when Straylight stopped taking inbound ssh.)
    Takes a book id, never free text."""
    path = find_book_file(book_id)
    book = next((b for b in load_books() if b["id"] == book_id), None)
    if not path or not book:
        return False, f"unknown book {book_id}"
    rel = path.relative_to(REVIEWS_DIR.parents[1]).with_suffix("")   # vault-relative
    head = f"## {book['title']} review iw01 -> {rel}"
    text = NEW_NOTES.read_text(encoding="utf-8") if NEW_NOTES.exists() else ""
    if head not in text:
        with NEW_NOTES.open("a", encoding="utf-8") as f:
            f.write(("" if text.endswith("\n\n") or not text else "\n" if text.endswith("\n") else "\n\n")
                    + head + "\n\n")
    return True, NEW_NOTES_URL


def find_book_file(book_id: str) -> Path | None:
    """The review file whose stem is `book_id`, under a <year>/ folder of the
    reviews database. Stems are slugs (slugify in book-add.py: word chars and
    dashes), so anything else — in particular path separators and dots — is
    rejected outright rather than fed to glob."""
    if not book_id or not re.fullmatch(r"[\w-]+", book_id):
        return None
    for path in sorted(REVIEWS_DIR.glob(f"*/{book_id}.md")):
        if re.fullmatch(r"\d{4}", path.parent.name):
            return path
    return None


def save_draft(book_id: str, text: str) -> tuple[bool, str]:
    """Append web-jotted thoughts to the book's review file. Stored as a
    dated blockquote: review_excerpt skips `>` lines, so a draft never makes
    the book count as reviewed (or leak into the feed) — it just waits in the
    file for /bookreview to use."""
    path = find_book_file(book_id)
    if not path:
        return False, f"unknown book {book_id}"
    text = (text or "").strip()
    if not text:
        return False, "empty draft"
    stamp = date.today().isoformat()
    quoted = "\n".join("> " + ln for ln in f"draft {stamp}: {text}".splitlines())
    with path.open("a", encoding="utf-8") as f:
        f.write(f"\n{quoted}\n")
    invalidate()
    return True, str(path)


def view_review(book_id: str) -> tuple[bool, dict | str]:
    """'View' button (2026-11-04): the review file's body, read-only, for
    reading a review in the page without the blog or a Claude tab."""
    path = find_book_file(book_id)
    if not path:
        return False, f"unknown book {book_id}"
    parsed = parse_file(path)
    if not parsed:
        return False, f"unreadable {path.name}"
    fm, body = parsed
    return True, {"title": str(fm.get("title") or path.stem), "author": str(fm.get("author") or ""),
                  "score": fm.get("score") if isinstance(fm.get("score"), int) else None,
                  "status": str(fm.get("status") or ""), "body": body.strip()}


def delete_record(book_id: str) -> tuple[bool, str]:
    """Remove a book's review file from the vault (vault-autopush makes this
    recoverable from git history)."""
    path = find_book_file(book_id)
    if not path:
        return False, f"unknown book {book_id}"
    path.unlink()
    invalidate()
    return True, str(path)


def data(force: bool = False) -> dict:
    with _cache_lock:
        if not force and _cache["data"] and time.time() - _cache["t"] < API_TTL:
            return _cache["data"]
    d = build()
    with _cache_lock:
        _cache.update(t=time.time(), data=d)
    return d


def invalidate() -> None:
    with _cache_lock:
        _cache.update(t=0.0, data=None)


# --- page --------------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html>
<head>
<title>jmreads</title>
__SHARED_STYLE__
<style>
.reads { display: grid; grid-template-columns: 300px minmax(0, 1fr) 260px; gap: 32px; align-items: start; }
@media (max-width: 1100px) { .reads { grid-template-columns: 280px minmax(0, 1fr); } .shelf-col { display: none; } }
@media (max-width: 760px) { .reads { grid-template-columns: 1fr; } }
.serif { font-family: Georgia, 'Times New Roman', serif; }
.cover { width: 72px; height: 108px; object-fit: cover; border-radius: 3px; background: var(--badge-bg); flex: none;
         display: flex; align-items: center; justify-content: center; text-align: center; font-size: 9px; color: var(--h2);
         padding: 4px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,.35); }
.cover.lg { width: 96px; height: 144px; }
.cover.sm { width: 54px; height: 81px; }
.book-row { display: flex; gap: 14px; margin-bottom: 18px; }
.book-row .t { font-family: Georgia, serif; font-size: 15px; font-weight: bold; line-height: 1.3; }
.book-row .a { font-size: 12px; color: var(--h2); margin-top: 4px; }
.challenge .big { font-family: Georgia, serif; font-size: 20px; line-height: 1.4; }
.bar { height: 10px; background: var(--badge-bg); border-radius: 5px; overflow: hidden; margin: 10px 0 6px; }
.bar > div { height: 100%; background: #9a8b6c; }
.stat-line { font-size: 12px; color: var(--h2); line-height: 1.8; }
.ev { display: flex; gap: 14px; padding: 18px 0; border-bottom: 1px solid var(--grid); }
.ev:last-child { border-bottom: none; }
#ankiEv { border-bottom: 1px solid var(--grid); }
.ev .who { font-size: 13px; line-height: 1.5; }
.ev .who b { font-weight: bold; }
.ev .when { font-size: 11px; color: var(--h2); white-space: nowrap; margin-left: auto; padding-left: 12px; }
.ev .head { display: flex; align-items: baseline; }
.avatar { width: 36px; height: 36px; border-radius: 50%; background: var(--nav); color: var(--nav-text); flex: none;
          display: flex; align-items: center; justify-content: center; font-size: 12px; letter-spacing: 1px; }
.stars { color: #e87400; letter-spacing: 1px; font-size: 14px; }
.stars .off { color: var(--tick); }
.ev .excerpt { font-family: Georgia, serif; font-size: 14px; line-height: 1.6; margin: 8px 0; }
.ev .hl { font-family: Georgia, serif; font-weight: bold; font-size: 15px; margin-top: 6px; }
.bookbox { display: flex; gap: 14px; border: 1px solid var(--grid); border-radius: 6px; padding: 12px; margin-top: 10px; }
.bookbox .t { font-family: Georgia, serif; font-size: 16px; font-weight: bold; }
.bookbox .a { font-size: 12px; color: var(--h2); margin-top: 4px; }
.links a { font-size: 12px; color: var(--nav-text); text-decoration: none; border-bottom: 1px dotted var(--nav-text); margin-right: 10px; }
.shelf { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
.shelf > div { min-width: 0; }
.shelf .cover { width: 100%; height: auto; aspect-ratio: 2 / 3; display: block; font-size: 7px; }
.muted { color: var(--h2); font-size: 12px; }
.anki-frame { position: relative; margin: 8px 0; }
.anki-frame iframe { width: 100%; height: 150px; border: 1px solid var(--grid); border-radius: 4px; background: #fff; display: block; }
.anki-cover { position: absolute; inset: 0; cursor: pointer; }   /* keeps focus (and keys) out of the iframe */
.anki-grades { display: flex; gap: 6px; }
.anki-grades button { flex: 1; font: 12px Georgia, serif; padding: 6px 2px; border-radius: 3px; cursor: pointer;
                      background: var(--badge-bg); color: inherit; border: 1px solid var(--grid); line-height: 1.4; }
.anki-grades button:disabled { opacity: .5; cursor: default; }
.anki-grades small { display: block; color: var(--h2); font-size: 10px; }
.review-btn { font: 12px Georgia, serif; padding: 5px 12px; margin-right: 10px; border-radius: 3px; cursor: pointer;
              background: #409d69; color: #fff; border: 1px solid #357f55; }
.review-btn:disabled { background: var(--badge-bg); color: var(--h2); border-color: var(--grid); cursor: default; }
.draft-btn { font: 12px Georgia, serif; padding: 5px 12px; margin-right: 10px; border-radius: 3px; cursor: pointer;
             background: #3f6ea5; color: #fff; border: 1px solid #335a87; }
.draft-btn:disabled { background: var(--badge-bg); color: var(--h2); border-color: var(--grid); cursor: default; }
.del-link { font-size: 12px; color: #c0392b !important; border-bottom: 1px dotted #c0392b !important;
            text-decoration: none; cursor: pointer; }
#viewDlg { position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 30;
           display: none; align-items: center; justify-content: center; }
#viewDlg.show { display: flex; }
#viewDlg .box { background: var(--badge-bg, #222); border: 1px solid var(--grid); border-radius: 8px;
                padding: 18px 22px; width: min(720px, 92vw); max-height: 85vh; overflow-y: auto; }
#viewDlg h3 { margin: 0 0 4px; font-family: Georgia, serif; font-size: 18px; }
#viewDlg .body { font: 15px/1.65 Georgia, serif; margin-top: 12px; }
#viewDlg .body p { margin: 0 0 12px; }
#viewDlg .body blockquote { margin: 0 0 12px; padding-left: 12px; border-left: 3px solid var(--grid); color: var(--h2); }
#viewDlg .row { display: flex; justify-content: flex-end; margin-top: 10px; }
#viewDlg button { font: 12px Georgia, serif; padding: 6px 14px; border-radius: 3px; cursor: pointer;
                  background: var(--badge-bg); color: var(--h2); border: 1px solid var(--grid); }
.view-btn { font: 12px Georgia, serif; padding: 5px 12px; margin-right: 10px; border-radius: 3px; cursor: pointer;
            background: var(--badge-bg); color: var(--nav-text); border: 1px solid var(--grid); }
.shelf .stars { font-size: 9px; letter-spacing: 0; display: block; text-align: center; margin-top: 2px; }
.story-av { background: #e3120b; color: #fff; font-family: Georgia, serif; font-size: 16px; letter-spacing: 0; }
.story-av-alt { background: #2b6cb0; }
.thumbs { display: flex; gap: 6px; margin: -4px 0 14px; }
.thumb { background: none; border: 1px solid #c9c9c9; border-radius: 14px; padding: 2px 12px; font-size: 15px; cursor: pointer; }
.story-bullets .thumbs { margin: 6px 0 4px; }
.thumbs { align-items: center; }
.thumb-msg { font: 12px ui-monospace, monospace; color: #2e9d55; opacity: 0; transition: opacity .25s; margin-left: 4px; }
.thumb-msg.show { opacity: 1; }
.thumb-msg.pending { color: #888; }
.thumb-msg.err { color: #d0453a; }
.thumb.pop { animation: thumbpop .25s ease-out; }
@keyframes thumbpop { 0% { transform: scale(1); } 50% { transform: scale(1.3); } 100% { transform: scale(1); } }
.thumb:hover { border-color: #888; }
.thumb.on[data-v="1"] { background: #dff3e4; border-color: #2e9d55; }
.thumb.on[data-v="-1"] { background: #fbe3e1; border-color: #d0453a; }
.report-slot:empty { display: none; }
.report-slot { margin: 2px 0 12px; }
.story-bullets .report-slot { margin: 2px 0 6px; }
.report { border-left: 3px solid #2e9d55; padding: 2px 0 2px 10px; }
.report summary { font: 12px ui-monospace, monospace; color: #2e9d55; cursor: pointer; }
.report-body { font-family: Georgia, serif; font-size: 14px; line-height: 1.55; margin-top: 6px; }
.report-wait { font: 12px ui-monospace, monospace; color: #888; }
.story-bullets { font-family: Georgia, serif; font-size: 14px; line-height: 1.55; margin: 8px 0 10px; padding-left: 18px; }
.story-bullets li { margin-bottom: 6px; }
.ev.story-row { padding: 10px 0; align-items: flex-start; }
.story-peek { font-family: Georgia, serif; font-size: 13px; line-height: 1.5; color: var(--muted); margin-top: 3px; }
.story-row .avatar { width: 24px; height: 24px; font-size: 12px; margin: 0 6px; }
.story-link { cursor: pointer; }
.story-sec h4 { font: bold 16px Georgia, serif; margin: 22px 0 10px; padding-top: 14px; border-top: 1px solid var(--grid); }
.story-sec:first-child h4 { border-top: none; padding-top: 0; margin-top: 0; }
.story-sec h4 .muted { font-weight: normal; margin-left: 6px; }
#viewDlg .body a { color: inherit; }
.story-link:hover { text-decoration: underline; }
#draftDlg { position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 30;
            display: none; align-items: center; justify-content: center; }
#draftDlg.show { display: flex; }
#draftDlg .box { background: var(--badge-bg, #222); border: 1px solid var(--grid); border-radius: 8px;
                 padding: 18px; width: min(560px, 92vw); }
#draftDlg h3 { margin: 0 0 10px; font-family: Georgia, serif; font-size: 16px; }
#draftDlg textarea { width: 100%; min-height: 160px; box-sizing: border-box; font: 14px/1.5 Georgia, serif;
                     padding: 10px; border: 1px solid var(--grid); border-radius: 5px;
                     background: var(--bg, #fff); color: inherit; resize: vertical; }
#draftDlg .row { display: flex; gap: 10px; justify-content: flex-end; margin-top: 12px; }
#draftDlg button { font: 12px Georgia, serif; padding: 6px 14px; border-radius: 3px; cursor: pointer; }
#draftDlg .save { background: #3f6ea5; color: #fff; border: 1px solid #335a87; }
#draftDlg .cancel { background: var(--badge-bg); color: var(--h2); border: 1px solid var(--grid); }
</style>
</head>
<body>
<div class="topbar">
  <h1>JM · READS</h1>
  <span>
    <a class="nav-link" href="http://ix:5555">JM-AI-DASH</a>
    <a class="nav-link" href="http://ix:5556">M5X2 AI</a>
    <a class="nav-link" href="/more">MORE</a>
    <a class="nav-link" href="/">← JM DASHBOARD</a>
  </span>
</div>

<div class="reads">
  <div>
    <div class="card" style="margin-bottom:24px">
      <h2>Currently Reading</h2>
      <div id="reading"><div class="muted">loading…</div></div>
    </div>
    <div class="card challenge" style="margin-bottom:24px">
      <h2 id="chTitle">Reading Challenge</h2>
      <div id="challenge"><div class="muted">loading…</div></div>
    </div>
    <div class="card">
      <h2>Want to Read</h2>
      <div id="toread"><div class="muted">loading…</div></div>
    </div>
  </div>

  <div class="card">
    <h2>Updates</h2>
    <!-- Anki leads the feed (2026-12-17, JM: "I don't see an anki card in my
         feed"). Outside #feed, which is rebuilt from /api/reads. -->
    <div class="ev" id="ankiEv">
      <div class="avatar story-av story-av-alt">A</div>
      <div style="flex:1; min-width:0">
        <div class="head"><div class="who"><span class="muted">flashcards</span> <b class="serif">Anki</b></div></div>
        <div id="anki" style="margin-top:8px"><button class="review-btn" id="ankiStart">Review 10 cards</button></div>
      </div>
    </div>
    <div id="feed"><div class="muted">loading…</div></div>
  </div>

  <div class="card shelf-col">
    <h2 id="shelfTitle">Read This Year</h2>
    <div class="shelf" id="shelf"></div>
  </div>
</div>

<div id="viewDlg">
  <div class="box">
    <h3 id="viewTitle"></h3>
    <div class="muted" id="viewMeta"></div>
    <div class="body" id="viewBody"></div>
    <div class="row"><button onclick="closeView()">Close</button></div>
  </div>
</div>

<div id="draftDlg">
  <div class="box">
    <h3 id="draftTitle">Draft</h3>
    <textarea id="draftText" placeholder="Jot thoughts for the review…"></textarea>
    <div class="row">
      <button class="cancel" onclick="closeDraft()">Cancel</button>
      <button class="save" id="draftSave" onclick="saveDraft()">Save draft</button>
    </div>
  </div>
</div>

<script>
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function cover(b, cls) {
  const label = `<div class="cover ${cls||''} serif">${esc(b.title)}</div>`;
  if (!b.cover) return label;
  // Open Library returns 404 (default=false) when it has no image: swap in the text cover.
  return `<img class="cover ${cls||''}" loading="lazy" src="${PREFIX}${esc(b.cover)}" alt="${esc(b.title)}"
           onerror="this.outerHTML=${esc(JSON.stringify(label))}">`;
}
function stars(n) {
  if (!n) return '';
  return '<span class="stars">' + '★'.repeat(n) + '<span class="off">' + '★'.repeat(5 - n) + '</span></span>';
}
function ago(iso) {
  const d = new Date(iso + 'T12:00:00'), now = new Date();
  const days = Math.round((now - d) / 86400000);
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  if (days < 7) return days + 'd';
  if (days < 60) return Math.round(days / 7) + 'w';
  return d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', year: now.getFullYear() === d.getFullYear() ? undefined : 'numeric'});
}
function series(b) { return b.series ? ` <span class="muted">(${esc(b.series)}${b.series_number ? ', #' + esc(b.series_number) : ''})</span>` : ''; }

// Draft-in-web (2026-10-18): jot thoughts into the book's review file without
// opening a Claude tab. Saved as a dated blockquote the later /bookreview uses.
let draftId = null;
function openDraft(id, title) {
  draftId = id;
  document.getElementById('draftTitle').textContent = 'Draft — ' + title;
  document.getElementById('draftText').value = '';
  const btn = document.getElementById('draftSave');
  btn.disabled = false; btn.textContent = 'Save draft';
  document.getElementById('draftDlg').classList.add('show');
  setTimeout(() => document.getElementById('draftText').focus(), 60);
}
function closeDraft() { document.getElementById('draftDlg').classList.remove('show'); draftId = null; }
function saveDraft() {
  const text = document.getElementById('draftText').value.trim();
  if (!text) { closeDraft(); return; }
  const btn = document.getElementById('draftSave');
  btn.disabled = true; btn.textContent = 'Saving…';
  fetch(PREFIX + '/jmreads/draft/' + encodeURIComponent(draftId), {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})})
    .then(r => r.json()).then(j => {
      if (j.ok) { btn.textContent = 'Saved ✓'; setTimeout(closeDraft, 500); }
      else { btn.textContent = 'Failed: ' + (j.error || ''); btn.disabled = false; }
    }).catch(() => { btn.textContent = 'Failed — offline'; btn.disabled = false; });
}
document.getElementById('draftDlg').addEventListener('click', ev => { if (ev.target.id === 'draftDlg') closeDraft(); });

// View (2026-11-04): read a review in place. Paragraphs split on blank
// lines; `>` lines (web drafts, quotes) render as blockquotes.
function mdLite(text) {
  return String(text || '').split(/\\n\s*\\n/).map(par => {
    const lines = par.split('\\n');
    if (lines.every(l => l.trim().startsWith('>')))
      return '<blockquote>' + esc(lines.map(l => l.replace(/^\s*>\s?/, '')).join(' ')) + '</blockquote>';
    const h = par.match(/^#+\s+(.*)$/);
    if (h && lines.length === 1) return '<p><b>' + esc(h[1]) + '</b></p>';
    return '<p>' + esc(par.replace(/\\n/g, ' ')) + '</p>';
  }).join('');
}
function openView(id) {
  const dlg = document.getElementById('viewDlg');
  document.getElementById('viewTitle').textContent = 'Loading…';
  document.getElementById('viewMeta').innerHTML = '';
  document.getElementById('viewBody').innerHTML = '';
  dlg.classList.add('show');
  fetch(PREFIX + '/jmreads/view/' + encodeURIComponent(id)).then(r => r.json()).then(j => {
    if (!j.ok) { document.getElementById('viewTitle').textContent = 'Failed: ' + (j.error || ''); return; }
    document.getElementById('viewTitle').textContent = j.title;
    document.getElementById('viewMeta').innerHTML = [j.author ? 'by ' + esc(j.author) : '', stars(j.score),
      j.status ? esc(j.status) : ''].filter(Boolean).join(' · ');
    document.getElementById('viewBody').innerHTML = j.body ? mdLite(j.body)
      : '<div class="muted">No review written yet.</div>';
  }).catch(() => { document.getElementById('viewTitle').textContent = 'Failed — offline'; });
}
// Daily brief stories: everything is already in /api/reads, so this works
// offline. The lead section (The Economist) runs title into text, as the
// brief's bold lead-ins do; the other sections are linked headlines.
let STORIES = {};
// Thumbs (2026-12-07): same ledger + item keys as the phone app; tomorrow's
// Techmeme brief picks its stories from them. A repeat click clears the vote.
function thumbs(sid, it) {
  const b = (v, g) => `<button class="thumb${it.vote === v ? ' on' : ''}" data-v="${v}" title="${v > 0 ? 'More like this' : 'Less like this'}">${g}</button>`;
  return `<div class="thumbs" data-sid="${esc(sid)}" data-key="${esc(it.key)}">${b(1, '👍')}${b(-1, '👎')}<span class="thumb-msg"></span></div>` +
    `<div class="report-slot" data-rsid="${esc(sid)}" data-rkey="${esc(it.key)}">${reportHtml(it)}</div>`;
}
// AI report on a thumbs-upped item (2027-01-02, JM: "what should I know /
// learn based on this story?"). The server writes it in the background after
// the vote; it rides in /api/reads as it.report = {status, text} and sits
// under the thumbs, collapsed, wherever the item shows (card and Read dialog).
function reportHtml(it) {
  const r = it.report;
  if (!r) return '';
  if (r.status === 'done') return `<details class="report"><summary>What to know · AI report</summary><div class="report-body">${esc(r.text).replace(/\\n/g, '<br>')}</div></details>`;
  if (r.status === 'pending') return '<span class="report-wait">Writing report…</span>';
  return '';
}
function paintReport(sid, it) {
  document.querySelectorAll('.report-slot').forEach(sl => {
    if (sl.dataset.rsid !== sid || sl.dataset.rkey !== it.key) return;
    const open = !!sl.querySelector('details[open]');
    sl.innerHTML = reportHtml(it);
    if (open && sl.querySelector('details')) sl.querySelector('details').open = true;
  });
}
// One poll per item, every 4 s for up to 5 minutes (the writer takes about a
// minute; several thumbs-ups queue behind each other). The state is written
// to the item itself, so a Read dialog opened later renders it too.
const REPORT_POLLS = {};
function watchReport(sid, it, tries) {
  const id = sid + '|' + it.key;
  if (REPORT_POLLS[id]) return;
  let left = tries || 75;
  const stop = () => { clearInterval(REPORT_POLLS[id]); delete REPORT_POLLS[id]; };
  REPORT_POLLS[id] = setInterval(() => {
    if (--left < 0) { stop(); it.report = null; paintReport(sid, it); return; }
    fetch(PREFIX + '/jmreads/report?story=' + encodeURIComponent(sid) + '&key=' + encodeURIComponent(it.key))
      .then(r => r.ok ? r.json() : null).then(j => {
        if (!j || j.status === 'pending') return;
        stop();
        it.report = j.status === 'done' ? j : null;
        paintReport(sid, it);
      }).catch(() => {});
  }, REPORT_POLL_MS);
}
const REPORT_POLL_MS = 4000;
function vote(btn) {
  const box = btn.closest('.thumbs'), s = STORIES[box.dataset.sid];
  const it = s && s.sections.flatMap(x => x.items).find(x => x.key === box.dataset.key);
  if (!it) return;
  const prev = it.vote || 0, want = Number(btn.dataset.v), next = prev === want ? 0 : want;
  // The same item can show twice (feed card + Read dialog): paint every copy.
  const boxes = [...document.querySelectorAll('.thumbs')].filter(b => b.dataset.sid === box.dataset.sid && b.dataset.key === box.dataset.key);
  const paint = v => boxes.forEach(bx => bx.querySelectorAll('.thumb').forEach(t => t.classList.toggle('on', Number(t.dataset.v) === v)));
  // Visible confirmation (2026-12-07, JM: "clicking the buttons should show
  // feedback"): pop the button, "Saving…", then what the vote will do.
  const say = (txt, cls) => boxes.forEach(bx => {
    const m = bx.querySelector('.thumb-msg');
    m.textContent = txt; m.className = 'thumb-msg show ' + (cls || '');
    clearTimeout(m._t);
    if (cls !== 'err' && cls !== 'pending') m._t = setTimeout(() => m.classList.remove('show'), 3000);
  });
  btn.classList.remove('pop'); void btn.offsetWidth; btn.classList.add('pop');
  it.vote = next; paint(next); say('Saving…', 'pending');
  fetch(PREFIX + '/jmreads/vote', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({story: box.dataset.sid, key: box.dataset.key, vote: next})})
    // Only the Techmeme brief reads votes the next morning; every other
    // source's thumbs wait for the weekly /1hcmc review (2026-12-11).
    .then(r => { if (!r.ok) throw r; return r.json().catch(() => ({})); })
    .then(j => {
      // A thumbs-up starts the item's AI report; show it as soon as it lands.
      // ("done": written earlier, e.g. from the phone; the first poll fetches it.)
      if (next > 0 && j.report && !(it.report && it.report.status === 'done')) {
        it.report = {status: 'pending', text: ''}; paintReport(box.dataset.sid, it); watchReport(box.dataset.sid, it);
      }
      const what = !next ? 'Cleared' : s.source !== 'Techmeme' ? 'Saved · for the weekly review'
        : next > 0 ? 'Saved · more like this tomorrow' : 'Saved · less like this tomorrow';
      say(what + (next > 0 && j.report === 'pending' ? ' · report on the way' : ''), 'ok'); })
    .catch(() => { it.vote = prev; paint(prev); say('Not saved (offline?) · try again', 'err'); });
}
// A feed card is about 100 words; the rest is behind Read (2026-12-17, JM:
// "each card should be limited in length - i.e. 100 words or so, and I'd
// have to click in for more"). Same count as the phone's ReadsExcerpt: a CJK
// character is 0.6 of a word, and text within 20% of the limit is left whole.
const CARD_WORDS = 100;
const PEEK_WORDS = 40;   // an older story's one-item preview
function cutWords(text, limit) {
  const cjk = /([\\u3040-\\u30ff\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff])/;
  let n = 0, out = '';
  for (const tok of String(text || '').split(/(\\s+)/)) {
    if (!tok.trim()) { out += tok; continue; }
    let counted = false;
    for (const part of tok.split(cjk)) {
      if (!part) continue;
      const w = cjk.test(part) ? 0.6 : (!counted && /[\\p{L}\\p{N}]/u.test(part) ? 1 : 0);
      if (n + w > limit + 1e-9) return out.replace(/[\\s,;:，、；：—(（“"-]+$/, '') + '…';
      if (w === 1) counted = true;
      n += w; out += part;
    }
  }
  return out;
}
function capWords(text, limit) {
  text = String(text || '');
  return cutWords(text, limit * 1.2) === text ? text : cutWords(text, limit);
}
function storyHtml(s) {
  return s.sections.map(sec => `<div${sec.rtl ? ' dir="rtl"' : ''} class="story-sec">
    <h4>${esc(sec.name)} <span class="muted">${esc(sec.sub)}</span></h4>` +
    sec.items.map(i => sec.lead
      ? `<p><b>${esc(i.title)}</b>${esc(i.text)}</p>`
      : `<p>${i.url ? `<a href="${esc(i.url)}" target="_blank"><b>${esc(i.title)}</b></a>` : `<b>${esc(i.title)}</b>`}<br>${esc(i.text).replace(/\\n\\s*\\n/g, '<br><br>')}</p>`
    ).map((h, n) => sec.items[n].key ? h + thumbs(s.id, sec.items[n]) : h).join('') + '</div>').join('') +
    (s.links || []).map(l => `<p><a href="${esc(l.url)}" target="_blank">${esc(l.label)}</a></p>`).join('');
}
function openStory(id) {
  const s = STORIES[id];
  if (!s) return;
  document.getElementById('viewTitle').textContent = s.title;
  // A multi-outlet story (the x953 brief: 财新 + The Economist + الشرق الأوسط)
  // names its outlets, not just its file's source (2026-12-11, JM: "let's not
  // call 财新 the economist").
  const outlets = [...new Set(s.sections.map(x => x.name).filter(Boolean))];
  document.getElementById('viewMeta').innerHTML = (outlets.length > 1 ? [...outlets, s.date]
    : [s.source, s.kind, s.date]).map(esc).join(' · ');
  document.getElementById('viewBody').innerHTML = storyHtml(s);
  const dlg = document.getElementById('viewDlg');
  dlg.classList.add('show');
  dlg.querySelector('.box').scrollTop = 0;
}
function closeView() { document.getElementById('viewDlg').classList.remove('show'); }
document.getElementById('viewDlg').addEventListener('click', ev => { if (ev.target.id === 'viewDlg') closeView(); });
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeView(); });

// Anki (2026-12-17): ten due cards, graded through Anki's own scheduler on Ix
// and synced to AnkiWeb. The card renders in a script-less iframe under a
// click cover, so all input stays with this page.
const ANKI = {cards: [], i: 0, shown: false, busy: false, t0: 0, done: 0, active: false, note: '', keys: false};
const ANKI_GRADES = ['Again', 'Hard', 'Good', 'Easy'];
function ankiPost(path, body) {
  return fetch(PREFIX + '/jmreads/anki/' + path, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body || {})}).then(r => r.json());
}
function ankiIdle(msg) {
  ANKI.active = false;
  document.getElementById('anki').innerHTML =
    `<button class="review-btn" id="ankiStart">Review 10 cards</button><div class="muted" style="margin-top:8px">${esc(msg || '')}</div>`;
}
function ankiStart() {
  const box = document.getElementById('anki');
  box.innerHTML = '<div class="muted">syncing with AnkiWeb…</div>';
  ankiPost('session').then(j => {
    if (j.error) return ankiIdle(j.error);
    if (!(j.cards || []).length) return ankiIdle('Nothing due.');
    Object.assign(ANKI, {cards: j.cards, i: 0, shown: false, busy: false, done: 0, active: true, note: '', due: j.due});
    ankiRender();
  }).catch(() => ankiIdle('Could not reach the dashboard.'));
}
function ankiRender() {
  const c = ANKI.cards[ANKI.i];
  const controls = ANKI.shown
    ? '<div class="anki-grades">' + ANKI_GRADES.map((g, n) =>
        `<button data-g="${n + 1}">${g}<small>${esc(c.next[n] || '')}</small></button>`).join('') + '</div>'
    : '<button class="review-btn" id="ankiShow">Show answer</button>';
  document.getElementById('anki').innerHTML =
    `<div class="muted">${ANKI.i + 1} / ${ANKI.cards.length} · ${ANKI.due} due${ANKI.note ? ' · ' + esc(ANKI.note) : ''}</div>
     <div class="anki-frame"><iframe sandbox="allow-same-origin" id="ankiFrame" title="Anki card"></iframe><div class="anki-cover" id="ankiCover"></div></div>${controls}`;
  const f = document.getElementById('ankiFrame');
  f.onload = () => { try { f.style.height = Math.min(520, f.contentDocument.documentElement.scrollHeight + 2) + 'px'; } catch (e) {} };
  f.srcdoc = ANKI.shown ? c.back : c.front;
  if (!ANKI.shown) ANKI.t0 = Date.now();
}
function ankiShow() { if (ANKI.active && !ANKI.shown) { ANKI.shown = true; ankiRender(); } }
function ankiGrade(g) {
  if (!ANKI.active || !ANKI.shown || ANKI.busy) return;
  ANKI.busy = true;
  document.querySelectorAll('.anki-grades button').forEach(b => b.disabled = true);
  const c = ANKI.cards[ANKI.i];
  ankiPost('answer', {id: c.id, grade: g, ms: Date.now() - ANKI.t0}).then(j => {
    if (j.ok) { ANKI.done++; ANKI.note = ''; } else ANKI.note = 'last card skipped: ' + (j.why || j.error || 'not saved');
  }).catch(() => { ANKI.note = 'last card not saved'; }).then(() => {
    ANKI.busy = false; ANKI.i++; ANKI.shown = false;
    if (ANKI.i < ANKI.cards.length) return ankiRender();
    const n = ANKI.done, skipped = ANKI.note;
    ANKI.active = false;
    document.getElementById('anki').innerHTML = `<div class="muted">${n} reviewed · syncing…</div>`;
    ankiPost('finish').then(j => ankiIdle(`${n} reviewed · ` + (j.error ? 'sync failed; the grades go up with the next session' : 'synced to AnkiWeb')
      + (skipped ? ' · ' + skipped : ''))).catch(() => ankiIdle(`${n} reviewed · sync not confirmed`));
  });
}
document.getElementById('anki').addEventListener('click', ev => {
  ANKI.keys = true;   // a click on the card is what arms space / 1-4
  if (ev.target.closest('#ankiStart')) return ankiStart();
  if (ev.target.closest('#ankiShow, #ankiCover')) return ankiShow();
  const g = ev.target.closest('.anki-grades button');
  if (g) ankiGrade(Number(g.dataset.g));
});
document.addEventListener('keydown', ev => {
  if (!ANKI.active || !ANKI.keys || ev.repeat || ev.metaKey || ev.ctrlKey || ev.altKey) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName) || document.querySelector('.show#draftDlg, .show#viewDlg')) return;
  if (ev.key === ' ' || ev.key === 'Enter') {
    ev.preventDefault();
    return ANKI.shown ? ankiGrade(3) : ankiShow();   // Anki's own default: space = Good
  }
  if (ANKI.shown && '1234'.includes(ev.key)) { ev.preventDefault(); ankiGrade(Number(ev.key)); }
});
// The first due card shows on load (2026-12-18, JM: "I didn't see it on web
// either": a row with a button did not read as a card). Keys stay unarmed
// until a click on it, so space still scrolls the page and grades nothing.
ankiStart();

cachedJSON('/api/reads').then(d => {   // offline-capable, mount-prefix aware (dashboard.py shared head, 2026-11-12)
  // Currently reading
  document.getElementById('reading').innerHTML = d.reading.length ? d.reading.map(b => `
    <div class="book-row">${cover(b)}
      <div><div class="t">${esc(b.title)}</div><div class="a">by ${esc(b.author)}</div>
      <div class="a">since ${esc(ago(b.date))}${b.pages ? ' · ' + b.pages + ' pages' : ''}</div>
      <div style="margin-top:6px"><button class="draft-btn" data-id="${esc(b.id)}" data-title="${esc(b.title)}">Draft</button></div></div>
    </div>`).join('') : '<div class="muted">Nothing in progress. /book started &lt;title&gt;</div>';

  // Want to read
  document.getElementById('toread').innerHTML = (d.to_read || []).length ? d.to_read.map(b => `
    <div class="book-row">${cover(b, 'sm')}
      <div><div class="t">${b.link ? `<a href="${esc(b.link)}" target="_blank">${esc(b.title)}</a>` : esc(b.title)}</div><div class="a">by ${esc(b.author)}</div>
      ${b.note ? `<div class="a">${esc(b.note)}</div>` : ''}</div>
    </div>`).join('') : '<div class="muted">Empty. Add `Title — Author` rows to hcmc/to-read.md</div>';

  // Challenge
  const c = d.challenge;
  document.getElementById('chTitle').textContent = d.year + ' Reading Challenge';
  const pace = c.ahead === 0 ? 'right on schedule' : (c.ahead > 0 ? `${c.ahead} book${c.ahead === 1 ? '' : 's'} ahead of schedule` : `${-c.ahead} book${c.ahead === -1 ? '' : 's'} behind schedule`);
  document.getElementById('challenge').innerHTML = `
    <div class="big">You've read <b>${c.read}</b> of ${c.goal} books</div>
    <div class="bar"><div style="width:${Math.min(100, c.pct)}%"></div></div>
    <div class="stat-line">${c.read}/${c.goal} (${c.pct}%) · ${esc(pace)}</div>
    <div class="stat-line">${c.pages.toLocaleString()} pages logged · ${c.reviews} reviews written${c.avg_rating ? ' · avg ' + c.avg_rating + '★' : ''}</div>`;

  // Feed
  const verb = {started: 'started reading', finished: 'finished', reviewed: 'reviewed'};
  STORIES = {};
  let storyShown = false;
  document.getElementById('feed').innerHTML = d.feed.map(e => {
    if (e.type === 'story') {
      // The newest day's stories get full cards; older ones collapse to a
      // title plus a short preview of the first item, so a week of
      // newsletters doesn't bury the book updates (2026-12-17, JM: "should
      // have a preview of the content in cards on www, right now it's just
      // titles": only the single newest story used to show any text).
      const s = e.story; STORIES[s.id] = s;
      if (!storyShown) storyShown = e.date;
      const full = e.date === storyShown;
      const leadSec = s.sections.find(x => x.lead) || s.sections[0], lead = leadSec.items;
      const read = `<button class="view-btn story-btn" data-story="${esc(s.id)}">Read</button>`;
      if (!full) return `<div class="ev story-row">
        <div class="avatar story-av${s.source === 'The Economist' ? '' : ' story-av-alt'}">${esc((s.source || 'E')[0])}</div>
        <div style="flex:1; min-width:0"><div class="head"><div class="who"><span class="muted">${esc(s.kind)}</span>
          <b class="serif story-link" data-story="${esc(s.id)}">${esc(s.title)}</b></div>
          <div class="when">${esc(ago(e.date))}</div></div>
          ${lead[0] ? `<div class="story-peek"><b>${esc(lead[0].title)}</b>${lead[0].text ? (leadSec.lead ? '' : ' — ') + esc(capWords(lead[0].text.split(/\\n\\s*\\n/)[0], PEEK_WORDS)) : ''}</div>` : ''}</div>
      </div>`;
      const others = s.sections.filter(x => !x.lead).map(x => esc(x.name)).join(' · ');
      return `<div class="ev">
        <div class="avatar story-av${s.source === 'The Economist' ? '' : ' story-av-alt'}">${esc((s.source || 'E')[0])}</div>
        <div style="flex:1; min-width:0">
          <div class="head"><div class="who"><b>${esc(s.source)}</b> · ${esc(s.kind)}</div>
            <div class="when">${esc(ago(e.date))}</div></div>
          <div class="hl">${esc(s.title)}</div>
          <ul class="story-bullets">${lead.slice(0, 3).map(x => `<li><b>${esc(x.title)}</b>${leadSec.lead ? '' : ' — '}${esc(capWords(x.text.split(/\\n\\s*\\n/)[0], Math.floor(CARD_WORDS / Math.min(3, lead.length))))}${x.key ? thumbs(s.id, x) : ''}</li>`).join('')}</ul>
          <div class="links">${read}<span class="muted">${lead.length > 3 ? `+${lead.length - 3} more` : ''}${others ? ' · ' + others : ''}</span></div>
        </div>
      </div>`;
    }
    const b = e.book;
    const rating = e.type === 'reviewed' && b.score ? `<div>Rating ${stars(b.score)}</div>` : '';
    const hl = e.type === 'reviewed' && b.headline ? `<div class="hl">${esc(b.headline)}</div>` : '';
    const ex = e.type === 'reviewed' && b.excerpt ? `<div class="excerpt">${esc(b.excerpt)}</div>` : '';
    const writeBtn = (b.status !== 'reading' && !b.reviewed)
      ? `<button class="review-btn" data-id="${esc(b.id)}">Write review</button>` : '';
    const viewBtn = b.id ? `<button class="view-btn" data-id="${esc(b.id)}">View</button>` : '';
    const draftBtn = b.id ? `<button class="draft-btn" data-id="${esc(b.id)}" data-title="${esc(b.title)}">Draft</button>` : '';
    const delLink = b.id ? `<a class="del-link" data-id="${esc(b.id)}" data-title="${esc(b.title)}">Delete</a>` : '';
    const links = [viewBtn, writeBtn, draftBtn, b.url ? `<a href="${esc(b.url)}" target="_blank">Read review</a>` : '',
                   b.goodreads ? `<a href="${esc(b.goodreads)}" target="_blank">Goodreads</a>` : '', delLink].join('');
    return `<div class="ev">
      <div class="avatar">JM</div>
      <div style="flex:1; min-width:0">
        <div class="head"><div class="who"><b>Jonathan</b> ${verb[e.type]} <b class="serif">${esc(b.title)}</b></div>
          <div class="when">${esc(ago(e.date))}</div></div>
        ${rating}${hl}${ex}
        <div class="bookbox">${cover(b, 'lg')}
          <div><div class="t">${esc(b.title)}${series(b)}</div><div class="a">by ${esc(b.author)}</div>
          ${b.pages ? `<div class="a">${b.pages} pages</div>` : ''}
          ${b.score ? `<div class="a">${stars(b.score)}</div>` : ''}
          <div class="links" style="margin-top:10px">${links}</div></div>
        </div>
      </div>
    </div>`;
  }).join('') || '<div class="muted">No updates yet.</div>';
  // Reports still being written when the page loaded: keep watching them.
  Object.values(STORIES).forEach(s => s.sections.forEach(sec => sec.items.forEach(it => {
    if (it.key && it.report && it.report.status === 'pending') watchReport(s.id, it);
  })));

  // One delegated handler for all book actions — the buttons appear in the
  // feed AND the Currently Reading column.
  document.addEventListener('click', ev => {
    const rv = ev.target.closest('.review-btn');
    if (rv && !rv.disabled) {
      rv.disabled = true; rv.textContent = 'Seeding new-notes…';
      fetch(PREFIX + '/jmreads/review/' + encodeURIComponent(rv.dataset.id), {method: 'POST'})
        .then(r => r.json()).then(j => {
          if (j.ok) { rv.textContent = 'Opened new-notes'; window.location.href = j.where; }
          else { rv.textContent = 'Failed'; rv.title = j.error || ''; rv.disabled = false; }
        }).catch(() => { rv.textContent = 'Failed'; rv.disabled = false; });
      return;
    }
    const th = ev.target.closest('.thumb');
    if (th) { vote(th); return; }
    const st = ev.target.closest('[data-story]');
    if (st) { openStory(st.dataset.story); return; }
    const vw = ev.target.closest('.view-btn');
    if (vw) { openView(vw.dataset.id); return; }
    const sv = ev.target.closest('.shelf-item');
    if (sv && sv.dataset.id) { openView(sv.dataset.id); return; }
    const dr = ev.target.closest('.draft-btn');
    if (dr) { openDraft(dr.dataset.id, dr.dataset.title); return; }
    const del = ev.target.closest('.del-link');
    if (del) {
      if (!confirm('Delete "' + del.dataset.title + '" from the library? The review file is removed from the vault.')) return;
      fetch(PREFIX + '/jmreads/delete/' + encodeURIComponent(del.dataset.id), {method: 'POST'})
        .then(r => r.json()).then(j => {
          if (j.ok) location.reload();   // delete invalidated the cache server-side
          else alert('Delete failed: ' + (j.error || ''));
        }).catch(() => alert('Delete failed: offline'));
    }
  });

  // Shelf
  document.getElementById('shelfTitle').textContent = 'Read in ' + d.year + ' (' + d.read.length + ')';
  document.getElementById('shelf').innerHTML = d.read.map(b =>
    `<div class="shelf-item" data-id="${esc(b.id)}" title="${esc(b.title)}" style="cursor:pointer">${cover(b, 'sm')}${stars(b.score)}</div>`).join('');
}).catch(err => {
  document.getElementById('feed').innerHTML = '<div class="muted">Failed to load /api/reads: ' + esc(err) + '</div>';
});
</script>
</body>
</html>
"""


def page(shared_style: str) -> str:
    return PAGE.replace("__SHARED_STYLE__", shared_style)


def _cli_fill_covers() -> None:
    """`python3 jmreads.py --fill-covers`: fetch every missing cover into the
    on-disk cache (the same one the dashboard serves from), then poke the
    running dashboard so its cached /api/reads payload picks the covers up.
    book-add.py spawns this detached right after creating a stub, so a new
    book's cover is ready by the next page load even if the dashboard is
    down at add time."""
    import sys
    books = load_books() + load_to_read()
    missing = attach_covers(books)
    if not missing:
        print("covers: none missing")
        return
    # --retry: look again at rows recorded as misses (after a new source lands).
    print("covers:", fill_covers(missing, retry="--retry" in sys.argv))
    try:
        urllib.request.urlopen("http://localhost:5558/api/reads?fresh=1", timeout=60)
    except Exception:
        pass   # dashboard not running — it rebuilds from the cache on start


if __name__ == "__main__":
    import sys
    if "--fill-covers" in sys.argv:
        _cli_fill_covers()
    else:
        sys.exit("usage: jmreads.py --fill-covers [--retry]")
