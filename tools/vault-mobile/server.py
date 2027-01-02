#!/usr/bin/env python3
"""vault-mobile — sync + capture backend for the native phone app.

Runs on ix (always-on). Reached through Tailscale serve (`/vault/` on the
tailnet) and the Funnel (`/vault/` on https://ix.tail9c51d5.ts.net:8443) so the
phone works with its VPN off. Tailscale strips the path prefix, so routes here
live at `/`.

Endpoints (all but /healthz require `Authorization: Bearer <device token>`):

  GET  /healthz            liveness, no auth
  GET  /manifest           full subset manifest; honours If-None-Match (304)
  GET  /file?p=<rel>       raw bytes of a manifest-listed path (never joins
                           arbitrary input onto the filesystem); X-Sha256 header
  POST /drop               new capture -> z_ibx/phone/<stamp>-<id4>-<device>.md
                           body: {"id": uuid, "created_at": ISO local, "body": str,
                                  "title": optional}; idempotent on id
  POST /image              raw JPEG/PNG body (X-Capture-Id, X-Created-At headers)
                           -> z_asts/z_ibx--phone--<stamp>-<id4>.jpg; returns the
                           `![[name]]` embed; idempotent on id + bytes
  GET  /captures           last 50 captures this device dropped (for the
                           outbox-depth / "did it land" UI)
  GET  /brief[?days=N]     the jmreads daily briefs (Techmeme, The Economist)
                           of the last N days (default 3, max 14), newest first,
                           for the jmreads iPhone app (2026-12-07); each item
                           carries a server-computed `key` and JM's `vote`,
                           and `report` (the AI report's text) once one is
                           written for it (2027-01-02)
  POST /brief/feedback     {story, key, vote: 1|-1|0}: thumbs on one brief
                           item, appended to the jmreads feedback ledger
                           (last entry per story+key wins); a 1 also starts
                           the item's AI report in the background
                           (tools/jmreads-brief/story_report.py)
  POST /brief/anki/session ten due Anki cards as plain text (front, back, the
                           interval each grade gives), after an AnkiWeb sync
  POST /brief/anki/answer  {id, grade: 1-4, ms}: grade one handed-out card;
                           200 {"ok": false, "why"} when Anki skips it
  POST /brief/anki/finish  sync the grades up to AnkiWeb

Tokens: ~/.config/vault-mobile/tokens.json  {"<device>": "<hex>"}; mint with
`python3 server.py token <device>`; revoke by deleting the entry. Compare is
constant time over every token so a leaked timing side channel yields nothing.

The phone NEVER edits existing vault files. Captures are append-only new
files, so there is nothing to merge across Syncthing / git / Obsidian Sync.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Deque, Dict, Optional

from flask import Flask, Response, abort, g, jsonify, request, send_file

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manifest import ManifestService, SubsetTooLarge  # noqa: E402
from merge3 import drop_delivered, merge3  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jmreads-brief"))
import feed_policy  # noqa: E402  (jm reads: hidden sources + per-source daily card cap, 2026-12-17)
import anki_link  # noqa: E402  (jm reads: Anki cards in the phone feed, 2026-12-18; stdlib-only at import)
import story_report  # noqa: E402  (jm reads: AI report on a thumbs-upped item, 2027-01-02; stdlib-only at import)

VAULT = Path(os.environ.get("VAULT_MOBILE_VAULT", Path.home() / "vault"))
TOKENS_FILE = Path(os.environ.get("VAULT_MOBILE_TOKENS", Path.home() / ".config" / "vault-mobile" / "tokens.json"))
CACHE_FILE = Path(os.environ.get("VAULT_MOBILE_CACHE", Path.home() / ".cache" / "vault-mobile" / "hash-cache.json"))
PORT = int(os.environ.get("VAULT_MOBILE_PORT", "5571"))
CAPTURE_DIR = "z_ibx/phone"
# Written by tools/jmreads-brief/techmeme_brief.py and ~/code/x953-hcmc0
# (feed_writer.py); read-only here. Outside the vault on purpose.
STORIES_DIR = Path(os.environ.get("VAULT_MOBILE_STORIES", Path.home() / ".local" / "state" / "jmreads" / "stories"))
FEEDBACK_RATE_PER_MIN = 120
_STORY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_feedback_lock = threading.Lock()


def feedback_file() -> Path:
    """jmreads thumbs ledger, next to the stories dir. Resolved per call so a
    test that repoints STORIES_DIR never writes JM's real ledger."""
    env = os.environ.get("VAULT_MOBILE_FEEDBACK")
    return Path(env) if env else STORIES_DIR.parent / "feedback.jsonl"
