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

Usage: anki_link.py login | sync | status
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HOME = Path.home() / ".local" / "share" / "jmreads-anki"
VENV_PY = HOME / "venv" / "bin" / "python"
COLLECTION = HOME / "collection.anki2"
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


def _open():
    from anki.collection import Collection
    HOME.mkdir(parents=True, exist_ok=True)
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


if __name__ == "__main__":
    _in_venv()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "login":
        login()
    elif cmd == "sync":
        print("sync:", sync())
    elif cmd == "status":
        status()
    else:
        sys.exit("usage: anki_link.py login | sync | status")
