#!/usr/bin/env python3
"""hubsync: two-way sync between JM's Todoist (dtd) and m5x2 hub tasks.

Design: ~/vault/m5x2/hub-dtd-task-api-proposal.md. Runs every 2 minutes on Ix
(launchd com.jm.hubsync). Exits quietly until ~/files/i447/secrets/m5x2-hub.env
holds HUB_SESSION or HUB_TOKEN.

Auth (m5x2-platform#210, 2026-12-08): the hub has no API tokens or
task.external_ref yet. HUB_SESSION is JM's hub.m5x2.com `session` cookie
(a 30-day login JWT, sent as `Cookie: session=...`). It is a full login:
keep it in the secrets env file only. HUB_TOKEN (Bearer) takes over once the
hub ships tokens. Without external_ref, the Todoist<->hub id map lives only in
state plus the hub URL in the Todoist description; a hub create writes an
intent first, so a crash between POST and save is adopted, never re-POSTed.

What syncs
- Todoist -> hub: open, non-recurring tasks labelled `hub` plus exactly one
  person label from people.json. Created in the hub assigned to that person,
  moved to Assigned, and the Todoist task gets the hub URL as its first
  description line plus the `waiting` label.
- Hub -> Todoist: open hub tasks assigned to JM. Created in Todoist project
  m5x2 with labels m5x2+hub and the hub URL. No (N) [N], so 0 分 until valued.

State (~/.local/state/jm/hubsync.json) holds, per mapping, the last Todoist
view seen (`todo`) and the last synced values (`snap`). Every pass diffs
both sides against `snap`, so a failed write is simply retried next pass and
hubsync's own writes come back as no-op echoes.

Rules
- A field changed on one side propagates. Changed on both: the hub wins.
- Status: hub Complete/Rejected/Cancelled closes Todoist (plain close, no
  分; a comment for Rejected/Cancelled). Todoist closed -> Complete,
  deleted -> Cancelled, reopened -> Reopened (sent alone, before any field).
  A terminal hub status beats any Todoist edit.
- No field edits are sent into a locked hub record (Complete, Cancelled,
  Rejected, Pending Approval) or while the Todoist task is closed; they wait.
- Hub 401 raises one 😈 Todoist card; it clears on the next good pass.

Sign-in: hublogin.py refreshes HUB_SESSION headlessly from its own saved
Chrome profile (~/.config/hubsync/browser_profile) whenever it is missing or
the hub says 401 (6h backoff after a failure). One-time setup, and the fix
whenever Google wants a password again: hublogin.py --interactive.
JM's personnel id and node path come from /api/auth/me.

Usage: hubsync.py | hubsync.py people   (refill people.json ids)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_PATH = Path.home() / "files/i447/secrets/m5x2-hub.env"
STATE_PATH = Path.home() / ".local/state/jm/hubsync.json"
PEOPLE_PATH = HERE / "people.json"
LOG_PATH = Path("/tmp/hubsync.log")

TODOIST_API = "https://api.todoist.com/api/v1"
TODOIST_TOKEN_FILE = Path.home() / ".config/todoist/token"
M5X2_PROJECT_ID = "6Crfmq5Pjp462w3C"
SYNC_LABEL = "hub"
WAITING_LABEL = "waiting"
# 2026-12-09 mirror-all: every open one-off @m5x2 task goes to the hub with no
# tagging (assigned to JM unless a person label says otherwise). @nohub opts a
# task out, and pulls an already-shared one back (hub copy Cancelled).
MIRROR_LABEL = "m5x2"
OPTOUT_LABEL = "nohub"
JM_KEY = "__jm__"
MAX_CREATES_PER_PASS = 15
DECOR_PREFIX_RE = re.compile(r"^((?:😈\s*)?(?:1g:\s*)?)")
LINK_RE = re.compile(r"\s*\[\(link\)\]\([^)\s]*\)")

TERMINAL = {"Complete", "Rejected", "Cancelled"}
LOCKED = TERMINAL | {"Pending Approval"}
OPEN_STATUSES = ["Evaluating", "Pending Approval", "Pending Assignment", "Assigned",
                 "Scheduled", "In-progress", "Past Due", "Rescheduled", "Blocked",
                 "Reopened"]
FIELDS = ("name", "notes", "due")
KEEP_DONE_DAYS = 30

URL_RE = re.compile(r"https://hub\.m5x2\.com/\S*?/work-management/tasks/"
                    r"([0-9a-fA-F-]{36})")
VALUE_TOKEN_RE = re.compile(r"(?<!\S)(\(\d+\)|\[\d+\]|\{\d+\})(?!\S)")


class HubAuthError(Exception):
    pass


class HubError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"hub {status}: {body[:300]}")
        self.status = status
        self.body = body


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    try:
        with LOG_PATH.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


# --- pure helpers -----------------------------------------------------------

def split_name(content: str) -> tuple[str, str]:
    """'Build SOP (30) [30]' -> ('Build SOP', '(30) [30]'). The 分 tokens stay
    in Todoist only; the hub never sees them."""
    tokens = VALUE_TOKEN_RE.findall(content)
    base = " ".join(VALUE_TOKEN_RE.sub(" ", content).split())
    return base, " ".join(tokens)


def join_name(base: str, suffix: str) -> str:
    return f"{base} {suffix}".strip()


def hub_url(base_url: str, hub_id: str) -> str:
    return f"{base_url.rstrip('/')}/work-management/tasks/{hub_id}"


def parse_hub_id(description: str) -> str | None:
    m = URL_RE.search(description or "")
    return m.group(1).lower() if m else None


def strip_url_line(description: str) -> str:
    lines = (description or "").split("\n")
    kept = [ln for ln in lines if not URL_RE.search(ln)]
    return "\n".join(kept).strip()


def with_url_line(url: str, notes: str) -> str:
    link = f"[Hub task]({url})"
    return f"{link}\n\n{notes}".rstrip() if notes else link


def clean_name(base: str) -> tuple[str, str, str]:
    """Hub-facing name without dtd decoration: '😈 1g: Do X [(link)](u)' ->
    ('Do X', '😈 1g: ', '[(link)](u)'). Prefix and links stay in Todoist and
    are re-attached by todo_content() on any write back."""
    prefix = DECOR_PREFIX_RE.match(base).group(1)
    rest = base[len(prefix):]
    links = " ".join(m.group(0).strip() for m in LINK_RE.finditer(rest))
    name = " ".join(LINK_RE.sub(" ", rest).split())
    return name, prefix, links


def todo_content(t: dict, name: str) -> str:
    """Todoist content for hub name `name`, keeping t's decoration and 分 tokens."""
    return " ".join(p for p in (t.get("prefix", "") + name, t.get("links", ""),
                                t.get("suffix", "")) if p).strip()