# Append-in-place targets (2026-10-20: "new-notes editable, just keep
# appending"). The ONLY vault files the phone may modify; everything else
# still lands as a new capture file. Idempotent on capture id via a ledger.
APPEND_TARGETS = {"z_ibx/new-notes.md"}
APPEND_LEDGER = Path(os.environ.get("VAULT_MOBILE_APPENDS",
                                    Path.home() / ".config" / "vault-mobile" / "appends.json"))
# Every version of an APPEND_TARGET this server has served or written, by
# sha256, so a put whose base has moved on can be three-way merged against
# the text the phone actually edited (2026-10-21; see merge3.py).
VERSIONS_DIR = Path(os.environ.get("VAULT_MOBILE_VERSIONS",
                                   Path.home() / ".cache" / "vault-mobile" / "versions"))
VERSIONS_KEEP_DAYS = 180
# One writer at a time for the append targets: Flask is threaded, and a
# read-modify-write racing another put or append would drop one of them.
_edit_lock = threading.Lock()
MAX_BODY = 256 * 1024  # a capture is text; anything bigger is a bug or abuse
DROP_RATE_PER_MIN = 60
# Photos (2026-12-05: "inkwell should be able to accept photos"). Vault rule:
# images live only in root z_asts/, named {domain}--{context}--{file}. The
# phone sends a downscaled JPEG (~0.3-1 MB); the cap is generous for PNGs.
ASSET_DIR = "z_asts"
ASSET_PREFIX = "z_ibx--phone--"
MAX_IMAGE = 12 * 1024 * 1024
IMAGE_RATE_PER_MIN = 30

log = logging.getLogger("vault-mobile")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY
manifests = ManifestService(VAULT, cache_path=CACHE_FILE)

_DEVICE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_ID_RE = re.compile(r"^[0-9a-fA-F-]{4,64}$")


# ---------------------------------------------------------------- tokens


def load_tokens() -> Dict[str, str]:
    try:
        d = json.loads(TOKENS_FILE.read_text())
    except FileNotFoundError:
        return {}
    return {k: v for k, v in d.items() if isinstance(v, str)}


def mint_token(device: str) -> str:
    if not _DEVICE_RE.match(device):
        raise SystemExit(f"device name must match {_DEVICE_RE.pattern}")
    toks = load_tokens()
    tok = secrets.token_hex(32)
    toks[device] = tok
    TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKENS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(toks, indent=1))
    os.replace(tmp, TOKENS_FILE)
    os.chmod(TOKENS_FILE, 0o600)
    return tok


def device_for(presented: str) -> Optional[str]:
    found = None
    for device, tok in load_tokens().items():  # constant time across the set
        if hmac.compare_digest(tok.encode(), presented.encode()):
            found = device
    return found


@app.before_request
def _auth():
    if request.path == "/healthz":
        return None
    hdr = request.headers.get("Authorization", "")
    if not hdr.startswith("Bearer "):
        abort(401)
    device = device_for(hdr[7:].strip())
    if device is None:
        abort(401)
    g.device = device
    if request.path == "/image":
        request.max_content_length = MAX_IMAGE  # Flask 3.1: per-request override of the 256 KB cap
    return None


# ---------------------------------------------------------------- rate limit

_hits: Dict[str, Deque[float]] = defaultdict(deque)
_hits_lock = threading.Lock()


def _rate_ok(key: str, per_min: int) -> bool:
    now = time.monotonic()
    with _hits_lock:
        q = _hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_min:
            return False
        q.append(now)
        return True


# ---------------------------------------------------------------- routes


@app.route("/healthz")
def healthz():
    return jsonify({"ok": True, "vault": str(VAULT), "ts": int(time.time())})


@app.route("/manifest")
def manifest():
    try:
        m, etag = manifests.get(force=request.args.get("force") == "1")
    except SubsetTooLarge as e:
        return jsonify({"error": "subset_too_large", "total_bytes": e.total_bytes, "cap_bytes": e.cap_bytes, "count": e.count}), 507
    if request.headers.get("If-None-Match") == etag:
        return Response(status=304, headers={"ETag": etag})
    resp = jsonify(m)
    resp.headers["ETag"] = etag
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/file")
def file():
    rel = request.args.get("p", "")
    try:
        entry = manifests.paths().get(rel)
    except SubsetTooLarge:
        abort(507)
    if entry is None:
        abort(404)  # not in the published set: never touch the filesystem
    path = VAULT / rel
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        abort(410)
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    if rel in APPEND_TARGETS:
        _snapshot(rel, data, sha)
        _note_adopted(rel, sha)
    resp = Response(data, mimetype="text/markdown; charset=utf-8")
    resp.headers["X-Sha256"] = sha
    resp.headers["X-Manifest-Sha256"] = entry["h"]  # differs if an agent wrote mid-sync; client re-pulls
    resp.headers["Cache-Control"] = "no-cache"
    return resp


