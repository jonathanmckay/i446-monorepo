#!/usr/bin/env python3
"""中文词汇 card for jm reads: ~8 words JM likely doesn't know, from the news he read.

2026-12-10, JM: jm reads should be the one app he opens morning and evening.
The x953 daily brief (brief-YYYY-MM-DD.json, ~/code/x953-hcmc0, 05:25) carries
Chinese text in its 财新 and The Economist sections; this card mines the last
LOOKBACK_DAYS of it for HSK5+ / news-register words and chengyu, one item per
word: title "词", text = "pinyin · English gloss", a blank line, then the
sentence it came from (vocab_item).

One `claude -p` call (Sonnet, Max subscription; same invocation as
techmeme_brief.py) picks the words and writes the glosses. Words used in the
last AVOID_DAYS of vocab files are excluded, and every pick must occur in the
source text; the example sentence is always the source's own, never the
model's. If Claude fails, no file is written (a vocab card of nothing is
worse than none).

RETIRED 2026-12-17 (JM: "remove cal goals and vocab"; the words are headed
for Anki instead). ENABLED is False, so the 05:40 launchd run exits 0 without
reading anything or calling Claude; --force runs it as before (e.g. with
--dry-run, to feed an Anki export). vault-mobile GET /brief also stops
serving source "中文词汇", which hides the vocab-*.json files already written.

Output: ~/.local/state/jmreads/stories/vocab-YYYY-MM-DD.json.
Usage: vocab_card.py --force [--dry-run] [--out DIR] [--n N]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

STORIES_DIR = Path.home() / ".local" / "state" / "jmreads" / "stories"
ENABLED = False               # retired 2026-12-17; main() is a no-op without --force
LOOKBACK_DAYS = 3
AVOID_DAYS = 14
N_WORDS = 8
CORPUS_CHARS = 24000          # cap on Chinese text handed to Claude
CLAUDE = "/opt/homebrew/bin/claude"
MODEL = "sonnet"
CLAUDE_ENV = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
CJK = re.compile(r"[一-鿿]")
MAX_SENT = 90                 # chars; longer source sentences are cut around the word
SENT_END = re.compile(r"(?<=[。！？；])")


def chinese_sentences(stories_dir: Path, today: date) -> list[str]:
    """Sentences from the Chinese sections (any section with mostly-CJK text)
    of the last LOOKBACK_DAYS brief files, newest first, deduplicated."""
    out, seen = [], set()
    for k in range(LOOKBACK_DAYS):
        p = stories_dir / f"brief-{today - timedelta(days=k)}.json"
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for sec in rec.get("sections") or []:
            for it in sec.get("items") or []:
                text, title = str(it.get("text") or ""), str(it.get("title") or "")
                if len(CJK.findall(text)) < len(text) * 0.4:      # Arabic / English sections
                    continue
                if len(title) <= 12 and CJK.search(title):        # Economist: the title is the subject
                    text = title + text
                for s in SENT_END.split(re.sub(r"\s+", " ", text)):
                    s = s.strip().removeprefix("【财新网】").strip()
                    if len(CJK.findall(s)) >= 8 and s not in seen:
                        seen.add(s)
                        out.append(s)
    return out


def recent_words(stories_dir: Path, today: date) -> set[str]:
    words = set()
    for k in range(1, AVOID_DAYS + 1):
        p = stories_dir / f"vocab-{today - timedelta(days=k)}.json"
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for sec in rec.get("sections") or []:
            for it in sec.get("items") or []:
                w = str(it.get("title") or "").split(" (")[0].strip()
                if w:
                    words.add(w)
    return words


PROMPT = """You pick Chinese vocabulary for JM, an American executive whose spoken \
Mandarin is fluent (his home is mostly Chinese-speaking) but whose reading of formal \
news register is weaker. He reads 财新 and The Economist's 世界简讯 daily.

From the Chinese news text below, choose the {n} words or phrases he is LEAST likely \
to know and MOST likely to meet again: HSK 5-6 and beyond, formal news / financial / \
legal / policy register, and 成语 or four-character set phrases. Skip proper nouns \
(people, companies, places), plain numbers, everyday words, and transparent compounds \
any fluent speaker can parse. Prefer a mix: a couple of 成语, the rest register words. \
Each must appear verbatim in the text. Do not pick any of these recently used words: \
{avoid}

For each, output: "word" (exactly as in the text), "pinyin" (tone marks, syllables \
space-separated), "meaning" (a concise English gloss, at most 12 words, as used here), \
"sentence" (the full sentence from the text where it appears, copied verbatim).

Output ONLY a JSON array of {n} objects with keys "word", "pinyin", "meaning", "sentence".