def todo_view(item: dict) -> dict:
    due = item.get("due") or {}
    base, suffix = split_name(item.get("content", ""))
    name, prefix, links = clean_name(base)
    return {
        "name": name,
        "prefix": prefix,
        "links": links,
        "suffix": suffix,
        "notes": strip_url_line(item.get("description", "")),
        "due": (due.get("date") or "")[:10] or None,
        "recurring": bool(due.get("is_recurring")),
        "open": not (item.get("checked") or item.get("is_deleted")),
        "deleted": bool(item.get("is_deleted")),
        "labels": list(item.get("labels") or []),
    }


def hub_view(task: dict) -> dict:
    return {
        "name": task.get("name") or "",
        "notes": (task.get("scope") or "").strip(),
        "due": (task.get("planned_end") or "")[:10] or None,
        "status": task.get("status") or "Evaluating",
        "assignee_id": task.get("assignee_id"),
    }


def person_labels(people: dict) -> dict:
    """label (lowercased) -> person key."""
    out = {}
    for key, p in people.items():
        for lab in p.get("labels", [key]):
            out[lab.lower()] = key
    return out


def is_candidate(view: dict) -> bool:
    """Labelled for the hub (m5x2 mirror or explicit hub) and not opted out."""
    labels = {l.lower() for l in view["labels"]}
    return OPTOUT_LABEL not in labels and bool(labels & {MIRROR_LABEL, SYNC_LABEL})


def is_noise(view: dict) -> bool:
    """dtd/agent clutter: 'Review draft:' cards and 😈 alert cards. 😈 1g goals
    are real work and do go to the hub."""
    if view["name"].lower().startswith("review draft:"):
        return True
    prefix = view.get("prefix", "")
    return "😈" in prefix and "1g:" not in prefix