_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-[0-9a-f]{4}-[a-z0-9-]+\.md$")


def _capture_filename(created_at: datetime, cid: str, device: str) -> str:
    id4 = re.sub(r"[^0-9a-f]", "", cid.lower())[:4].ljust(4, "0")
    return f"{created_at.strftime('%Y-%m-%d-%H%M%S')}-{id4}-{device}.md"


def _parse_created(s: Optional[str]) -> datetime:
    if not s:
        return datetime.now()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except ValueError:
        return datetime.now()


@app.route("/drop", methods=["POST"])
def drop():
    if not _rate_ok(f"drop:{g.device}", DROP_RATE_PER_MIN):
        abort(429)
    j = request.get_json(silent=True) or {}
    cid = str(j.get("id", ""))
    body = j.get("body")
    if not _ID_RE.match(cid) or not isinstance(body, str) or not body.strip():
        return jsonify({"error": "need id (hex/uuid) and non-empty body"}), 400
    created = _parse_created(j.get("created_at"))
    title = (j.get("title") or "").strip()
    target = (j.get("target") or "").strip()
    if target and (j.get("mode") or "") == "put":
        return _put(target, cid, body, str(j.get("base_sha") or ""), created)
    if target:
        return _append(target, cid, body, created)
    cap_dir = VAULT / CAPTURE_DIR
    cap_dir.mkdir(parents=True, exist_ok=True)

    # Idempotent on id: a retried upload after a lost ACK must not duplicate.
    id_marker = f"id: {cid}"
    for existing in cap_dir.glob(f"*-{g.device}.md"):
        try:
            head = existing.read_text(encoding="utf-8", errors="replace")[:600]
        except OSError:
            continue
        if id_marker in head:
            return jsonify({"ok": True, "path": f"{CAPTURE_DIR}/{existing.name}", "existing": True})

    name = _capture_filename(created, cid, g.device)
    path = cap_dir / name
    if path.exists():  # same second + same id4 from the same device: practically impossible, but never clobber
        name = _capture_filename(created, secrets.token_hex(2), g.device)
        path = cap_dir / name
    fm_title = title or body.strip().splitlines()[0][:80]
    text = (
        "---\n"
        f"title: {json.dumps(fm_title, ensure_ascii=False)}\n"
        f"date: {created.strftime('%Y-%m-%d')}\n"
        "type: capture\n"
        "tags: [z_ibx, phone]\n"
        f"source: phone/{g.device}\n"
        f"created_at: {created.strftime('%Y-%m-%dT%H:%M:%S')}\n"
        f"{id_marker}\n"
        "---\n\n"
        f"{body.strip()}\n"
    )
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    log.info("drop %s -> %s (%d bytes)", g.device, name, len(text))
    return jsonify({"ok": True, "path": f"{CAPTURE_DIR}/{name}", "existing": False}), 201


def _load_ledger() -> dict:
    """{"ids": [capture ids applied], "last": {"<device> <target>": sha of
    the last put that device made, when it landed as sent}, "sent": {same
    key: sha of the last text that device sent, landed as sent or not},
    "adopted": {same key: ISO time the device was last handed text it did
    not write}}. Older files were a bare id list, or had no sent/adopted."""
    try:
        j = json.loads(APPEND_LEDGER.read_text())
    except (OSError, ValueError):
        return {"ids": set(), "last": {}, "sent": {}, "adopted": {}}
    if isinstance(j, list):
        return {"ids": set(j), "last": {}, "sent": {}, "adopted": {}}
    return {"ids": set(j.get("ids", [])), "last": dict(j.get("last", {})),
            "sent": dict(j.get("sent", {})), "adopted": dict(j.get("adopted", {}))}


def _note_adopted(target: str, sha: str) -> None:
    """The device just fetched an append target. If that is not the text it
    last sent, its buffer now starts from the server's copy, and a put it
    creates from here on is fresh typing, not a stale resend (_stale_resend)."""
    key = f"{g.device} {target}"
    with _edit_lock:
        ledger = _load_ledger()
        if ledger["sent"].get(key) in (None, sha):
            return
        ledger["adopted"][key] = datetime.now().isoformat(timespec="seconds")
        _save_ledger(ledger["ids"], ledger["last"], ledger["sent"], ledger["adopted"])


