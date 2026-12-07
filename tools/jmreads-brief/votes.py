"""jm reads thumbs ledger: shared reader/writer (2026-12-07).

The phone already votes through vault-mobile POST /brief/feedback, which owns
the format: ~/.local/state/jmreads/feedback.jsonl, one JSON line per vote,
last vote per (story, key) wins, 0 clears. `key` is a 12-hex sha1 of the
item's title + "\n" + text, suffixed "-N" on an exact duplicate within a
story, so a vote survives a rewritten story file only if the item is unchanged.

This module is the same contract for the other two users:
  * dashboard.py POST /jmreads/vote (desktop thumbs) writes through record();
  * techmeme_brief.py reads recent() to pick the morning's stories.
brief_items() MUST stay byte-for-byte compatible with vault-mobile's
_brief_items (tools/vault-mobile/server.py); test_votes.py pins the hash.
Stdlib only.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

STATE = Path.home() / ".local" / "state" / "jmreads"
STORIES_DIR = STATE / "stories"
STORY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
KEY_RE = re.compile(r"^[0-9a-f]{12}(-\d+)?$")


def ledger() -> Path:
    env = os.environ.get("VAULT_MOBILE_FEEDBACK")       # same override as vault-mobile
    return Path(env) if env else STATE / "feedback.jsonl"


def brief_items(rec: dict):
    """(section index, section name, {title, text, key}) for every item of a story."""
    seen: dict[str, int] = {}
    for si, sec in enumerate(rec.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        for i in sec.get("items") or []:
            if not isinstance(i, dict):
                continue
            title, text = str(i.get("title") or ""), str(i.get("text") or "")
            key = hashlib.sha1(f"{title}\n{text}".encode()).hexdigest()[:12]
            n = seen.get(key, 0)
            seen[key] = n + 1
            yield si, str(sec.get("name") or ""), {"title": title, "text": text, "key": key if n == 0 else f"{key}-{n}"}


def record(story: str, key: str, vote, device: str, *, stories_dir: Path | None = None,
           path: Path | None = None) -> tuple[int, str]:
    """Append one vote in vault-mobile's entry format. Returns (http status, error)."""
    if not isinstance(story, str) or not STORY_RE.match(story) or not isinstance(key, str) \
            or not KEY_RE.match(key) or isinstance(vote, bool) or vote not in (1, -1, 0):
        return 400, "need story, key, vote in 1/-1/0"
    try:
        rec = json.loads(((stories_dir or STORIES_DIR) / f"{story}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 404, "no such story"
    hit = next(((name, it) for _, name, it in brief_items(rec) if it["key"] == key), None)
    if hit is None:
        return 404, "no such item"
    entry = {"ts": datetime.now().isoformat(timespec="seconds"), "device": str(device)[:40], "story": story,
             "key": key, "vote": vote, "date": str(rec.get("date") or ""), "source": str(rec.get("source") or ""),
             "section": hit[0], "title": hit[1]["title"] or hit[1]["text"][:100]}
    p = path or ledger()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:      # vault-mobile appends too: one locked write
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    return 200, ""


def latest(path: Path | None = None) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    try:
        lines = (path or ledger()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            e = json.loads(line)
            out[(str(e["story"]), str(e["key"]))] = e
        except (ValueError, KeyError, TypeError):
            continue
    return out


def current(story: str, *, path: Path | None = None) -> dict[str, int]:
    """{key: vote} for one story; cleared votes omitted."""
    return {k: int(e["vote"]) for (s, k), e in latest(path).items() if s == story and e.get("vote")}


def recent(days: int = 45, source: str | None = "Techmeme", *, path: Path | None = None,
           stories_dir: Path | None = None) -> list[dict]:
    """Non-zero votes of the last `days` days, newest first, as {title, gist,
    vote}. The gist (start of the item's text) comes from the story file while
    it still exists (stories are pruned after 30 days)."""
    floor = (date.today() - timedelta(days=days)).isoformat()
    rows = [e for e in latest(path).values()
            if e.get("vote") and str(e.get("date", "")) >= floor and (source is None or e.get("source") == source)]
    rows.sort(key=lambda e: str(e.get("ts", "")), reverse=True)
    texts: dict[str, dict[str, str]] = {}
    out = []
    for e in rows:
        sid = str(e["story"])
        if sid not in texts:
            try:
                rec = json.loads(((stories_dir or STORIES_DIR) / f"{sid}.json").read_text(encoding="utf-8"))
                texts[sid] = {it["key"]: it["text"] for _, _, it in brief_items(rec)}
            except (OSError, ValueError):
                texts[sid] = {}
        out.append({"title": str(e.get("title") or ""), "gist": texts[sid].get(str(e["key"]), "")[:300],
                    "vote": int(e["vote"])})
    return out