def qualify(view: dict, people: dict) -> tuple[str | None, str | None]:
    """(person key, None) when the Todoist task should go to the hub, else
    (None, reason). reason None = not a hub task at all."""
    if not is_candidate(view) or not view["open"]:
        return None, None
    # Clutter is skipped silently (no 😈 comment on every recurring card).
    if view["recurring"] or is_noise(view):
        return None, None
    by_label = person_labels(people)
    hits = {by_label[l.lower()] for l in view["labels"] if l.lower() in by_label}
    if not hits:
        return JM_KEY, None
    if len(hits) > 1:
        names = ", ".join(sorted(people)) or "none configured"
        return None, f"has more than one person label ({names})"
    key = hits.pop()
    if not people[key].get("personnel_id"):
        return None, f"no hub personnel id for {key} yet (run hubsync.py people)"
    return key, None


# --- clients ----------------------------------------------------------------

class HubClient:
    def __init__(self, base_url: str, session: str | None = None,
                 token: str | None = None):
        self.base = base_url.rstrip("/")
        self.api = f"{self.base}/api/work-management"
        self.auth = ({"Authorization": f"Bearer {token}"} if token
                     else {"Cookie": f"session={session}"})

    def _req(self, method: str, path: str, body: dict | None = None, params=None):
        url = f"{self.api}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            **self.auth,
            # Cloudflare in front of the hub answers 1010 to urllib's default
            # "Python-urllib/3.x" signature (2026-12-09).
            "User-Agent": "m5x2-hubsync/1.0",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code == 401:
                raise HubAuthError(text)
            raise HubError(e.code, text)

    def list_tasks(self, **params) -> list[dict]:
        """Every task matching the filters, all statuses (the hub has no
        status filter). Pages until an empty page, a reached `total`, or a
        page of ids already seen (a server that ignores `page`)."""
        out: dict = {}
        page = 1
        while page <= 100:
            r = self._req("GET", "/tasks",
                          params={**params, "page": page, "page_size": 100})
            items = r.get("items", []) if isinstance(r, dict) else (r or [])
            fresh = [t for t in items if str(t["id"]) not in out]
            if not fresh:
                break
            out.update((str(t["id"]), t) for t in fresh)
            total = r.get("total") if isinstance(r, dict) else None
            if total is not None and len(out) >= total:
                break
            page += 1
        return list(out.values())

    def get_task(self, hub_id: str) -> dict | None:
        try:
            return self._req("GET", f"/tasks/{hub_id}")
        except HubError as e:
            if e.status in (403, 404):
                return None
            raise

    def create_task(self, body: dict) -> dict:
        return self._req("POST", "/tasks", body)

    def patch_task(self, hub_id: str, body: dict) -> dict:
        return self._req("PATCH", f"/tasks/{hub_id}", body)

    def priorities(self) -> list[dict]:
        return self._req("GET", "/priorities")

    def task_types(self) -> list[dict]:
        return self._req("GET", "/task-types")

    def personnel(self) -> list[dict]:
        return self._req("GET", "/options/personnel")


class TodoistClient:
    def __init__(self, token: str):
        self.token = token

    def _req(self, method: str, path: str, body: dict | None = None, form=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{TODOIST_API}{path}", data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Todoist {method} {path} -> {e.code}: "
                               f"{e.read().decode('utf-8', 'replace')[:300]}")

    def sync(self, sync_token: str) -> tuple[list[dict], str]:
        r = self._req("POST", "/sync", form={
            "sync_token": sync_token, "resource_types": json.dumps(["items"])})
        return r.get("items", []), r["sync_token"]

    def get(self, task_id: str) -> dict | None:
        try:
            return self._req("GET", f"/tasks/{task_id}")
        except RuntimeError as e:
            if "-> 404" in str(e):
                return None
            raise

    def create(self, **fields) -> dict:
        return self._req("POST", "/tasks", fields)

    def update(self, task_id: str, **fields) -> dict:
        return self._req("POST", f"/tasks/{task_id}", fields)

    def close(self, task_id: str) -> None:
        # Deliberately not lib.todoist.close_task: that records a first-party
        # close for JM Dash, and a hub completion is Ian's, not JM's.
        self._req("POST", f"/tasks/{task_id}/close")

    def reopen(self, task_id: str) -> None:
        self._req("POST", f"/tasks/{task_id}/reopen")

    def comment(self, task_id: str, text: str) -> None:
        self._req("POST", "/comments", {"task_id": task_id, "content": text})


# --- the sync ----------------------------------------------------------------