def _stale_resend(ledger: dict, key: str, target: str, cur_sha: str, created: datetime) -> Optional[bytes]:
    """The text this device last sent, when the incoming put may be re-sending
    parts of it from a stale buffer: the file has moved on from that text and
    the put was created before the device was handed anything newer."""
    sent = ledger["sent"].get(key)
    if not sent or sent == cur_sha:
        return None
    adopted = ledger["adopted"].get(key)
    if adopted:
        try:
            if created > datetime.fromisoformat(adopted):
                return None
        except ValueError:
            pass
    return _snapshot_read(target, sent)


def _append_ledger() -> set:
    return _load_ledger()["ids"]


def _snapshot(target: str, data: bytes, sha: Optional[str] = None) -> None:
    """Remember one version of an append target (idempotent, tiny files)."""
    import hashlib
    sha = sha or hashlib.sha256(data).hexdigest()
    d = VERSIONS_DIR / target.replace("/", "__")
    try:
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sha}.md"
        if not f.exists():
            f.write_bytes(data)
    except OSError as e:
        log.warning("snapshot failed for %s: %s", target, e)


def _snapshot_read(target: str, sha: str) -> Optional[bytes]:
    if not sha:
        return None
    f = VERSIONS_DIR / target.replace("/", "__") / f"{sha}.md"
    try:
        return f.read_bytes()
    except OSError:
        return None


def _snapshot_prune(target: str, keep: set) -> None:
    d = VERSIONS_DIR / target.replace("/", "__")
    cutoff = time.time() - VERSIONS_KEEP_DAYS * 86400
    try:
        for f in d.glob("*.md"):
            if f.stem not in keep and f.stat().st_mtime < cutoff:
                f.unlink()
    except OSError:
        pass


def _snapshot_current() -> None:
    """At startup, remember the live text of every append target so the
    phone's current base is known even before its next /file."""
    for t in APPEND_TARGETS:
        try:
            _snapshot(t, (VAULT / t).read_bytes())
        except OSError:
            pass


def _append(target: str, cid: str, body: str, created: datetime):
    """Append one block to an allow-listed vault file. A date line
    (YYYY.MM.DD, the /notes skill's block-date header) is written first when
    the file has none for that day. Atomic replace; idempotent on id."""
    if target not in APPEND_TARGETS:
        return jsonify({"error": f"append not allowed: {target}"}), 400
    with _edit_lock:
        return _append_locked(target, cid, body, created)


def _append_locked(target: str, cid: str, body: str, created: datetime):
    seen = _append_ledger()
    if cid in seen:
        return jsonify({"ok": True, "path": target, "existing": True, "appended": True})
    path = VAULT / target
    try:
        cur = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError as e:
        return jsonify({"error": f"read failed: {e}"}), 500
    day = created.strftime("%Y.%m.%d")
    has_day = any(ln.strip() == day for ln in cur.splitlines())
    block = ("" if cur.endswith("\n\n") or not cur else ("\n" if cur.endswith("\n") else "\n\n"))
    if not has_day:
        block += day + "\n"
    block += body.strip() + "\n"
    import hashlib
    new_bytes = (cur + block).encode("utf-8")
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(new_bytes)
    os.replace(tmp, path)
    sha = hashlib.sha256(new_bytes).hexdigest()
    _snapshot(target, new_bytes, sha)
    seen.add(cid)
    _save_ledger(seen)
    manifests.invalidate()
    log.info("append %s -> %s (%d bytes)", g.device, target, len(block))
    return jsonify({"ok": True, "path": target, "existing": False, "appended": True,
                    "sha": sha, "body": new_bytes.decode("utf-8")}), 201


def _put(target: str, cid: str, body: str, base_sha: str, created: datetime):
    """Replace an allow-listed file with the phone's full text (2026-10-20:
    new-notes "editable like regular notes"). The phone sends the sha it
    started from. Same sha, or the sha of this device's own last put (it kept
    typing across a round trip): plain replace. Otherwise the file moved on
    (desktop edit, /notes clear) and the server three-way merges base/ours/
    theirs (2026-10-21, merge3.py), keeping the pre-merge server copy in
    z_ibx/archive. A base this server never saw falls back to the phone's
    text winning, again with the archive copy. Idempotent on id."""
    if target not in APPEND_TARGETS:
        return jsonify({"error": f"edit not allowed: {target}"}), 400
    with _edit_lock:
        return _put_locked(target, cid, body, base_sha, created)


