#!/usr/bin/env python3
"""anki_link: a headless copy of JM's Anki collection on Ix, synced with AnkiWeb.

2026-12-17. jm reads is to serve Anki cards; this is the plumbing under that.
It uses Anki's own Python library (the `anki` wheel, no desktop app, nothing
left running) in a private venv at ~/.local/share/jmreads-anki/venv, and
re-execs itself there when started by any other python.

Credentials. The AnkiWeb password lives only in 1Password (vault `agents`,
item `AnkiWeb`, fields username + password). `login` reads it through the op
service account, trades it for AnkiWeb's sync key, and keeps only that key, in
~/.config/jmreads-anki/sync.json (0600, outside the vault and Syncthing). The
password is never written to disk, printed or logged. Changing the AnkiWeb
password revokes the key; run `login` again.

Safety. This copy never does a full upload. When AnkiWeb and this copy have
diverged past a normal merge, AnkiWeb wins and this copy is replaced by a
full download, so a mistake here cannot overwrite JM's collection.

Sessions. `session [N]` syncs, then prints N due cards as JSON (rendered
front and back, plus the interval each grade would give). `answer ID GRADE
[MS]` records a grade (1 again, 2 hard, 3 good, 4 easy) through Anki's own
scheduler, exactly as the app would; it only accepts cards the last session
handed out, and skips one that changed since (reviewed on the phone
meanwhile). `finish` syncs the grades up. An abandoned session is harmless:
its grades ride along with the next sync.

Usage: anki_link.py login | sync | status | session [N] | answer ID GRADE [MS] | finish
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HOME = Path.home() / ".local" / "share" / "jmreads-anki"
VENV_PY = HOME / "venv" / "bin" / "python"
# ANKI_LINK_DIR points a test at a scratch copy; such a copy never syncs.
DATA = Path(os.environ.get("ANKI_LINK_DIR") or HOME)
OFFLINE = bool(os.environ.get("ANKI_LINK_DIR"))
COLLECTION = DATA / "collection.anki2"
SESSION_FILE = DATA / "session.json"
SESSION_SIZE = 10
MAX_ANSWER_MS = 60_000      # Anki's own default cap on time counted per card
KEY_FILE = Path.home() / ".config" / "jmreads-anki" / "sync.json"
OP_TOKEN = Path.home() / ".config" / "op-agents" / "ix-agents.token"
OP_ITEM = "AnkiWeb"


def _in_venv() -> None:
    if Path(sys.executable).resolve() != VENV_PY.resolve() and VENV_PY.exists() \
            and not os.environ.get("ANKI_LINK_NO_REEXEC"):
        os.execv(str(VENV_PY), [str(VENV_PY), *sys.argv])


def _op(field: str) -> str:
    env = dict(os.environ, OP_SERVICE_ACCOUNT_TOKEN=OP_TOKEN.read_text().strip())
    # Any item whose title mentions AnkiWeb (1Password's autosave calls it
    # "Sign Up - AnkiWeb"); read by id so the title's spaces do not matter.
    ls = subprocess.run(["op", "item", "list", "--vault", "agents", "--format", "json"],
                        capture_output=True, text=True, env=env, timeout=30)
    ids = [i["id"] for i in json.loads(ls.stdout or "[]") if OP_ITEM.lower() in i["title"].lower()]
    if len(ids) != 1:
        sys.exit(f"anki_link: expected one `{OP_ITEM}` item in the 1Password agents vault, found {len(ids)}")
    r = subprocess.run(["op", "read", f"op://agents/{ids[0]}/{field}"],
                       capture_output=True, text=True, env=env, timeout=30)
    if r.returncode != 0 or not r.stdout.strip():
        sys.exit(f"anki_link: the `{OP_ITEM}` item in the 1Password agents vault has no `{field}`")
    return r.stdout.strip()


_lock_fh = None


def _open():
    """Open the collection, holding a file lock until this process exits, so
    the dashboard's overlapping calls queue up instead of colliding."""
    global _lock_fh
    import fcntl
    from anki.collection import Collection
    DATA.mkdir(parents=True, exist_ok=True)
    if _lock_fh is None:
        _lock_fh = open(DATA / "lock", "w")
        fcntl.flock(_lock_fh, fcntl.LOCK_EX)
    return Collection(str(COLLECTION))


def _auth():
    from anki.sync_pb2 import SyncAuth
    try:
        saved = json.loads(KEY_FILE.read_text())
    except (OSError, ValueError):
        sys.exit("anki_link: not logged in; run `anki_link.py login`")
    auth = SyncAuth(hkey=saved["hkey"])
    if saved.get("endpoint"):   # unset means AnkiWeb's default; "" is rejected
        auth.endpoint = saved["endpoint"]
    return auth


def _save_key(hkey: str, endpoint: str) -> None:
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEY_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"hkey": hkey, "endpoint": endpoint}, f)
    tmp.replace(KEY_FILE)


def login() -> None:
    col = _open()
    try:
        auth = col.sync_login(_op("username"), _op("password"), None)
    except Exception as e:
        sys.exit(f"anki_link: AnkiWeb refused the login ({type(e).__name__})")
    finally:
        col.close()
    _save_key(auth.hkey, auth.endpoint or "")
    print("anki_link: logged in; sync key saved")