Text:
{text}"""


def _claude(prompt: str, timeout: int = 600) -> str:
    try:
        r = subprocess.run([CLAUDE, "-p", "--model", MODEL, "--output-format", "json",
                            "--tools", "", "--strict-mcp-config"],   # third-party text in: no tools, no MCP (2026-12-17)
                           input=prompt, capture_output=True, text=True, timeout=timeout,
                           cwd="/tmp", env=CLAUDE_ENV)
        return str(json.loads(r.stdout).get("result", ""))
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as e:
        print(f"claude {MODEL} failed: {e}", file=sys.stderr)
        return ""


def trim(sent: str, word: str, cap: int = MAX_SENT) -> str:
    """A long sentence cut to the clauses around `word`, marked with …."""
    if len(sent) <= cap:
        return sent
    parts = re.split(r"(?<=[，；：])", sent)
    i = next((k for k, c in enumerate(parts) if word in c), None)
    if i is None:                                    # word spans a clause break
        j = sent.index(word)
        return ("…" if j > 20 else "") + sent[max(0, j - 20): j + len(word) + 40] + "…"
    lo, hi = i, i + 1
    while True:                                      # grow outward while it fits
        grew = False
        if lo > 0 and len("".join(parts[lo - 1:hi])) <= cap:
            lo, grew = lo - 1, True
        if hi < len(parts) and len("".join(parts[lo:hi + 1])) <= cap:
            hi, grew = hi + 1, True
        if not grew:
            break
    while hi - lo > 1 and hi - 1 != i and parts[hi - 1].endswith("："):   # a dangling "此前57人为："
        hi -= 1
    out = "".join(parts[lo:hi])
    return ("…" if lo > 0 else "") + out.rstrip("，；：") + ("…" if hi < len(parts) else "")


def vocab_item(word: str, pinyin: str, gloss: str, sentence: str) -> dict:
    """One card, three scannable lines (2026-12-11, JM: "vocab needs better
    format"): the word alone as the title, then "pinyin · meaning", then the
    source sentence as its own paragraph. Was "词 (pinyin)" over
    "meaning\\nsentence", which the desktop page ran together on one line.
    The blank line matters: the desktop renders only "\\n\\n" as a break and
    its feed card shows the first paragraph; the phone splits on any "\\n"."""
    return {"title": word, "text": f"{pinyin} · {gloss}\n\n{sentence}"}


def pick(sentences: list[str], avoid: set[str], n: int) -> list[dict]:
    corpus, used = [], 0
    for s in sentences:
        if used + len(s) > CORPUS_CHARS:
            break
        corpus.append(s)
        used += len(s)
    raw = _claude(PROMPT.format(n=n + 2, avoid="、".join(sorted(avoid)) or "(none)", text="\n".join(corpus)))
    try:
        cands = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
    except ValueError:
        print("claude returned no JSON array", file=sys.stderr)
        return []
    items, seen = [], set(avoid)
    for c in cands:
        if not isinstance(c, dict):
            continue
        w, py, gloss = (str(c.get(k) or "").strip() for k in ("word", "pinyin", "meaning"))
        if not (w and py and gloss) or w in seen:
            continue
        model_sent = str(c.get("sentence") or "").strip()
        sent = model_sent if model_sent in corpus and w in model_sent else \
            next((s for s in corpus if w in s), None)
        if not sent:                              # not in the source: a hallucination
            continue
        seen.add(w)
        items.append(vocab_item(w, py, gloss, trim(sent, w)))
        if len(items) >= n:
            break
    return items


def build_story(items: list[dict], day: date) -> dict:
    chars = sum(len(i["title"]) + len(i["text"]) for i in items)
    return {"source": "中文词汇", "kind": "Vocab", "title": f"中文词汇 · {day:%b} {day.day}",
            "date": day.isoformat(), "words": chars, "minutes": max(1, round(chars / 300)),
            "sections": [{"name": "中文词汇", "sub": f"{len(items)} words · 财新 + 经济学人, last {LOOKBACK_DAYS} days",
                          "items": items}], "links": []}


def write_story(story: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"vocab-{story['date']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    ap.add_argument("--out", type=Path, default=STORIES_DIR)
    ap.add_argument("--n", type=int, default=N_WORDS)
    ap.add_argument("--force", action="store_true", help="run although the card is retired (ENABLED = False)")
    a = ap.parse_args(argv)
    if not (ENABLED or a.force):
        print("vocab card retired 2026-12-17: nothing written (--force to run)", file=sys.stderr)
        return 0
    today = date.today()
    sentences = chinese_sentences(STORIES_DIR, today)
    if not sentences:
        print("no Chinese brief text in the last days", file=sys.stderr)
        return 1
    avoid = recent_words(a.out, today)
    items = pick(sentences, avoid, a.n)
    print(f"{len(sentences)} sentences, {len(avoid)} avoided, {len(items)} words", file=sys.stderr)
    if not items:
        return 2
    story = build_story(items, today)
    if a.dry_run:
        print(json.dumps(story, ensure_ascii=False, indent=1))
    else:
        print(write_story(story, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
