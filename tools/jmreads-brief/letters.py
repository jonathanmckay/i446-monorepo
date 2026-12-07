#!/usr/bin/env python3
"""Newsletters + a daily Mary Oliver poem for jm reads (2026-12-07).

JM: "let's add all 6 in, and see how it goes tomorrow morning" (the
newsletters in vault hcmc/hcmc-strategy.md) and "also add 1 Mary Oliver poem a
day". Writes two jmreads story files per day into STORIES_DIR, served by
vault-mobile GET /brief and voted on like everything else:

  letters-YYYY-MM-DD.json  every issue new since the last run, full text, one
                           section per newsletter. Not summarised: these are
                           read for the argument, which a summary loses.
  poem-YYYY-MM-DD.json     today's Mary Oliver title, to read on paper in
                           *Devotions*. Her poems are in copyright, so the
                           feed carries the pointer, not the text.

Also Nintendo's investor Q&A (the briefing Q&A summary PDF, about four a
year): primary source for the industry, checked against the newsletters.
Sony's IR site refuses scripted fetches (403), so it is not here.

Sources: RSS where the feed has the full text; Gmail (IMAP, the x953 app
password) for the ones that only arrive by email (Money Stuff, Benedict
Evans's weekly, Stratechery once the subscription is renewed). Items under
MIN_WORDS are dropped: paywall teasers and slide-deck posts.

Usage: letters.py [--dry-run] [--hours N]
"""
from __future__ import annotations

import argparse
import email
import imaplib
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

STATE = Path.home() / ".local" / "state" / "jmreads"
STORIES_DIR = STATE / "stories"
SEEN_FILE = STATE / "letters-seen.json"
ENV_FILE = Path.home() / "code" / "x953-hcmc0" / ".env"   # GMAIL_USER / GMAIL_APP_PASSWORD
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
MIN_WORDS = 150
WPM = 230

RSS = [
    ("Stratechery", "https://stratechery.com/feed/"),
    ("Construction Physics", "https://www.construction-physics.com/feed"),
    ("Benedict Evans", "https://www.ben-evans.com/benedictevans?format=rss"),
    ("Matthew Ball", "https://www.matthewball.co/all?format=rss"),
    ("ChinaTalk", "https://www.chinatalk.media/feed"),
    ("Calculated Risk", "https://calculatedrisk.substack.com/feed"),
]
# (name, IMAP search). Matched in All Mail, newest first.
MAIL = [
    ("Money Stuff", '(SUBJECT "Money Stuff" FROM "bloomberg")'),
    ("Benedict Evans", '(FROM "Benedict Evans")'),
    ("Stratechery", '(FROM "stratechery.com")'),
]
SKIP_SUBJECT = re.compile(r"payment|subscription|access code|receipt|confirm|welcome|verify", re.I)

# Rotated by day; read in Devotions (index by title). Hand-picked, not checked
# against the Devotions table of contents: a title that isn't there gets 👎.
OLIVER = [
    "Wild Geese", "The Summer Day", "When Death Comes", "In Blackwater Woods", "The Journey",
    "Sleeping in the Forest", "Morning Poem", "The Kingfisher", "Five A.M. in the Pinewoods",
    "The Swan", "Mindful", "Messenger", "When I Am Among the Trees", "Thirst", "Lead",
    "Hummingbirds", "Wild, Wild", "Poppies", "Am I Not Among the Early Risers",
    "Morning at Great Pond", "Spring", "Peonies", "The Black Snake", "Singapore", "Logos",
    "Mysteries, Yes", "Don't Hesitate", "I Happened to Be Standing", "Starlings in Winter",
    "The Ponds", "Rice", "White Owl Flies Into and Out of the Field",
    "Some Questions You Might Ask", "The Sun", "Daisies", "The Moths", "Praying",
    "The Old Poets of China", "Of Power and Time", "Sometimes",
]


class _Text(HTMLParser):
    """HTML → paragraphs. Block tags break lines; script/style/figure dropped."""
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "blockquote", "tr", "section"}
    SKIP = {"script", "style", "figcaption", "button", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
        if tag == "li":
            self.out.append("• ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def to_text(html: str) -> str:
    p = _Text()
    p.feed(html or "")
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in "".join(p.out).split("\n")]
    text = "\n".join(ln for ln in lines if ln)
    return re.sub(r"(?:https?://|www\.)\S+", "", text)  # jm reads carries no links


def _child(el, name):
    return next((c for c in el if c.tag.split("}")[-1] == name), None)


def fetch_rss(name: str, url: str, since: datetime) -> list[dict]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        root = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
    except Exception as e:  # noqa: BLE001 - one dead feed must not sink the rest
        print(f"WARN {name}: {e}", file=sys.stderr)
        return []
    out = []
    for it in root.iter():
        if it.tag.split("}")[-1] not in ("item", "entry"):
            continue
        get = lambda n: (_child(it, n).text or "") if _child(it, n) is not None else ""  # noqa: E731
        stamp = get("pubDate") or get("published") or get("updated")
        try:
            when = parsedate_to_datetime(stamp) if "," in stamp else datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when < since:
            continue
        guid = get("guid") or get("id") or get("link") or get("title")
        out.append({"id": f"rss:{guid}", "source": name, "title": get("title").strip(),
                    "text": to_text(get("encoded") or get("content") or get("description")), "when": when})
    return out


NINTENDO_PDF = "https://www.nintendo.co.jp/ir/pdf/{y}/{d:%y%m%d}{v}e.pdf"


def _qa_text(raw: str) -> str:
    """Rejoin the PDF's wrapped lines into paragraphs, one per Q / A."""
    paras: list[str] = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln or re.fullmatch(r"\d+", ln):
            continue
        if re.match(r"^(Q|A)\d+\b", ln) or not paras:
            paras.append(ln)
        else:
            paras[-1] += " " + ln
    return "\n".join(paras)


def fetch_nintendo(days: int = 10) -> list[dict]:
    """Probe the last `days` days of Nintendo IR PDF names; keep Q&A summaries.
    The events page is built by script, so there is no list to read."""
    try:
        import io
        import pypdf
    except ImportError:
        print("WARN nintendo: pypdf missing (pip3 install --user pypdf)", file=sys.stderr)
        return []
    out = []
    today = date.today()
    for back in range(days):
        d = today - timedelta(days=back)
        for v in ("", "_2", "_3", "_4"):
            url = NINTENDO_PDF.format(y=d.year, d=d, v=v)
            try:
                raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20).read()
                reader = pypdf.PdfReader(io.BytesIO(raw))
                text = "\n".join(pg.extract_text() or "" for pg in reader.pages)
            except Exception:  # noqa: BLE001 - 404 is the normal case
                continue
            if "Q&A" not in text[:600]:
                continue
            title = text.strip().splitlines()[0].strip()
            out.append({"id": f"nintendo:{url}", "source": "Nintendo IR", "title": title + " · Q&A",
                        "text": _qa_text(text), "when": datetime.combine(d, datetime.min.time(), timezone.utc)})
    return out