class Syncer:
    def __init__(self, hub, todo, state: dict, people: dict, cfg: dict,
                 save=lambda s: None, today: date | None = None):
        self.hub, self.todo, self.state = hub, todo, state
        self.people, self.cfg, self.save = people, cfg, save
        self.today = today or date.today()
        self.jm = cfg["jm_id"]
        self.maps: dict = state.setdefault("mappings", {})
        self.pending: dict = state.setdefault("pending", {})
        self.warned: dict = state.setdefault("warned", {})
        self.creating: dict = state.setdefault("creating", {})
        # Hub ids pulled back with @nohub: never re-adopted or re-imported.
        self.opted_out: dict = state.setdefault("opted_out", {})
        self.errors = 0

    # identity helpers
    def _hub_index(self) -> dict:
        return {m["hub_id"]: tid for tid, m in self.maps.items()}

    def _url(self, hub_id: str) -> str:
        return hub_url(self.cfg["base_url"], hub_id)

    def _person_key(self, personnel_id) -> str | None:
        for k, p in self.people.items():
            if p.get("personnel_id") and p["personnel_id"] == personnel_id:
                return k
        return None

    def _warn_once(self, tid: str, reason: str) -> None:
        if self.warned.get(tid) == reason:
            return
        try:
            self.todo.comment(tid, f"😈 hubsync skipped this task: {reason}.")
        except Exception as e:  # noqa: BLE001
            log(f"comment {tid} failed: {e}")
            return
        self.warned[tid] = reason

    # pass
    def run(self) -> None:
        self._pull_todoist()
        hub_tasks = self._pull_hub()
        self._opt_out(hub_tasks)
        self._create_hub_tasks(hub_tasks)
        self._create_todoist_tasks(hub_tasks)
        for tid in list(self.maps):
            m = self.maps[tid]
            try:
                task = hub_tasks.get(m["hub_id"])
                if task is None and m.get("snap") is None:
                    task = self.hub.get_task(m["hub_id"])  # adopted this pass
                if task is None:
                    continue
                self._reconcile(tid, m, task)
            except HubAuthError:
                raise
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                log(f"reconcile {tid} <-> {m['hub_id']} failed: {e}")
        self._prune()

    def _pull_todoist(self) -> None:
        token = self.state.get("sync_token") or "*"
        items, new_token = self.todo.sync(token)
        hub_idx = self._hub_index()
        for item in items:
            tid = str(item["id"])
            view = todo_view(item)
            if tid in self.maps:
                self.maps[tid]["todo"] = view
                continue
            hid = parse_hub_id(item.get("description", ""))
            if hid and hid in self.opted_out:
                continue   # pulled back with @nohub; never re-adopt
            if hid and hid not in hub_idx:
                # State was lost: adopt from the URL in the description.
                self.maps[tid] = {"hub_id": hid, "origin": "unknown", "todo": view,
                                  "snap": None}
                hub_idx[hid] = tid
                continue
            if hid:
                continue
            if is_candidate(view):
                self.pending[tid] = view
            else:
                self.pending.pop(tid, None)
        self.state["sync_token"] = new_token

    def _pull_hub(self) -> dict:
        tasks: dict = {}
        for key in ("assignee_id", "origin_id"):
            for t in self.hub.list_tasks(**{key: self.jm}):
                tasks[str(t["id"])] = t
        hub_idx = self._hub_index()
        # Mapped tasks outside both lists (reassigned away from JM's view).
        for hid, tid in hub_idx.items():
            m = self.maps[tid]
            if hid in tasks:
                continue
            if m.get("done_at") and not m["todo"]["open"]:
                continue  # finished on both sides; only a Todoist reopen wakes it
            t = self.hub.get_task(hid)
            if t is None:
                self._warn_once(tid, "the hub task is no longer visible to JM")
                continue
            tasks[hid] = t
        return tasks

    def _priority_id(self, todoist_priority: int) -> str:
        prios = self.cfg["priorities"]  # ascending value = most urgent first
        idx = min(max(4 - int(todoist_priority or 1), 0), len(prios) - 1)
        return prios[idx]

    def _find_orphan(self, intent: dict, hub_tasks: dict, claimed: set) -> str | None:
        """A hub task POSTed by an earlier pass that crashed before saving
        the mapping: same name and assignee as the intent, created by JM,
        not mapped or claimed. Any status: Ian may have closed it already."""
        for hid, t in hub_tasks.items():
            if hid in claimed:
                continue
            if t.get("origin_id") not in (None, self.jm):
                continue
            if t.get("name") == intent["name"] and t.get("assignee_id") == intent["assignee_id"]:
                return hid
        return None

    def _finish_create(self, tid: str, hid: str, view: dict, task: dict) -> None:
        """Steps after the POST: Assigned, hub URL + waiting into Todoist.
        Skipped for a closed adopted orphan; reconcile closes Todoist."""
        if task.get("status") in ("Evaluating", "Pending Assignment"):
            task = self.hub.patch_task(hid, {"status": "Assigned"})
        if task.get("status") in LOCKED:
            return
        labels = [l for l in view["labels"] if l != WAITING_LABEL]
        if task.get("assignee_id") != self.jm:
            labels.append(WAITING_LABEL)   # delegated only; JM's own stay visible in dtd
        self.todo.update(tid, description=with_url_line(self._url(hid), view["notes"]),
                         labels=labels)
        view = dict(view, labels=labels)
        self.maps[tid]["todo"] = view
        self.maps[tid]["snap"] = self._snap_from(hub_view(task), view)

    def _opt_out(self, hub_tasks: dict) -> None:
        """@nohub on a task JM shared: unlink it and cancel the hub copy.
        Order matters: strip the URL from Todoist first (else the next delta
        re-adopts it and a Cancelled status closes the Todoist task), then
        cancel, then unmap. Tasks someone else assigned to JM (origin hub)
        are left alone: @nohub must not cancel Ian's request."""
        for tid in list(self.maps):
            m = self.maps[tid]
            t = m.get("todo") or {}
            if OPTOUT_LABEL not in [l.lower() for l in t.get("labels", [])]:
                continue
            if m.get("origin") == "hub" or not t.get("open", True):
                continue
            hid = m["hub_id"]
            try:
                self.todo.update(tid, description=t.get("notes", ""))
                task = hub_tasks.get(hid) or self.hub.get_task(hid)
                if (task or {}).get("status") not in TERMINAL:
                    self.hub.patch_task(hid, {"status": "Cancelled"})
            except HubAuthError:
                raise
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                log(f"opt-out {tid} <-> {hid} failed (retried next pass): {e}")
                continue
            self.opted_out[hid] = time.time()
            del self.maps[tid]
            self.pending.pop(tid, None)
            self.save(self.state)
            log(f"opted out todoist {tid}: hub task {hid} cancelled and unlinked")

    def _create_hub_tasks(self, hub_tasks: dict) -> None:
        claimed = set(self._hub_index())
        for tid in [t for t in self.creating if t not in self.pending]:
            self.creating.pop(tid)
        posted = 0
        for tid, view in list(self.pending.items()):
            if tid in self.maps:
                self.pending.pop(tid)
                self.creating.pop(tid, None)
                continue
            person, reason = qualify(view, self.people)
            if person is None:
                if reason:
                    self._warn_once(tid, reason)   # fixable: stays pending
                else:
                    self.pending.pop(tid)          # not a hub task, or clutter
                    self.creating.pop(tid, None)
                continue
            if posted >= MAX_CREATES_PER_PASS:
                continue   # the rest wait for the next pass (backlog, 2 min apart)
            try:
                intent = self.creating.get(tid)
                hid = self._find_orphan(intent, hub_tasks, claimed) if intent else None
                if hid:
                    claimed.add(hid)
                    self.maps[tid] = {"hub_id": hid, "origin": "todoist", "todo": view,
                                      "snap": None}
                    self.pending.pop(tid)
                    self.creating.pop(tid)
                    self.save(self.state)
                    self._finish_create(tid, hid, view, hub_tasks[hid])
                    log(f"adopted orphan hub task {hid} for todoist {tid}")
                    continue
                item = self.todo.get(tid) or {}
                body = {
                    "task_type_id": self.cfg["task_type_id"],
                    "name": view["name"],
                    "assignee_id": (self.jm if person == JM_KEY
                                    else self.people[person]["personnel_id"]),
                    "priority_id": self._priority_id(item.get("priority", 1)),
                    "planned_end": view["due"],
                    "scope": view["notes"] or None,
                }
                # Intent before POST: a crash after the hub saved the task is
                # adopted next pass instead of POSTed twice.
                self.creating[tid] = {"name": body["name"],
                                      "assignee_id": body["assignee_id"]}
                self.save(self.state)
                posted += 1
                created = self.hub.create_task(body)
                hid = str(created["id"])
                claimed.add(hid)
                self.maps[tid] = {"hub_id": hid, "origin": "todoist", "todo": view,
                                  "snap": None}
                self.pending.pop(tid)
                self.creating.pop(tid)
                self.save(self.state)
                self._finish_create(tid, hid, view, created)
                log(f"created hub task {hid} for todoist {tid} ({person}): {view['name']}")
            except HubAuthError:
                raise
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                log(f"create hub task for {tid} failed: {e}")

    def _create_todoist_tasks(self, hub_tasks: dict) -> None:
        hub_idx = self._hub_index()
        for hid, t in hub_tasks.items():
            if hid in hub_idx or t.get("assignee_id") != self.jm or hid in self.opted_out:
                continue
            if t.get("status") not in OPEN_STATUSES:
                continue
            h = hub_view(t)
            try:
                item = self.todo.create(
                    content=h["name"], project_id=M5X2_PROJECT_ID,
                    labels=["m5x2", SYNC_LABEL],
                    description=with_url_line(self._url(hid), h["notes"]),
                    due_date=h["due"] or self.today.isoformat())
                tid = str(item["id"])
                view = todo_view(item)
                # A crash before this save is recovered by _pull_todoist:
                # the new task arrives in the next sync delta with the hub URL.
                self.maps[tid] = {"hub_id": hid, "origin": "hub", "todo": view,
                                  "snap": self._snap_from(h, view)}
                self.save(self.state)
                log(f"created todoist {tid} for hub task {hid}: {h['name']}")
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                log(f"create todoist task for hub {hid} failed: {e}")

    @staticmethod
    def _snap_from(h: dict, t: dict) -> dict:
        """Snapshot after a create/adopt: both sides agreed on the hub's
        values, except fields the Todoist side holds differently on adopt."""
        return {"name": h["name"], "notes": h["notes"], "due": h["due"],
                "status": h["status"], "open": h["status"] not in TERMINAL,
                "assignee_id": h["assignee_id"]}

    def _reconcile(self, tid: str, m: dict, task: dict) -> None:
        h = hub_view(task)
        t = m["todo"]
        if m.get("snap") is None:
            # Adopted mapping (lost state, 409): hub fields are the baseline,
            # status unknown and Todoist assumed open, so a terminal hub status
            # closes Todoist and a closed Todoist task completes the hub one.
            m["snap"] = dict(self._snap_from(h, t), status=None, open=True)
        s = m["snap"]

        # 1. status
        if h["status"] != s["status"] and h["status"] in TERMINAL:
            if t["open"]:
                self.todo.close(tid)
                if h["status"] != "Complete":
                    who = task.get("assignee_name") or "the assignee"
                    self.todo.comment(tid, f"😈 {h['status']} in hub by {who}; closed with 0 分.")
                t["open"] = False
            s.update(status=h["status"], open=False)
            m["done_at"] = time.time()
        elif t["open"] != s["open"]:
            if not t["open"]:
                new = "Cancelled" if t["deleted"] else "Complete"
                if h["status"] not in TERMINAL:
                    task = self.hub.patch_task(m["hub_id"], {"status": new})
                    h = hub_view(task)
                s.update(status=h["status"], open=False)
                m["done_at"] = time.time()
            else:
                if h["status"] in TERMINAL:
                    task = self.hub.patch_task(m["hub_id"], {"status": "Reopened"})
                    h = hub_view(task)
                s.update(status=h["status"], open=True)
                m.pop("done_at", None)
        elif h["status"] != s["status"]:
            if s["status"] in TERMINAL and h["status"] not in TERMINAL and not t["open"]:
                self.todo.reopen(tid)
                t["open"] = True
                m.pop("done_at", None)
            s.update(status=h["status"], open=t["open"])

        # 2. fields: never into a locked hub record or a closed Todoist task.
        if t["open"] and h["status"] not in LOCKED:
            hub_patch, todo_patch, synced = {}, {}, {}
            for f in FIELDS:
                tc, hc = t[f] != s[f], h[f] != s[f]
                if hc:
                    if t[f] != h[f]:
                        todo_patch[f] = h[f]
                    synced[f] = h[f]
                elif tc:
                    hub_patch[f] = t[f]
                    synced[f] = t[f]
            if hub_patch:
                body = {{"name": "name", "notes": "scope", "due": "planned_end"}[k]: v
                        for k, v in hub_patch.items()}
                self.hub.patch_task(m["hub_id"], body)
            if todo_patch:
                upd = {}
                if "name" in todo_patch:
                    upd["content"] = todo_content(t, todo_patch["name"])
                if "notes" in todo_patch:
                    upd["description"] = with_url_line(self._url(m["hub_id"]),
                                                       todo_patch["notes"])
                if "due" in todo_patch:
                    upd["due_date"] = todo_patch["due"] or None
                    if not todo_patch["due"]:
                        upd = {k: v for k, v in upd.items() if k != "due_date"}
                        upd["due_string"] = "no date"
                self.todo.update(tid, **upd)
                t.update(todo_patch)
            # Only after both writes landed: a failure leaves snap as it was,
            # so the same diff is retried next pass.
            s.update(synced)

        # 3. assignee: swap the person label.
        if h["assignee_id"] != s["assignee_id"]:
            by_label = person_labels(self.people)
            labels = [l for l in t["labels"] if l.lower() not in by_label]
            key = self._person_key(h["assignee_id"])
            if key:
                labels.append(self.people[key].get("labels", [key])[0])
            if h["assignee_id"] == self.jm:
                labels = [l for l in labels if l != WAITING_LABEL]
            if labels != t["labels"]:
                self.todo.update(tid, labels=labels)
                t["labels"] = labels
            s["assignee_id"] = h["assignee_id"]

    def _prune(self) -> None:
        cutoff = time.time() - KEEP_DONE_DAYS * 86400
        for tid in [k for k, m in self.maps.items()
                    if m.get("done_at") and m["done_at"] < cutoff]:
            del self.maps[tid]


