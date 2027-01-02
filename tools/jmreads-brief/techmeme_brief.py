#!/usr/bin/env python3
"""Techmeme morning brief: ~15 minutes of tech facts, in English, with no links.

2026-12-07, JM: "build a version, in English, without the links, that goes to
JM reads ... it takes me about 15 minutes to wake up and that's the amount of
content I want to read". It replaces opening techmeme.com in the morning: the
need (am I caught up?) is met by something finite, and with no links there is
nothing to click through to.

Pipeline (launchd com.jm.techmeme-brief, 05:00 daily on Ix):
  1. Techmeme's front page, top-news column, in its editorial ranking.
  2. For each of the top TOP_N clusters, the text of up to two readable
     articles (the headline's source, else the "More:" alternates; paywalled
     hosts are skipped).
  3. One `claude -p` call on the Max subscription writes 60-80 plain-English
     words per story in one paragraph, facts only: who, what, numbers, dates,
     what shipped. (100-140 words in 1-2 paragraphs, ~121 on average, from
     2026-12-10 until 2026-12-11, JM: "news needs to be shorter".)
     (Was 200-280 with context and "why it matters" for 14 stories until
     2026-12-10, when JM asked for half the length and concrete items; items
     averaged ~267 words. TOP_N went 14 -> 25 so the brief still fills the
     morning: "enough that I don't go scroll elsewhere".)
  4. One story JSON per day in the jmreads feed directory (the schema
     tools/personal-dashboard/jmreads_stories.py reads), shown on /jmreads and
     served to the jmreads iPhone app by tools/vault-mobile (GET /brief).

If Claude fails, the brief still lands with Techmeme's own headlines and
excerpts, so the morning never opens on nothing. Stdlib only.

Votes (2026-12-07): JM's thumbs up / down (votes.py) steer selection. One
Haiku call picks up to TOP_N of Techmeme's top POOL_N against what he liked
and skipped.

Filter (2026-12-10, JM approved from a week of votes): funding rounds and
valuation stories under $1B are dropped by regex before selection
(prefilter); the selector is also told to drop those and opinion/commentary
pieces unless they carry a product, an acquisition or a result. The brief
may run short of TOP_N rather than pad with them.

Usage: techmeme_brief.py [--dry-run] [--top N] [--out DIR]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

TECHMEME = "https://www.techmeme.com/"
STORIES_DIR = Path.home() / ".local" / "state" / "jmreads" / "stories"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import feed_policy  # noqa: E402

# Stories picked and written. Was 14 at 200-280 words; 25 from 2026-12-10
# (length halved, reading time kept). Since 2026-12-17 (JM: "limit all
# cards") it is also held to the feed's per-source daily cap, so the vote-led
# selection picks the stories that will be shown instead of the feed cutting
# the tail of 25.
TOP_N = min(25, feed_policy.cap_for("Techmeme"))
POOL_N = 40                   # candidates the votes choose from; the front page holds ~27
ARTICLE_CHARS = 4000          # per article handed to Claude
WORDS_TARGET = "60-80"     # 100-140 from 2026-12-10 (averaged ~121); 2026-12-11 JM: "news needs to be shorter"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
CLAUDE = "/opt/homebrew/bin/claude"
MODEL = "sonnet"
# Hosts whose article pages come back as a paywall or a bot wall: not worth a fetch.
PAYWALLED = ("bloomberg.com", "wsj.com", "ft.com", "nytimes.com", "theinformation.com",
             "economist.com", "barrons.com", "washingtonpost.com", "x.com", "twitter.com",
             "threads.com", "bsky.app", "linkedin.com", "youtube.com", "sec.gov")
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
# Subscription login, not the pay-per-token key: with ANTHROPIC_API_KEY set,
# `claude -p` bills the API account (same rule as tools/triage/classify.py).
CLAUDE_ENV = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}


# ── fetch + parse ───────────────────────────────────────────────────────────

def fetch(url: str, timeout: float = 12) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if "html" not in (r.headers.get("Content-Type") or "html"):
            return ""
        return r.read(3_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_front_page(page: str, top: int = TOP_N) -> list[dict]:
    """Techmeme's ranked top-news clusters: headline, source, excerpt, links."""
    i = page.find('ID="topcol1"')
    body = page[i:] if i >= 0 else page
    out = []
    for c in re.split(r'<DIV CLASS="clus">', body, flags=re.I)[1:]:
        m = re.search(r'<A CLASS="ourh" HREF="([^"]+)">(.*?)</A>\s*</STRONG>(.*?)</DIV>', c, re.S | re.I)
        if not m:
            continue
        cite = re.search(r"<CITE>(.*?)</CITE>", c, re.S | re.I)
        bls = re.search(r'class="bls">(.*?)</span>', c, re.S | re.I)
        more = re.findall(r'<A HREF="(https?://[^"]+)"', bls.group(1), re.I) if bls else []
        excerpt = _text(m.group(3)).lstrip("  —-").strip()
        out.append({"headline": _text(m.group(2)), "source": _text(cite.group(1)).rstrip(":") if cite else "",
                    "excerpt": excerpt, "url": m.group(1), "more": more})
        if len(out) >= top:
            break
    return out


