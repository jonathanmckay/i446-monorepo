"""jmreads stories: the daily news brief shown as a feed story on /jmreads.

Source (2026-11-21): ~/code/x953-hcmc0, the 05:25 job that takes The
Economist's "World in Brief" email, translates it to Chinese and adds 财新 and
الشرق الأوسط headlines. It used to email the result to JM; with --to-feed it
writes one JSON file a day to STORIES_DIR instead (x953's feed_writer.py owns
the schema) and this module reads them for jmreads.build().

Kept outside the vault on purpose: a daily brief should not pile up in a
git-pushed tree. Stdlib only; files older than KEEP_DAYS are pruned on load.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jmreads-brief"))
import votes as jm_votes  # noqa: E402  (thumbs ledger shared with vault-mobile, 2026-12-07)
import feed_policy  # noqa: E402  (hidden sources + per-source daily cap, same rules as the phone, 2026-12-17)
import story_report  # noqa: E402  (AI report on a thumbs-upped item, 2027-01-02)

STORIES_DIR = Path.home() / ".local" / "state" / "jmreads" / "stories"
FEED_DAYS = 7
KEEP_DAYS = 30


def _url(u) -> str:
    """Only http(s) links reach the page's href attributes."""
    u = str(u or "").strip()
    return u if re.match(r"https?://", u, re.I) else ""


def _story(path: Path, rec: dict, votes: dict | None = None, reports: dict | None = None) -> dict | None:
    # Per-item key + current thumb (2026-12-07), keyed exactly as the phone's.
    keys = {}
    for si, _, it in jm_votes.brief_items(rec):
        keys.setdefault(si, []).append(it["key"])
    votes = votes or {}
    reports = reports or {}
    sections = []
    for si, sec in enumerate(rec.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        ks = keys.get(si, [])
        raw = [i for i in sec.get("items") or [] if isinstance(i, dict)]
        items = [{"title": str(i.get("title") or ""), "text": str(i.get("text") or ""), "url": _url(i.get("url")),
                  "key": ks[n] if n < len(ks) else "", "vote": votes.get((path.stem, ks[n]), {}).get("vote", 0) if n < len(ks) else 0,
                  # {status: pending|done|failed, text} once JM has thumbs-upped the item, else None
                  "report": reports.get((path.stem, ks[n])) if n < len(ks) else None}
                 for n, i in enumerate(raw) if i.get("title") or i.get("text")]
        if items:
            sections.append({"name": str(sec.get("name") or ""), "sub": str(sec.get("sub") or ""),
                             "lead": bool(sec.get("lead")), "rtl": bool(sec.get("rtl")), "items": items})
    if not sections:
        return None
    day = str(rec["date"])
    date.fromisoformat(day)
    return {"id": path.stem, "source": str(rec.get("source") or ""), "kind": str(rec.get("kind") or ""),
            "title": str(rec.get("title") or rec.get("title_en") or rec.get("kind") or ""),
            "date": day, "sections": sections,
            "links": [{"label": str(l.get("label") or ""), "url": _url(l.get("url"))}
                      for l in rec.get("links") or [] if _url(l.get("url"))]}


def load_stories(days: int = FEED_DAYS, today: date | None = None,
                 stories_dir: Path | None = None) -> list[dict]:
    """Stories of the last `days` days, newest first. A malformed file is
    skipped, never fatal to the page."""
    stories_dir = stories_dir or STORIES_DIR
    floor = ((today or date.today()) - timedelta(days=days)).isoformat()
    cutoff = time.time() - KEEP_DAYS * 86400
    out = []
    try:
        votes = jm_votes.latest()
    except Exception:
        votes = {}
    try:
        reports = story_report.load(stories_dir)
    except Exception:
        reports = {}
    for path in stories_dir.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                continue
            story = _story(path, json.loads(path.read_text(encoding="utf-8")), votes, reports)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if story and story["date"] >= floor:
            out.append(story)
    # Newest day first; within a day the Techmeme brief leads, as on the
    # phone (vault-mobile /brief), then the rest by file name. Before
    # 2027-01-02 this was by file name alone, which would have put the new
    # verge-*.json above the morning brief.
    out.sort(key=lambda s: (s["date"], s["source"] == "Techmeme", s["id"]), reverse=True)
    return [s for s in feed_policy.apply(out) if s["sections"]]