# --- entry -------------------------------------------------------------------

def load_env(path: Path = ENV_PATH) -> dict | None:
    if not path.exists():
        return None
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    os.replace(tmp, STATE_PATH)


def raise_auth_card(state: dict, detail: str) -> None:
    if state.get("auth_alert_id"):
        return
    sys.path.insert(0, str(HERE.parents[1] / "lib"))
    import todoist  # lib/todoist.py

    t = todoist.create_task(
        "😈 hubsync: hub sign-in failed, run hublogin --interactive on Ix (10) [20]",
        labels=["i447"], due_string="today",
        description=f"hubsync on Ix could not get a hub session: {detail[:200]}\n"
                    f"Fix: on Ix, python3 ~/i446-monorepo/tools/hubsync/hublogin.py --interactive "
                    f"and sign in with Google in the window it opens. "
                    f"Screenshot: /tmp/hublogin-fail.png. Log: /tmp/hubsync.log")
    state["auth_alert_id"] = str(t["id"])


LOGIN_BACKOFF = 6 * 3600
HUBLOGIN_LOCKED = 75   # hublogin.LOCKED: another hublogin holds the profile
AUTOLOGIN_FLAG = Path.home() / ".config/hubsync/autologin"


def refresh_login(state: dict) -> bool:
    """Run hublogin.py (headless Chrome) at most once per LOGIN_BACKOFF after
    a failure. True when HUB_SESSION was refreshed."""
    if not AUTOLOGIN_FLAG.exists():
        return False   # JM opts in: touch ~/.config/hubsync/autologin
    last = state.get("login_failed_at") or 0
    if time.time() - last < LOGIN_BACKOFF:
        return False
    import subprocess

    try:
        r = subprocess.run([sys.executable, str(HERE / "hublogin.py")],
                           capture_output=True, text=True, timeout=180)
        rc, err = r.returncode, r.stderr.strip()
    except subprocess.TimeoutExpired:
        rc, err = 1, "hublogin timed out after 180s"
    if rc == 0:
        state.pop("login_failed_at", None)
        log("hub session refreshed by hublogin")
        return True
    if rc == HUBLOGIN_LOCKED:
        # JM is signing in with `hublogin.py --interactive`: skip, no backoff, no card.
        log("hublogin: profile busy (interactive sign-in?), skipping this pass")
        return False
    state["login_failed_at"] = time.time()
    log(f"hublogin failed: {err[-300:]}")
    raise_auth_card(state, err[-200:])
    return False


