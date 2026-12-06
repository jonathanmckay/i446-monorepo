"""answers — review survey answers off Excel (JM 2026-12-06, first tenant /2s).

Same shape as the neon ledger (lib/neon/ledger.py): an append-only JSONL
journal in the vault is the source of truth (Syncthing + git history, grep
works), and a SQLite table on Ix is a rebuildable index for machines.

  journal   ~/vault/g245/answers/<host>-<YYYY>.jsonl   one writer per file, so
            Syncthing never has two hosts editing the same file
  entry     {"ts", "kind": "2s", "period": "2026-11", "q": "highlight",
             "text", "host", "src", "seq"}
  index     table `answers` in its own DB (~/.local/share/neon/answers.db,
            override $ANSWERS_DB), never in the vault. Built on Ix by the
            dashboard (catch_up); writers never touch it, so no other host
            grows a stray DB. Nothing reads it yet that the journal can't serve.

Never write another host's journal file: the vault's .stignore drops
`*.sync-conflict-*`, so two writers on one file lose data silently.
Python 3.9-clean (the dashboard runs /usr/bin/python3).

Rows are long (one answer per line, keyed by kind/period/question), so a new
or retired question is a new key, never a migration. Edits are new lines; the
newest wins and the history stays.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import socket
import sqlite3
from pathlib import Path
from typing import Iterable, Iterator, Optional

JOURNAL_DIR = Path(os.environ.get("ANSWERS_DIR") or Path.home() / "vault/g245/answers")
DB_PATH = Path(os.environ.get("ANSWERS_DB") or Path.home() / ".local/share/neon/answers.db")

# (key, label, type, active). Retired questions stay listed so old answers
# keep a label; `active` decides what the survey asks and the page shows.
QUESTIONS = {
    "2s": [
        ("title", "What is the title of the month?", "text", True),
        ("f693_win", "What is the f693 win of the month?", "text", True),
        ("highlight", "Highlight of the month", "text", True),
        ("lowlight", "What was the lowlight?", "text", True),
        ("change", "1 thing to change?", "text", True),
        ("h335", "What h335 progress did I make?", "text", True),
        ("xk87", "What xk87 progress did we make?", "text", True),
        ("world_better", "How did I make the world better?", "text", True),
        ("world_worse", "How did I make the world worse?", "text", True),
        ("helped", "How did I help somebody?", "text", True),
        ("culture", "How did I affect culture?", "text", True),
        ("high", "High", "num", True),
        ("low", "Low", "num", True),
        ("avg", "Avg", "num", True),
        ("narrative", "Narrative (title of the month's essay)", "text", True),
        ("learnings", "Learnings", "textml", True),
        ("notes", "Notes (unlabelled Excel column, early 2025)", "textml", False),
    ],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
  line_hash TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL,
  period TEXT NOT NULL,
  q TEXT NOT NULL,
  text TEXT NOT NULL,
  host TEXT,
  src TEXT
);
CREATE INDEX IF NOT EXISTS answers_kpq ON answers(kind, period, q);
"""


def host() -> str:
    return re.sub(r"[^a-z0-9]+", "-", socket.gethostname().lower().split(".")[0]).strip("-") or "host"


def questions(kind: str, active_only: bool = False) -> list:
    qs = QUESTIONS.get(kind)
    if qs is None:
        raise KeyError(f"unknown answers kind {kind!r}")
    return [q for q in qs if q[3] or not active_only]


def clean(text) -> str:
    """Excel's non-breaking spaces and stray whitespace out; newlines kept."""
    if text is None:
        return ""
    s = str(text).replace("\xa0", " ").replace("\r\n", "\n")
    return "\n".join(line.rstrip() for line in s.strip().split("\n"))


def line_hash(e: dict) -> str:
    key = json.dumps({k: e.get(k) for k in ("ts", "seq", "kind", "period", "q", "text", "host", "src")},
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _order(e: dict) -> tuple:
    return (e.get("ts") or "", e.get("seq") or 0, e.get("host") or "")


def journal_files(d: Optional[Path] = None) -> list:
    return sorted((d or JOURNAL_DIR).glob("*.jsonl"))


def iter_journal(paths: Optional[Iterable[Path]] = None) -> Iterator[dict]:
    for p in (journal_files() if paths is None else paths):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if all(k in e for k in ("ts", "kind", "period", "q", "text")):
                        yield e
        except FileNotFoundError:
            continue


def fold(entries: Iterable[dict], kind: Optional[str] = None) -> dict:
    """{kind: {period: {q: entry}}}, the newest entry per question winning.
    Order is (ts, seq, host), ts in UTC. Clock skew between the Macs is NTP
    level and doesn't matter; the real hazard is a stale prefill: editing on
    one Mac before Syncthing has delivered the other's edit, where the later
    save wins even though it never saw the earlier one."""
    out: dict = {}
    for e in entries:
        if kind and e["kind"] != kind:
            continue
        slot = out.setdefault(e["kind"], {}).setdefault(e["period"], {})
        cur = slot.get(e["q"])
        if cur is None or _order(e) >= _order(cur):
            slot[e["q"]] = e
    return out


def latest(kind: str, paths: Optional[Iterable[Path]] = None) -> dict:
    """{period: {q: text}} for one kind, read straight from the journal
    (small, and works on any host). Empty texts (clears) are dropped."""
    folded = fold(iter_journal(paths), kind).get(kind, {})
    return {p: {q: e["text"] for q, e in qs.items() if e["text"] != ""} for p, qs in folded.items()}


def append(kind: str, period: str, answers: dict, src: str, *, ts: Optional[str] = None,
           d: Optional[Path] = None, current: Optional[dict] = None) -> list:
    """Journal the answers that differ from the period's current ones; "" is
    an explicit clear of a question that had an answer. Returns the entries
    written. Unknown question keys raise, so a typo can't start a new column."""
    keys = {q[0] for q in questions(kind)}
    bad = sorted(set(answers) - keys)
    if bad:
        raise KeyError(f"unknown {kind} question(s): {', '.join(bad)}")
    if not re.fullmatch(r"\d{4}-\d{2}", period) and kind == "2s":
        raise ValueError(f"2s period must be YYYY-MM, got {period!r}")
    d = d or JOURNAL_DIR
    if current is None:
        current = latest(kind, journal_files(d)).get(period, {})
    now = ts or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    h = host()
    out = []
    for i, (q, text) in enumerate(answers.items()):
        text = clean(text)
        if text == current.get(q, ""):
            continue
        out.append({"ts": now, "seq": i, "kind": kind, "period": period, "q": q,
                    "text": text, "host": h, "src": src})
    if out:
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{h}-{now[:4]}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            for e in out:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    return out


# ── SQLite index (Ix) ────────────────────────────────────────────────────────

def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(path or DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=5)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c


def catch_up(conn: Optional[sqlite3.Connection] = None, d: Optional[Path] = None) -> dict:
    """Import every journal file; idempotent via the line hash."""
    own = conn is None
    c = conn or connect()
    stats = {"seen": 0, "inserted": 0}
    try:
        for e in iter_journal(journal_files(d)):
            stats["seen"] += 1
            cur = c.execute("INSERT OR IGNORE INTO answers VALUES (?,?,?,?,?,?,?,?,?)",
                            (line_hash(e), e["ts"], e.get("seq") or 0, e["kind"], e["period"], e["q"],
                             e["text"], e.get("host"), e.get("src")))
            stats["inserted"] += cur.rowcount or 0
        c.commit()
        return stats
    finally:
        if own:
            c.close()