def _put_locked(target: str, cid: str, body: str, base_sha: str, created: datetime):
    import hashlib
    ledger = _load_ledger()
    seen = ledger["ids"]
    if cid in seen:
        return jsonify({"ok": True, "path": target, "existing": True, "put": True})
    path = VAULT / target
    try:
        cur = path.read_bytes() if path.exists() else b""
    except OSError as e:
        return jsonify({"error": f"read failed: {e}"}), 500
    cur_sha = hashlib.sha256(cur).hexdigest()
    new_bytes = body.encode("utf-8")
    raw_bytes = new_bytes                 # the phone's text exactly as sent
    last_key = f"{g.device} {target}"
    out = {"ok": True, "path": target, "existing": False, "put": True}
    if new_bytes == cur:
        seen.add(cid)
        ledger["sent"][last_key] = cur_sha
        _save_ledger(seen, ledger["last"], ledger["sent"], ledger["adopted"])
        out.update(unchanged=True, sha=cur_sha)
        return jsonify(out)
    conflict = None
    how = ""
    # Lines this phone already delivered, re-sent from a stale buffer, come
    # out before the text is written or merged (2026-12-12: a request /notes
    # had filed into Todoist and deleted came back with a queued put).
    filtered = 0
    delivered = _stale_resend(ledger, last_key, target, cur_sha, created) if cur and base_sha else None
    if delivered is not None:
        base_bytes = cur if base_sha == cur_sha else _snapshot_read(target, base_sha)
        if base_bytes is not None:
            body, filtered = drop_delivered(base_bytes.decode("utf-8", "replace"), body,
                                            delivered.decode("utf-8", "replace"))
    if filtered:
        new_bytes = body.encode("utf-8")   # the text as sent is snapshotted below
        out["filtered"] = filtered
        how = f", {filtered} already-delivered line(s) not re-added"
    sent_sha = hashlib.sha256(raw_bytes).hexdigest()
    if cur and base_sha and base_sha != cur_sha and ledger["last"].get(last_key) != cur_sha:
        arc = VAULT / "z_ibx" / "archive" / created.strftime("%Y-%m")
        arc.mkdir(parents=True, exist_ok=True)
        conflict = arc / f"{path.stem}.conflict-{created.strftime('%Y%m%d-%H%M%S')}-{g.device}{path.suffix}"
        conflict.write_bytes(cur)
        _snapshot(target, cur, cur_sha)
        base = _snapshot_read(target, base_sha)
        if base is not None:
            info: dict = {}
            merged, conflicted = merge3(base.decode("utf-8", "replace"), cur.decode("utf-8", "replace"),
                                        body, ours_label="ix", theirs_label=g.device, info=info)
            new_bytes = merged.encode("utf-8")
            out["merged"] = True
            how += ", merged with conflict markers" if conflicted else ", merged"
            if conflicted:
                out["conflicted"] = True
            if info.get("lossy"):
                # both sides rewrote a region: ix kept, phone's typed lines
                # added, base lines only the phone still had dropped
                out["lossy"] = True
                how += " (lossy: stale phone lines dropped)"
        else:
            how += ", base unknown: phone text kept, server copy archived"
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(new_bytes)
    os.replace(tmp, path)
    sha = hashlib.sha256(new_bytes).hexdigest()
    _snapshot(target, new_bytes, sha)
    seen.add(cid)
    # Only a put that landed as sent is this device's "own last put". A merged
    # result is text the phone has not seen yet: its next queued put still
    # carries the old base, and treating that as a strict successor replaced
    # the merge with the stale buffer (2026-12-05: an o314 fragment and a draft
    # email vanished from new-notes). Forget it, so that put merges again.
    # `sent` is the phone's own text either way: what a later queued put is
    # compared against (_stale_resend). A file that differs from it is text
    # the response hands the phone, so later puts are fresh from now on.
    ledger["sent"][last_key] = sent_sha
    if conflict or filtered:
        ledger["last"].pop(last_key, None)
        _snapshot(target, raw_bytes, sent_sha)
        ledger["adopted"][last_key] = datetime.now().isoformat(timespec="seconds")
    else:
        ledger["last"][last_key] = sha
        ledger["adopted"].pop(last_key, None)
    _save_ledger(seen, ledger["last"], ledger["sent"], ledger["adopted"])
    _snapshot_prune(target, set(ledger["last"].values()) | set(ledger["sent"].values()) | {sha, cur_sha})
    manifests.invalidate()
    log.info("put %s -> %s (%d bytes%s)", g.device, target, len(new_bytes), how)
    out.update(sha=sha, body=new_bytes.decode("utf-8", "replace"))
    if conflict:
        out["conflict"] = str(conflict.relative_to(VAULT))
    return jsonify(out), 201