def sync(col=None) -> str:
    """Bring this copy level with AnkiWeb. Returns what happened."""
    from anki.sync_pb2 import SyncCollectionResponse as R
    if OFFLINE:
        return "offline copy"
    own = col is None
    col = col or _open()
    try:
        auth = _auth()
        out = col.sync_collection(auth, False)
        if out.new_endpoint:
            auth.endpoint = out.new_endpoint
            _save_key(auth.hkey, auth.endpoint)
        if out.required in (R.NO_CHANGES, R.NORMAL_SYNC):
            return "in sync" if out.required == R.NO_CHANGES else "merged"
        # FULL_SYNC / FULL_DOWNLOAD / FULL_UPLOAD: AnkiWeb wins, always.
        col.close_for_full_sync()
        col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
        col.reopen(after_full_sync=True)
        return "replaced by AnkiWeb's copy"
    finally:
        if own:
            col.close()


def status() -> None:
    col = _open()
    try:
        print("sync:", sync(col))
        print("notes:", col.note_count(), "| cards:", col.card_count())
        for node in col.sched.deck_due_tree().children:
            print(f"  {node.name}: {node.new_count} new, {node.learn_count} learning, {node.review_count} due")
    finally:
        col.close()


def _plain(label: str) -> str:
    return "".join(ch for ch in label if ch not in "\u2068\u2069")   # bidi isolates


def plain(card_html: str) -> str:
    """A rendered card as plain text, one line per <br>/block/<hr>, for the
    phone feed, which draws native text and no web view (2026-12-18). Styles,
    scripts and [sound:] tags go; so would an image, but no due card has one."""
    s = re.sub(r"(?is)<(style|script)\b.*?</\1\s*>", "", card_html)
    s = re.sub(r"\[sound:[^\]]*\]", "", s)
    s = re.sub(r"\s+", " ", s)                       # source newlines are not breaks
    s = re.sub(r"(?i)<br\s*/?>|</(?:div|p|li|tr|h[1-6])\s*>|<hr\b[^>]*>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return "\n".join(ln.strip() for ln in s.split("\n") if ln.strip())


def session(n: int = SESSION_SIZE) -> dict:
    col = _open()
    try:
        synced = sync(col)
        q = col.sched.get_queued_cards(fetch_limit=n)
        cards, issued = [], {}
        for qc in q.cards:
            c = col.get_card(qc.card.id)
            front, back = c.question(), c.answer()
            cards.append({"id": str(c.id), "front": front, "back": back,
                          "front_text": plain(front), "back_text": plain(back),
                          "next": [_plain(x) for x in col.sched.describe_next_states(qc.states)]})
            issued[str(c.id)] = c.mod
        SESSION_FILE.write_text(json.dumps(issued))
        return {"sync": synced, "cards": cards,
                "due": q.new_count + q.learning_count + q.review_count}
    finally:
        col.close()


def answer(card_id: str, grade: int, ms: int = 0) -> dict:
    import anki.collection   # noqa: F401  (must load before anki.scheduler)
    from anki.scheduler.v3 import CardAnswer
    from anki.utils import int_time
    ratings = {1: CardAnswer.AGAIN, 2: CardAnswer.HARD, 3: CardAnswer.GOOD, 4: CardAnswer.EASY}
    if grade not in ratings:
        return {"ok": False, "why": "grade must be 1-4"}
    try:
        issued = json.loads(SESSION_FILE.read_text())
    except (OSError, ValueError):
        issued = {}
    if card_id not in issued:
        return {"ok": False, "why": "card was not handed out by the last session"}
    col = _open()
    try:
        card = col.get_card(int(card_id))
        if card.mod != issued[card_id]:
            return {"ok": False, "why": "card changed since it was handed out"}
        states = col._backend.get_scheduling_states(card.id)
        new = {1: states.again, 2: states.hard, 3: states.good, 4: states.easy}[grade]
        col.sched.answer_card(CardAnswer(
            card_id=card.id, current_state=states.current, new_state=new, rating=ratings[grade],
            answered_at_millis=int_time(1000), milliseconds_taken=max(0, min(int(ms), MAX_ANSWER_MS))))
        del issued[card_id]                       # one grade per hand-out
        SESSION_FILE.write_text(json.dumps(issued))
        return {"ok": True, "left": len(issued)}
    finally:
        col.close()


def call(*args: str, timeout: float = 120):
    """Run one command of this file as a subprocess (it re-execs into the venv
    whatever python the caller is) and return (ok, its JSON or {"error": ...}).
    For servers on the system python: vault-mobile's /brief/anki."""
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), *args], capture_output=True,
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


if __name__ == "__main__":
    _in_venv()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "login":
        login()
    elif cmd == "sync":
        print("sync:", sync())
    elif cmd == "status":
        status()
    elif cmd == "session":
        print(json.dumps(session(int(sys.argv[2]) if len(sys.argv) > 2 else SESSION_SIZE), ensure_ascii=False))
    elif cmd == "answer" and len(sys.argv) >= 4:
        print(json.dumps(answer(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]) if len(sys.argv) > 4 else 0)))
    elif cmd == "finish":
        print(json.dumps({"sync": sync()}))
    else:
        sys.exit("usage: anki_link.py login | sync | status | session [N] | answer ID GRADE [MS] | finish")