def whoami(env: dict) -> dict:
    """/api/auth/me (not node-scoped): JM's personnel id and fleet_path."""
    hub = HubClient("https://hub.m5x2.com", session=env.get("HUB_SESSION"),
                    token=env.get("HUB_TOKEN"))
    hub.api = "https://hub.m5x2.com/api/auth"
    return hub._req("GET", "/me") or {}


def resolve_identity(env: dict, state: dict) -> dict:
    ident = state.get("identity") or {}
    if env.get("HUB_JM_PERSONNEL_ID"):
        ident["jm_id"] = env["HUB_JM_PERSONNEL_ID"]
    if env.get("HUB_BASE_URL"):
        ident["base_url"] = env["HUB_BASE_URL"]
    if not ident.get("jm_id") or not ident.get("base_url"):
        me = whoami(env)
        log(f"auth/me keys: {sorted(me)}")
        pid = me.get("personnel_id") or me.get("personnelId") or me.get("id")
        # Tasks live at the fleet root: JM's fleet_path is m5x2/r203, and a task
        # POSTed there is listed and readable only under /m5x2 (404 under
        # /m5x2/r203; found live 2026-12-09).
        fleet = (me.get("fleet_path") or "m5x2").strip("/").split("/")[0]
        ident.setdefault("jm_id", str(pid) if pid else None)
        ident.setdefault("base_url", f"https://hub.m5x2.com/{fleet}")
        if not ident["jm_id"]:
            raise RuntimeError("auth/me returned no personnel id; set HUB_JM_PERSONNEL_ID")
    state["identity"] = ident
    return ident