def _save_ledger(seen: set, last: Optional[dict] = None, sent: Optional[dict] = None,
                 adopted: Optional[dict] = None) -> None:
    if last is None or sent is None or adopted is None:
        old = _load_ledger()
        last = old["last"] if last is None else last
        sent = old["sent"] if sent is None else sent
        adopted = old["adopted"] if adopted is None else adopted
    try:
        APPEND_LEDGER.parent.mkdir(parents=True, exist_ok=True)
        APPEND_LEDGER.write_text(json.dumps({"ids": sorted(seen), "last": last, "sent": sent,
                                             "adopted": adopted}))
    except OSError:
        pass


def _image_ext(data: bytes) -> Optional[str]:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


@app.route("/image", methods=["POST"])
def image():
    """One photo from the phone -> z_asts/. The client inserts the returned
    embed into the note it is editing. Idempotent: a retry with the same id
    and bytes returns the file already written."""
    if not _rate_ok(f"image:{g.device}", IMAGE_RATE_PER_MIN):
        abort(429)
    cid = request.headers.get("X-Capture-Id", "")
    data = request.get_data(cache=False)
    if not _ID_RE.match(cid):
        return jsonify({"error": "need X-Capture-Id (hex/uuid)"}), 400
    ext = _image_ext(data)
    if ext is None:
        return jsonify({"error": "not a jpeg or png"}), 400
    created = _parse_created(request.headers.get("X-Created-At"))
    d = VAULT / ASSET_DIR
    d.mkdir(parents=True, exist_ok=True)
    id4 = re.sub(r"[^0-9a-f]", "", cid.lower())[:4].ljust(4, "0")
    name = f"{ASSET_PREFIX}{created.strftime('%Y-%m-%d-%H%M%S')}-{id4}.{ext}"
    path = d / name
    if path.exists():
        if path.read_bytes() == data:
            return jsonify({"ok": True, "name": name, "path": f"{ASSET_DIR}/{name}",
                            "embed": f"![[{name}]]", "existing": True})
        name = f"{ASSET_PREFIX}{created.strftime('%Y-%m-%d-%H%M%S')}-{secrets.token_hex(2)}.{ext}"
        path = d / name
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    log.info("image %s -> %s (%d bytes)", g.device, name, len(data))
    return jsonify({"ok": True, "name": name, "path": f"{ASSET_DIR}/{name}",
                    "embed": f"![[{name}]]", "existing": False}), 201


# ---------------------------------------------------------------- assets
# Image embeds for the phone to display (2026-12-05: "it pasted a text link
# but doesn't render on ios"). Names resolve the way Obsidian does: by base
# name anywhere in the vault (not only z_asts/; xk87, i447, qz12 keep images
# beside notes), or by a trailing path for `![[charts/x.png]]`; z_asts/ wins,
# then the shortest path. Access mirrors /file: an image is served only if a
# note the phone may already read (in the manifest) embeds it, or the phone
# uploaded it itself (ASSET_PREFIX). Everything else is a 404.

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic")
_ASSET_NAME_RE = re.compile(r"^[^\\\x00]+\.(?:jpe?g|png|gif|webp|heic)$", re.I)
ASSET_INDEX_TTL = 600     # full re-walk at most every 10 min
ASSET_MISS_RETRY = 30     # a miss may force a re-walk, at most every 30 s


class AssetIndex:
    def __init__(self, root: Path):
        self.root = root
        self._by_base: Dict[str, list] = {}
        self._built = 0.0
        self._lock = threading.Lock()

    def _build(self) -> None:
        by: Dict[str, list] = defaultdict(list)
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
            for f in filenames:
                if f.lower().endswith(IMAGE_EXTS) and not f.startswith("."):
                    rel = os.path.relpath(os.path.join(dirpath, f), self.root).replace(os.sep, "/")
                    by[f.lower()].append(rel)
        self._by_base = dict(by)
        self._built = time.monotonic()

    def _pick(self, name: str) -> Optional[str]:
        n = name.lower()
        cands = self._by_base.get(n.rsplit("/", 1)[-1], [])
        if "/" in n:
            cands = [c for c in cands if c.lower() == n or c.lower().endswith("/" + n)]
        if not cands:
            return None
        return min(cands, key=lambda c: (not c.startswith(ASSET_DIR + "/"), len(c), c))

    def resolve(self, name: str) -> Optional[str]:
        with self._lock:
            age = time.monotonic() - self._built
            if not self._built or age > ASSET_INDEX_TTL:
                self._build()
                age = 0
            hit = self._pick(name)
            if hit is None and age > ASSET_MISS_RETRY:
                self._build()
                hit = self._pick(name)
            return hit