def article_text(page: str) -> str:
    page = re.sub(r"<(script|style|noscript|svg|nav|footer|header|aside)\b.*?</\1>", " ", page, flags=re.S | re.I)
    paras = [_text(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", page, re.S | re.I)]
    paras = [p for p in paras if len(p) > 60 and not re.search(r"cookie|subscribe|sign up|newsletter|all rights reserved", p, re.I)]
    return "\n".join(paras)[:ARTICLE_CHARS]


def _readable(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and not any(host == h or host.endswith("." + h) for h in PAYWALLED)


def gather(cluster: dict, want: int = 2, tries: int = 5) -> str:
    texts = []
    for url in [u for u in [cluster["url"], *cluster["more"]] if _readable(u)][:tries]:
        try:
            t = article_text(fetch(url))
        except Exception:
            continue
        if len(t) >= 600:
            texts.append(t)
        if len(texts) >= want:
            break
    return "\n\n---\n\n".join(texts)


# ── write ───────────────────────────────────────────────────────────────────

PROMPT = """You write JM's morning tech brief: a fast, factual catch-up for an \
executive in gaming and AI (Microsoft/Xbox) who also invests in real estate. He reads \
it in bed instead of opening Techmeme.

Below are today's top {n} Techmeme stories, in Techmeme's ranking, each with the \
headline, Techmeme's excerpt and, where available, article text.

For EACH story, in the same order, write:
- "title": a plain headline of at most 12 words, no source names.
- "text": {words} words of plain English in one short paragraph. \
Facts only: who did what, and the concrete specifics: numbers, amounts, prices, \
names, dates, versions, what was announced, filed, shipped, raised, cut or ruled. Lead \
with the single most important fact. Add one line of background only if the story is \
unreadable without it. No "why it matters", no framing, no analysis, no speculation or \
predictions, no quotes that carry no fact, no hype, no "In a move...".

Rules: never include URLs, links, markdown, or "read more". Do not invent facts beyond \
the material; if the material is thin, write less rather than pad. Output ONLY a JSON \
array of {n} objects with keys "title" and "text".

{stories}"""


SELECT_PROMPT = """Pick the {n} stories JM will most want in his morning tech brief.

He is an executive in gaming and AI (Microsoft/Xbox) who also invests in real \
estate. Below are his recent votes on past briefs, then today's {pool} candidates \
in Techmeme's ranking (higher = more important to the industry).

Always leave out (his standing rule, 2026-12-10):
- funding rounds, valuations, "in talks to raise" and merger/deal TALKS, unless the \
amount is exceptional (about $1B or more);
- opinion, commentary, essays, op-eds, interviews and predictions (e.g. a CEO's \
argument for pausing AI), unless the piece announces a product, an acquisition or a \
concrete result.
He wants things that happened: products shipped, acquisitions closed or agreed, \
results achieved (e.g. AI solving open math problems), rulings, filings, numbers.

Use the votes to learn his taste: prefer candidates like his thumbs-up stories, \
avoid ones like his thumbs-down stories, and otherwise respect Techmeme's ranking. \
Do not pick two candidates about the same event.

Output ONLY a JSON array of up to {n} candidate numbers, e.g. [1, 3, 4, ...]. Return \
fewer than {n} rather than include stories the rule leaves out.

Thumbs up:
{up}

Thumbs down:
{down}

Candidates:
{cands}"""


def _claude(prompt: str, model: str, timeout: int) -> str:
    """The model's text reply, "" on any failure."""
    try:
        r = subprocess.run([CLAUDE, "-p", "--model", model, "--output-format", "json",
                            "--tools", "", "--strict-mcp-config"],   # third-party text in: no tools, no MCP (2026-12-17)
                           input=prompt, capture_output=True, text=True, timeout=timeout,
                           cwd="/tmp", env=CLAUDE_ENV)
        return str(json.loads(r.stdout).get("result", ""))
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as e:
        print(f"claude {model} failed: {e}", file=sys.stderr)
        return ""


# Funding-round / valuation stories JM skips (2026-12-10, from his 👎 week:
# Atom Computing's $355M raise, Tesla/SpaceX merger talk). Kept when the money
# is exceptional (>= FUNDING_FLOOR) or the story is really a product, a deal or
# a result. Opinion and commentary are left to the Haiku selector: a regex
# can't tell an essay from a news story.
FUNDING_FLOOR = 1e9
_FUNDING_STRONG = re.compile(r"\b(series [a-h]\b|seed round|funding round|raises? funding|valuation|valued at|"
                             r"pre-money|post-money|unicorn)", re.I)
_FUNDING_WEAK = re.compile(r"\b(raises?|raised|raising)\b", re.I)
_AMOUNT = re.compile(r"[$€£]\s?(\d+(?:\.\d+)?)\s*(trillion|billion|million|thousand|[TBMK])\b", re.I)
_SCALE = {"t": 1e12, "trillion": 1e12, "b": 1e9, "billion": 1e9, "m": 1e6, "million": 1e6,
          "k": 1e3, "thousand": 1e3}
_SUBSTANCE = re.compile(r"\b(acquir\w*|buys?|bought|to buy|merg\w*|launch\w*|releas\w*|ships?|shipped|"
                        r"unveil\w*|debut\w*|open-sourc\w*|solv\w*|results?|earnings|revenue)\b", re.I)


def _max_amount(text: str) -> float:
    return max((float(n) * _SCALE[u.lower()] for n, u in _AMOUNT.findall(text)), default=0.0)


def is_small_funding(c: dict) -> bool:
    """A funding/valuation story under FUNDING_FLOOR with no product, deal or
    result in its headline. Judged on the headline (Techmeme's excerpt quotes
    the article and mentions rounds in passing); the amount may come from
    either."""
    head = c["headline"]
    amount = _max_amount(head + " " + c.get("excerpt", ""))
    funding = _FUNDING_STRONG.search(head) or (_FUNDING_WEAK.search(head) and _AMOUNT.search(head))
    return bool(funding) and amount < FUNDING_FLOOR and not _SUBSTANCE.search(head)


# Outlets JM does not want in the brief (2026-12-17: "I don't think I need the
# verge, it's more whiny culture than I need"). Matched on the lead link's host.
SKIP_HOSTS = ("theverge.com",)


def is_skipped_outlet(c: dict) -> bool:
    host = (urlparse(c.get("url") or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in SKIP_HOSTS)


def prefilter(clusters: list[dict]) -> list[dict]:
    kept = [c for c in clusters if not is_small_funding(c) and not is_skipped_outlet(c)]
    for c in clusters:
        if c not in kept:
            print(f"skip ({'outlet' if is_skipped_outlet(c) else 'funding'}): {c['headline'][:90]}", file=sys.stderr)
    return kept


def select(clusters: list[dict], votes: list[dict], n: int = TOP_N) -> list[dict]:
    """Up to n clusters, in Techmeme order. Haiku drops opinion/commentary and
    small funding stories and weighs the votes; it may return fewer than n
    rather than pad with what JM skips. If it fails or answers thin, the top n."""
    if not clusters:
        return []
    def fmt(v): return f"- {v['title']}: {v['gist'][:160]}"
    up = "\n".join(fmt(v) for v in votes if v["vote"] > 0)[:6000] or "(none)"
    down = "\n".join(fmt(v) for v in votes if v["vote"] < 0)[:6000] or "(none)"
    cands = "\n".join(f"{i}. {c['headline']} ({c['source']}) {c['excerpt'][:200]}" for i, c in enumerate(clusters, 1))
    raw = _claude(SELECT_PROMPT.format(n=n, pool=len(clusters), up=up, down=down, cands=cands), "haiku", 300)
    try:
        picks = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
    except ValueError:
        return clusters[:n]
    chosen = sorted({int(i) for i in picks if isinstance(i, (int, float)) and 1 <= int(i) <= len(clusters)})
    if len(chosen) < min(n, len(clusters)) // 2:  # a garbled answer: don't ship a thin brief
        return clusters[:n]
    return [clusters[i - 1] for i in chosen[:n]]


def _strip_urls(s: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", URL_RE.sub("", s)).strip()


def sources(cluster: dict, n: int = 3) -> list[str]:
    """The cluster's readable article URLs, lead first. Stored on the item as
    `src` (2027-01-02) for story_report.py, which reads the article when JM
    thumbs-ups the card. Not `url`: the cards stay link-free, `src` is not in
    the vote key, and neither reader passes it on."""
    return [u for u in [cluster.get("url") or "", *(cluster.get("more") or [])] if _readable(u)][:n]


def write_with_claude(clusters: list[dict], bodies: list[str]) -> list[dict] | None:
    blocks = []
    for i, (c, b) in enumerate(zip(clusters, bodies), 1):
        blocks.append(f"### Story {i}\nHeadline: {c['headline']}\nSource: {c['source']}\n"
                      f"Excerpt: {c['excerpt']}\nArticle text:\n{b or '(none available)'}")
    prompt = PROMPT.format(n=len(clusters), words=WORDS_TARGET, stories="\n\n".join(blocks))
    raw = _claude(prompt, MODEL, 1200)
    if not raw:
        return None
    try:
        items = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
    except ValueError:
        print("claude returned no JSON array", file=sys.stderr)
        return None
    out = [{"title": _strip_urls(str(i.get("title") or "")), "text": _strip_urls(str(i.get("text") or "")), "url": ""}
           for i in items if isinstance(i, dict) and i.get("text")]
    if len(out) == len(items) == len(clusters):   # only when the reply lines up story for story
        for o, c in zip(out, clusters):
            o["src"] = sources(c)
    return out or None


def fallback_items(clusters: list[dict]) -> list[dict]:
    return [{"title": _strip_urls(c["headline"]), "text": _strip_urls(c["excerpt"]), "url": "", "src": sources(c)}
            for c in clusters]


def build_story(items: list[dict], day: date, written: bool) -> dict:
    words = sum(len((i["title"] + " " + i["text"]).split()) for i in items)
    mins = max(1, round(words / 230))
    sub = f"Top {len(items)} · ~{mins} min" + ("" if written else " · headlines only (writer failed)")
    return {"source": "Techmeme", "kind": "Tech brief", "title": f"Tech brief · {day:%b} {day.day}",
            "date": day.isoformat(), "words": words, "minutes": mins,
            "sections": [{"name": "Techmeme", "sub": sub, "lead": False, "items": items}], "links": []}


def write_story(story: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"techmeme-{story['date']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    ap.add_argument("--top", type=int, default=TOP_N)
    ap.add_argument("--out", type=Path, default=STORIES_DIR)
    a = ap.parse_args(argv)
    pool = parse_front_page(fetch(TECHMEME, timeout=30), max(POOL_N, a.top))
    if not pool:
        print("no clusters parsed from techmeme.com", file=sys.stderr)
        return 1
    try:
        from votes import recent
        votes = recent()
    except Exception as e:                       # votes are a nicety; never block the brief
        print(f"votes unreadable: {e}", file=sys.stderr)
        votes = []
    clusters = select(prefilter(pool), votes, a.top)
    print(f"{len(votes)} votes; picked {len(clusters)} of {len(pool)}", file=sys.stderr)
    with ThreadPoolExecutor(8) as ex:
        bodies = list(ex.map(gather, clusters))
    print(f"{len(clusters)} stories, {sum(1 for b in bodies if b)} with article text", file=sys.stderr)
    items = write_with_claude(clusters, bodies)
    story = build_story(items or fallback_items(clusters), date.today(), written=items is not None)
    if a.dry_run:
        print(json.dumps(story, ensure_ascii=False, indent=1))
    else:
        print(write_story(story, a.out))
    print(f"{story['words']} words, ~{story['minutes']} min", file=sys.stderr)
    return 0 if items is not None else 2


if __name__ == "__main__":
    sys.exit(main())