def bootstrap_cfg(hub: HubClient, ident: dict, env: dict, state: dict) -> dict:
    cache = state.get("cfg") or {}
    if not cache.get("priorities") or not cache.get("task_type_id"):
        prios = [str(p["id"]) for p in hub.priorities()][:4]
        types = hub.task_types()
        wanted = env.get("HUB_TASK_TYPE_ID")
        tt = wanted or next((str(t["id"]) for t in types
                             if t["name"].strip().lower() == "general"),
                            str(types[0]["id"]))
        cache = {"priorities": prios, "task_type_id": tt}
        state["cfg"] = cache
    return {**cache, "jm_id": ident["jm_id"], "base_url": ident["base_url"]}


def fill_people(hub: HubClient) -> None:
    people = load_json(PEOPLE_PATH, {})
    opts = hub.personnel()
    for key, p in people.items():
        want = p.get("match", key).lower()
        hits = [o for o in opts if want in json.dumps(o).lower()]
        if len(hits) == 1:
            p["personnel_id"] = str(hits[0]["id"])
            log(f"people: {key} -> {hits[0].get('name') or hits[0]['id']}")
        else:
            log(f"people: {key}: {len(hits)} matches for {want!r}, left as is")
    PEOPLE_PATH.write_text(json.dumps(people, indent=2, ensure_ascii=False) + "\n")