assets = AssetIndex(VAULT)


def _asset_allowed(name: str, note: str) -> bool:
    if name.startswith(ASSET_PREFIX) and "/" not in name:
        return True
    if not note:
        return False
    try:
        if manifests.paths().get(note) is None:
            return False
    except SubsetTooLarge:
        return False
    try:
        return ("![[" + name) in (VAULT / note).read_text(errors="ignore")
    except OSError:
        return False


@app.route("/asset")
def asset():
    name = request.args.get("n", "")
    if not _ASSET_NAME_RE.match(name) or any(seg in ("", ".", "..") or seg.startswith(".") for seg in name.split("/")):
        abort(404)
    if not _asset_allowed(name, request.args.get("p", "")):
        abort(404)
    rel = assets.resolve(name)
    if rel is None:
        abort(404)
    root = VAULT.resolve()
    path = (VAULT / rel).resolve()
    if root not in path.parents or not path.is_file():
        abort(404)   # symlink out of the vault, or deleted since the walk
    resp = send_file(path, conditional=True, max_age=30 * 86400)
    resp.cache_control.public = False
    resp.cache_control.private = True
    return resp


@app.route("/captures")
def captures():
    cap_dir = VAULT / CAPTURE_DIR
    if not cap_dir.exists():
        return jsonify({"captures": []})
    names = sorted((p.name for p in cap_dir.glob(f"*-{g.device}.md")), reverse=True)[:50]
    return jsonify({"captures": names})


def _brief_items(rec: dict):
    """(section index, section name, item) triples of a story with a stable per-item `key`: a
    short hash of title + text, suffixed on the rare exact duplicate. The
    server is the only place keys are made; the phone just echoes them."""
    seen: Dict[str, int] = {}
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
            item = {"title": title, "text": text, "key": key if n == 0 else f"{key}-{n}"}
            url = i.get("url")
            if isinstance(url, str) and url.startswith("https://"):
                item["url"] = url   # a link out (licensed poem pages); never part of the key
            yield si, str(sec.get("name") or ""), item