def _env() -> dict:
    env = {}
    if ENV_FILE.exists():
        for ln in ENV_FILE.read_text().splitlines():
            k, _, v = ln.partition("=")
            env[k.strip()] = v.strip().strip("'\"")
    return env


def fetch_mail(since: datetime) -> list[dict]:
    env = _env()
    if not env.get("GMAIL_USER") or not env.get("GMAIL_APP_PASSWORD"):
        print("WARN mail: no Gmail credentials", file=sys.stderr)
        return []
    out = []
    try:
        m = imaplib.IMAP4_SSL("imap.gmail.com")
        m.login(env["GMAIL_USER"], env["GMAIL_APP_PASSWORD"])
        m.select('"[Gmail]/All Mail"', readonly=True)
        day = since.strftime("%d-%b-%Y")
        for name, q in MAIL:
            _, data = m.search(None, f"(SINCE {day}) {q}")
            for num in data[0].split()[-10:]:
                _, raw = m.fetch(num, "(BODY.PEEK[])")
                msg = email.message_from_bytes(raw[0][1])
                subj = str(make_header(decode_header(msg.get("Subject", ""))))
                if SKIP_SUBJECT.search(subj):
                    continue
                html = plain = ""
                for part in msg.walk():
                    ct = part.get_content_type()
                    if ct in ("text/html", "text/plain") and not part.get_filename():
                        body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                        if ct == "text/html":
                            html = html or body
                        else:
                            plain = plain or body
                out.append({"id": f"mail:{msg.get('Message-ID', subj)}", "source": name,
                            "title": re.sub(r"^Money Stuff:\s*", "", subj).strip(),
                            "text": to_text(html) if html else plain.strip(),
                            "when": parsedate_to_datetime(msg["Date"])})
        m.logout()
    except Exception as e:  # noqa: BLE001
        print(f"WARN mail: {e}", file=sys.stderr)
    return out


def letters_story(items: list[dict], day: date) -> dict | None:
    by_src: dict[str, list[dict]] = {}
    for it in sorted(items, key=lambda i: i["when"]):
        by_src.setdefault(it["source"], []).append({"title": it["title"], "text": it["text"]})
    if not by_src:
        return None
    words = sum(len(i["text"].split()) for v in by_src.values() for i in v)
    sections = [{"name": src, "sub": f"{len(v)} new", "items": v} for src, v in by_src.items()]
    return {"source": "Letters", "kind": "Newsletters", "title": f"Letters · {day:%b} {day.day}",
            "date": day.isoformat(), "words": words, "minutes": max(1, round(words / WPM)),
            "sections": sections, "links": []}


def poem_story(day: date) -> dict:
    title = OLIVER[day.toordinal() % len(OLIVER)]
    return {"source": "Mary Oliver", "kind": "Poem", "title": f"Poem · {day:%b} {day.day}",
            "date": day.isoformat(), "words": 0, "minutes": 2, "links": [],
            "sections": [{"name": "Mary Oliver", "sub": "", "items": [
                {"title": title, "text": "Read it in Devotions (index by title), on paper. Then read it once more, slower."}]}]}


def write_story(story: dict, stem: str) -> Path:
    STORIES_DIR.mkdir(parents=True, exist_ok=True)
    path = STORIES_DIR / f"{stem}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--hours", type=int, default=48, help="look-back window; seen ids stop repeats")
    a = ap.parse_args()
    day = date.today()
    since = datetime.now(timezone.utc) - timedelta(hours=a.hours)
    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    items = [i for name, url in RSS for i in fetch_rss(name, url, since)] + fetch_mail(since) + fetch_nintendo()
    fresh = [i for i in items if i["id"] not in seen and len(i["text"].split()) >= MIN_WORDS]
    letters = letters_story(fresh, day)
    poem = poem_story(day)
    if a.dry_run:
        for i in fresh:
            print(f"{i['source']:<22} {len(i['text'].split()):>5}w  {i['title'][:70]}")
        print(f"poem: {poem['sections'][0]['items'][0]['title']}")
        return
    if letters:
        print("wrote", write_story(letters, f"letters-{day}"), f"({letters['minutes']} min)")
        seen |= {i["id"] for i in fresh}
        SEEN_FILE.write_text(json.dumps(sorted(seen)[-2000:]))
    else:
        print("no new letters")
    print("wrote", write_story(poem, f"poem-{day}"))


if __name__ == "__main__":
    main()