def run_pass(env: dict, state: dict, argv: list[str]) -> None:
    ident = resolve_identity(env, state)
    hub = HubClient(ident["base_url"], session=env.get("HUB_SESSION"),
                    token=env.get("HUB_TOKEN"))
    people = load_json(PEOPLE_PATH, {})
    if argv[:1] == ["people"] or any(not p.get("personnel_id") for p in people.values()):
        fill_people(hub)
        if argv[:1] == ["people"]:
            return
    todo = TodoistClient(TODOIST_TOKEN_FILE.read_text().strip())
    cfg = bootstrap_cfg(hub, ident, env, state)
    Syncer(hub, todo, state, load_json(PEOPLE_PATH, {}), cfg, save=save_state).run()


def main(argv: list[str]) -> int:
    state = load_json(STATE_PATH, {})
    try:
        env = load_env() or {}
        if not (env.get("HUB_SESSION") or env.get("HUB_TOKEN")):
            if not refresh_login(state):
                return 0
            env = load_env() or {}
        try:
            run_pass(env, state, argv)
        except HubAuthError as e:
            log(f"hub 401: {e}")
            if env.get("HUB_TOKEN"):
                raise_auth_card(state, str(e))   # tokens can't self-renew
                return 0
            if not refresh_login(state):          # carded inside on failure
                return 0
            run_pass(load_env() or {}, state, argv)
        state.pop("auth_alert_id", None)
    except HubAuthError as e:
        log(f"hub 401 after fresh login: {e}")
        raise_auth_card(state, str(e))
    finally:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