def _votes() -> Dict[tuple, int]:
    """Latest vote per (story, key) from the ledger; bad lines are skipped."""
    out: Dict[tuple, int] = {}
    try:
        lines = feedback_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            e = json.loads(line)
            out[(e["story"], e["key"])] = int(e["vote"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


@app.route("/brief")
def brief():
    """Daily brief stories, newest first. A malformed file is skipped. Only
    the fields the app renders go out; nothing here joins request input onto
    the filesystem. feed_policy.apply (tools/jmreads-brief) then drops the
    retired sources and items and cuts every source to its daily card cap
    (2026-12-17, JM: "remove cal goals and vocab", "limit all cards")."""
    try:
        days = min(max(int(request.args.get("days", 3)), 1), 14)
    except ValueError:
        days = 3
    floor = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    votes = _votes()
    # Finished AI reports (story_report.py, 2027-01-02): the text rides on its
    # item as `report`; an item without one has no such field.
    try:
        reports = {k: r["text"] for k, r in story_report.load(STORIES_DIR).items() if r["status"] == "done" and r["text"]}
    except Exception:
        reports = {}
    out = []
    for path in STORIES_DIR.glob("*.json") if STORIES_DIR.is_dir() else []:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
            day = str(rec["date"])
            datetime.strptime(day, "%Y-%m-%d")
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if day < floor:
            continue
        keyed = list(_brief_items(rec))  # keys are story-wide, as /brief/feedback sees them
        sections = []
        for si, sec in enumerate(rec.get("sections") or []):
            if not isinstance(sec, dict):
                continue
            items = [dict(it, vote=votes.get((path.stem, it["key"]), 0)) for i, _, it in keyed if i == si]
            for it in items:
                if (path.stem, it["key"]) in reports:
                    it["report"] = reports[(path.stem, it["key"])]
            sections.append({"name": str(sec.get("name") or ""), "sub": str(sec.get("sub") or ""),
                             "rtl": bool(sec.get("rtl")), "items": items})
        out.append({"id": path.stem, "date": day, "source": str(rec.get("source") or ""),
                    "kind": str(rec.get("kind") or ""), "title": str(rec.get("title") or rec.get("kind") or ""),
                    "minutes": rec.get("minutes") if isinstance(rec.get("minutes"), int) else None,
                    "sections": [x for x in sections if x["items"]]})
    # Newest day first; within a day the Today card (weather) leads, then
    # the Techmeme brief (the morning read), then the rest (2026-12-10).
    lead = {"Today": 2, "Techmeme": 1}
    out.sort(key=lambda st: (st["date"], lead.get(st["source"], 0), st["id"]), reverse=True)
    # After the sort: a source's cap keeps its first cards in display order.
    resp = jsonify({"stories": feed_policy.apply(out)})
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/brief/feedback", methods=["POST"])
def brief_feedback():
    """Thumbs up/down on one brief item. Appends to the ledger with enough
    context (source, date, section, title) for a later review of what the
    brief should carry. 404 when the item is gone (story rewritten): the
    phone drops the vote rather than retrying forever."""
    if not _rate_ok(f"feedback:{g.device}", FEEDBACK_RATE_PER_MIN):
        abort(429)
    j = request.get_json(silent=True) or {}
    story, key, vote = str(j.get("story") or ""), str(j.get("key") or ""), j.get("vote")
    if not _STORY_RE.match(story) or not re.fullmatch(r"[0-9a-f]{12}(-\d+)?", key) \
            or isinstance(vote, bool) or vote not in (1, -1, 0):
        return jsonify({"error": "need story, key, vote in 1/-1/0"}), 400
    try:
        rec = json.loads((STORIES_DIR / f"{story}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return jsonify({"error": "no such story"}), 404
    hit = next(((name, it) for _, name, it in _brief_items(rec) if it["key"] == key), None)
    if hit is None:
        return jsonify({"error": "no such item"}), 404
    entry = {"ts": datetime.now().isoformat(timespec="seconds"), "device": g.device, "story": story,
             "key": key, "vote": vote, "date": str(rec.get("date") or ""), "source": str(rec.get("source") or ""),
             "section": hit[0], "title": hit[1]["title"] or hit[1]["text"][:100]}
    f = feedback_file()
    with _feedback_lock:
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    # A thumbs-up asks for the item's AI report (2027-01-02, JM: "what should I
    # know / learn based on this story?"). The vote is already on disk; this
    # only marks the report pending and starts a detached writer, and nothing
    # it does changes the reply. The phone sees the text on its next GET /brief.
    if vote == 1:
        try:
            story_report.request(story, key, stories_dir=STORIES_DIR)
        except Exception:
            pass
    return jsonify({"ok": True})


ANKI_RATE_PER_MIN = 60


@app.route("/brief/anki/<cmd>", methods=["POST"])
def brief_anki(cmd):
    """Anki review in the phone feed (2026-12-18, JM: "I still don't see anki
    cards in my jm-reads feed"; 12-17 put them on the web page only). The same
    three anki_link commands as the dashboard's /jmreads/anki. The phone draws
    native text, so the cards go out as plain text, not their HTML. POST only:
    all three write. A skipped card is a 200 with ok false; 502 means
    anki_link itself failed."""
    if not _rate_ok(f"anki:{g.device}", ANKI_RATE_PER_MIN):
        abort(429)
    j = request.get_json(silent=True) or {}
    if cmd == "session":
        ok, out = anki_link.call("session", "10")
        if ok:
            out = {"sync": out.get("sync"), "due": out.get("due"),
                   "cards": [{"id": str(c["id"]), "front": c.get("front_text") or "", "back": c.get("back_text") or "",
                              "next": [str(x) for x in c.get("next") or []]} for c in out.get("cards") or []]}
    elif cmd == "answer":
        cid, grade, ms = str(j.get("id") or ""), j.get("grade"), j.get("ms")
        if not cid.isdigit() or isinstance(grade, bool) or grade not in (1, 2, 3, 4):
            return jsonify({"ok": False, "why": "need id and grade 1-4"}), 400
        ms = int(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0 else 0
        ok, out = anki_link.call("answer", cid, str(grade), str(ms))
    elif cmd == "finish":
        ok, out = anki_link.call("finish")
    else:
        return jsonify({"error": "unknown command"}), 404
    return jsonify(out), (200 if ok else 502)


@app.errorhandler(401)
def _401(_e):
    return jsonify({"error": "unauthorized"}), 401


@app.errorhandler(413)
def _413(_e):
    return jsonify({"error": "too large"}), 413


@app.errorhandler(429)
def _429(_e):
    return jsonify({"error": "rate_limited"}), 429


# ---------------------------------------------------------------- main

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "token":
        print(mint_token(sys.argv[2]))
        sys.exit(0)
    _snapshot_current()
    if len(sys.argv) >= 2 and sys.argv[1] == "tokens":
        for d in load_tokens():
            print(d)
        sys.exit(0)
    log.info("vault-mobile serving %s on 127.0.0.1:%d", VAULT, PORT)
    app.run(host="127.0.0.1", port=PORT, threaded=True)
