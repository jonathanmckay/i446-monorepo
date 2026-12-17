#!/usr/bin/env python3
"""d359-google-sync.py — daily two-way sync between d359 vault profiles and
Google Contacts (People API), one leg per Google account. The Google half of
d359-contacts-sync.py, which does the same against macOS Contacts; both legs
share its decide() so the rules cannot drift:

  - first time a profile and a contact are linked: fill blanks only; a
    mismatch is a review item and neither side is touched;
  - afterwards a 3-way diff against the last-synced snapshot;
  - a value removed on one side is restored from the other, never propagated;
  - nothing is ever deleted.

One exception to the shared rules: an account in AUTHORITY is the source of
truth (JM 2026-12-17: "jbm gmail should be the source of truth ... d359 and
jbm google should be synced"). Where the shared rule would stop and ask (a
first-link mismatch, or both sides changed), Google's value is written to
d359 instead.

Synced fields: phone, email, work_email. home_address is not (Google's
address shape cannot round-trip the vault's).

A profile is linked to a contact in the state file, not in frontmatter:
~/.local/state/jm/d359-google-sync/<account>/state.json. Losing it is safe;
the next run relinks by phone, email or full name and starts fill-only.

With --create, unlinked profiles that have a phone or an email are created
in Google under the contact group "d359", so the whole set can be found or
removed in one step. Without it they are only counted: making a hundred
contacts in someone's address book is not a default.

Default is a dry run. Usage:
    d359-google-sync.py [--apply [--create]] [--account NAME] [--person SLUG]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "d359_contacts_sync", Path(__file__).with_name("d359-contacts-sync.py"))
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)

SECRETS = Path.home() / "files/i447/secrets/google-contacts"
# name -> file holding client_id, client_secret, refresh_token, token_uri,
# written by the one-time sign-in (d359-google-login.py). Only the personal
# Gmail is synced: the m5c7 Workspace account ran once on 2026-12-17 and JM
# dropped it the same day ("I don't need m5x2 to be synced"). Another account
# is one more entry here plus its own sign-in.
ACCOUNTS = {
    "gmail": SECRETS / "token-gmail.json",
}
AUTHORITY = {"gmail"}       # accounts whose value wins a mismatch or a conflict
STATE_ROOT = Path.home() / ".local/state/jm/d359-google-sync"
API = "https://people.googleapis.com/v1/"
FIELDS = ["phone", "email", "work_email"]
PERSON_FIELDS = "names,emailAddresses,phoneNumbers,metadata"
GROUP_NAME = "d359"
MAX_CREATES = 150
MAX_REGISTRY_ROWS = 25
WRITE_GAP_S = 0.75          # People API write quota is about 90 a minute
# slot -> (person list field, the type a new entry gets)
SLOTS = {"phone": ("phoneNumbers", "mobile"), "email": ("emailAddresses", "home"),
         "work_email": ("emailAddresses", "work")}


# --- People API ---

class Api:
    """One account's People API session. `send` is the only network call."""

    def __init__(self, cred_file: Path):
        self.cred = json.loads(cred_file.read_text())
        self.token = None
        self.last_write = 0.0

    def _refresh(self):
        data = urllib.parse.urlencode({
            "client_id": self.cred["client_id"], "client_secret": self.cred["client_secret"],
            "refresh_token": self.cred["refresh_token"], "grant_type": "refresh_token"}).encode()
        req = urllib.request.Request(self.cred.get("token_uri") or "https://oauth2.googleapis.com/token", data=data)
        self.token = json.load(urllib.request.urlopen(req, timeout=30))["access_token"]

    def send(self, method: str, path: str, query: dict | None = None, body: dict | None = None):
        if self.token is None:
            self._refresh()
        if method != "GET":                      # mutations: one at a time, spaced
            wait = WRITE_GAP_S - (time.time() - self.last_write)
            if wait > 0:
                time.sleep(wait)
        url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        for attempt in range(4):
            req = urllib.request.Request(
                url, method=method, data=json.dumps(body).encode() if body is not None else None,
                headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    out = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 503) and attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise RuntimeError(f"{method} {path}: HTTP {e.code} {e.read()[:300].decode(errors='replace')}")
        if method != "GET":
            self.last_write = time.time()
        return out

    def connections(self) -> list:
        people, page = [], None
        while True:
            q = {"personFields": PERSON_FIELDS, "pageSize": 1000, "sources": "READ_SOURCE_TYPE_CONTACT"}
            if page:
                q["pageToken"] = page
            r = self.send("GET", "people/me/connections", q)
            people += r.get("connections", [])
            page = r.get("nextPageToken")
            if not page:
                return people

    def group(self, create: bool) -> str | None:
        """resourceName of the "d359" contact group, made when missing."""
        for g in self.send("GET", "contactGroups", {"pageSize": 1000}).get("contactGroups", []):
            if g.get("name") == GROUP_NAME and g.get("groupType") == "USER_CONTACT_GROUP":
                return g["resourceName"]
        if not create:
            return None
        return self.send("POST", "contactGroups", body={"contactGroup": {"name": GROUP_NAME}})["resourceName"]


# --- a Google person as the flat d359 slots ---

def own(person: dict, field: str) -> list:
    """The entries of a list field that belong to the contact itself. Profile
    and directory entries are read-only and, echoed back in an update, would
    be copied into the contact."""
    return [x for x in person.get(field, [])
            if (x.get("metadata", {}).get("source", {}).get("type") or "CONTACT") == "CONTACT" and x.get("value")]


def slot_index(person: dict, slot: str):
    """Index within own(person, list field) of the entry a slot reads, or None."""
    field, _ = SLOTS[slot]
    items = own(person, field)
    if slot == "phone":
        return next((i for i, x in enumerate(items) if x.get("type") == "mobile"), 0 if items else None)
    if slot == "work_email":
        return next((i for i, x in enumerate(items) if x.get("type") == "work"), None)
    return next((i for i, x in enumerate(items) if x.get("type") != "work"), None)


def google_values(person: dict) -> dict:
    out = {}
    for slot, (field, _) in SLOTS.items():
        i = slot_index(person, slot)
        item = own(person, field)[i] if i is not None else None
        # a phone reads as Google's E.164 form when it has one ("415-867-8790" -> "+14158678790")
        out[slot] = (item.get("canonicalForm") or item["value"]) if item else None
    return out


def has_value(person: dict, slot: str, value) -> bool:
    """True when the contact already holds `value` under any label."""
    key = cs.field_key(slot, value)
    return bool(key) and any(cs.field_key(slot, x["value"]) == key for x in own(person, SLOTS[slot][0]))


def person_name(person: dict) -> str:
    n = next((x for x in person.get("names", [])
              if (x.get("metadata", {}).get("source", {}).get("type") or "CONTACT") == "CONTACT"), None)
    if not n:
        return ""
    return n.get("displayName") or f"{n.get('givenName', '')} {n.get('familyName', '')}".strip()


def update_body(person: dict, fills: dict) -> tuple[dict, str]:
    """(request body, updatePersonFields) for d359 -> Google fills on one
    contact: each touched list is sent whole (the API replaces it), with the
    slot's entry replaced, or appended when the slot is empty."""
    body = {"etag": person["etag"],
            "metadata": {"sources": [s for s in person.get("metadata", {}).get("sources", [])
                                     if s.get("type") == "CONTACT"]}}
    for slot, value in fills.items():
        field, new_type = SLOTS[slot]
        if field not in body:
            body[field] = [{k: v for k, v in x.items() if k in ("value", "type", "displayName")}
                           for x in own(person, field)]
        i = slot_index(person, slot)
        if i is None or i >= len(body[field]):
            body[field].append({"value": value, "type": new_type})
        else:
            body[field][i]["value"] = value
    return body, ",".join(sorted(k for k in body if k not in ("etag", "metadata")))


def create_body(profile: dict, group: str | None) -> dict:
    given, family = cs.contact_name(profile["title"])
    ch = profile["channels"]
    person = {"names": [{"givenName": given, "familyName": family}]}
    if ch.get("phone"):
        person["phoneNumbers"] = [{"value": ch["phone"], "type": "mobile"}]
    emails, seen = [], set()
    for slot, kind in (("email", "home"), ("work_email", "work")):
        key = cs.field_key(slot, ch.get(slot))
        if key and key not in seen:
            seen.add(key)
            emails.append({"value": ch[slot], "type": kind})
    if emails:
        person["emailAddresses"] = emails
    groups = ["contactGroups/myContacts"] + ([group] if group else [])
    person["memberships"] = [{"contactGroupMembership": {"contactGroupResourceName": g}} for g in groups]
    return person


# --- state ---

def load_state(account: str) -> dict:
    f = STATE_ROOT / account / "state.json"
    return json.loads(f.read_text()) if f.is_file() else {"schema": 1, "people": {}}


def save_state(account: str, state: dict) -> None:
    d = STATE_ROOT / account
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False))


# --- one account ---

def match(profile, by_phone, by_email, by_name, claimed):
    """(resourceName, "") on a unique unclaimed match by phone, then email,
    then full name; (None, "ambiguous") when a key hits several."""
    ch = profile["channels"]
    keys = [(by_phone, cs.normalize_phone(ch.get("phone"))),
            (by_email, (ch.get("email") or "").strip().lower() or None),
            (by_email, (ch.get("work_email") or "").strip().lower() or None)]
    if " " in profile["norm_name"]:              # a lone first name is not a person
        keys.append((by_name, profile["norm_name"]))
    for index, k in keys:
        if not k:
            continue
        ids = [i for i in index.get(k, []) if i not in claimed]
        if len(ids) == 1:
            return ids[0], ""
        if len(ids) > 1:
            return None, "ambiguous"
    return None, ""


def sync_account(account: str, api, profiles: list, apply_changes: bool, scoped: bool,
                 create: bool = False, authority: bool = False) -> int:
    """Sync every profile against one account. Returns d359 files changed."""
    people = api.connections()
    by_id = {p["resourceName"]: p for p in people}
    by_phone, by_email, by_name = {}, {}, {}
    for p in people:
        rid = p["resourceName"]
        for x in own(p, "phoneNumbers"):
            k = cs.normalize_phone(x["value"])
            if k and rid not in by_phone.setdefault(k, []):
                by_phone[k].append(rid)
        for x in own(p, "emailAddresses"):
            k = x["value"].strip().lower()
            if k and rid not in by_email.setdefault(k, []):
                by_email[k].append(rid)
        n = cs.normalize_name(person_name(p))
        if n:
            by_name.setdefault(n, []).append(rid)

    state = load_state(account)
    claimed: set[str] = set()
    review, conflicts, overruled = [], [], []
    to_d359: dict = {}              # slug -> (profile, {field: value})
    to_google: dict = {}            # resourceName -> (profile, {field: value})
    creates, create_keys = [], set()
    linked = newly = relinked = ambiguous = no_match = 0

    for p in profiles:
        entry = state["people"].get(p["slug"]) or {}
        rid = entry.get("id")
        stale = bool(rid) and (rid not in by_id or rid in claimed)
        if stale or not rid:
            rid, why = match(p, by_phone, by_email, by_name, claimed)
            if why == "ambiguous":
                ambiguous += 1
                review.append(f"- **{p['title']}** (`{p['slug']}`): AMBIGUOUS — several Google contacts match by phone/email/name")
                continue
            if rid is None:
                no_match += 1
                ch = p["channels"]
                ph = ch.get("phone")
                if ph and re.match(r"^\+0", ph.strip()):
                    review.append(f"- **{p['title']}** (`{p['slug']}`): phone `{ph}` has a + then 0 (national prefix kept); fix it to create the contact")
                    continue
                keys = {k for k in (cs.field_key(f, ch.get(f)) for f in FIELDS) if k}
                k_phone = cs.normalize_phone(ph)
                if k_phone and len(k_phone) < 7:
                    keys.discard(k_phone)
                if keys and not (keys & create_keys) and p["norm_name"] not in create_keys:
                    create_keys |= keys | {p["norm_name"]}
                    creates.append(p)
                continue
            entry = {"id": rid, "last_synced": {}}      # a new link starts fill-only
            relinked += stale
            newly += not stale
        claimed.add(rid)
        linked += 1
        person = by_id[rid]
        g_vals = google_values(person)
        snap = entry.get("last_synced") or {}
        resolved = dict(snap)
        for field in FIELDS:
            d_val = p["channels"].get(field) or None
            g_val = g_vals[field]
            # a d359 value the contact already holds under another label is in sync
            if d_val and has_value(person, field, d_val):
                g_val = d_val
            op, val, baseline = cs.decide(field, g_val, d_val, snap)
            if authority and op in ("review", "conflict") and g_val:
                overruled.append(f"- **{p['title']}** (`{p['slug']}`): `{field}` d359=`{d_val}` replaced by Google=`{g_val}`")
                op, val, baseline = "to_d359", g_val, g_val
            if op == "to_d359":
                to_d359.setdefault(p["slug"], (p, {}))[1][field] = val
            elif op == "to_contact":
                to_google.setdefault(rid, (p, {}))[1][field] = val
            elif op == "review":
                review.append(f"- **{p['title']}** (`{p['slug']}`): pre-existing mismatch on `{field}` — d359=`{d_val}` vs Google=`{g_val}` (first sync, not auto-resolving)")
            elif op == "conflict":
                conflicts.append(f"- **{p['title']}** (`{p['slug']}`): `{field}` — snapshot={snap.get(field)!r} google={g_val!r} d359={d_val!r}")
            if baseline is cs.OMIT:
                resolved.pop(field, None)
            else:
                resolved[field] = baseline
        state["people"][p["slug"]] = {"id": rid, "last_synced": resolved}

    unlinked = [p for p in people if p["resourceName"] not in claimed and own(p, "emailAddresses")]

    print(f"\n=== Google ({account}) ===")
    print(f"d359 profiles: {len(profiles)} | Google contacts: {len(people)}")
    print(f"linked: {linked} (newly linked this run: {newly}, relinked: {relinked})")
    print(f"creates -> Google: {len(creates)} queued, cap {MAX_CREATES}" + ("" if create else " (off: pass --create)"))
    print(f"unlinked d359 profiles: no-Google-match={no_match}, ambiguous={ambiguous}")
    print(f"unlinked Google contacts with an email (candidates for registry): {len(unlinked)}")
    print(f"fills -> d359: {sum(len(u) for _, u in to_d359.values())}")
    print(f"fills -> Google: {sum(len(u) for _, u in to_google.values())}")
    print(f"conflicts (not auto-resolved): {len(conflicts)}")
    print(f"review items: {len(review)}")
    print(f"mode: {'APPLY' if apply_changes else 'DRY-RUN (nothing written)'}")
    for title, rows in (("review items", review), ("conflicts", conflicts),
                        ("d359 values replaced by Google's (source of truth)", overruled)):
        if rows:
            print(f"\n--- {title} ---")
            for line in rows[:30]:
                print(" ", line)
    if to_d359:
        print("\n--- fills -> d359 (sample) ---")
        for slug, (_, u) in list(to_d359.items())[:20]:
            print(f"  {slug}: " + ", ".join(f"{k} = {v!r}" for k, v in u.items()))
    if to_google:
        print("\n--- fills -> Google (sample) ---")
        for rid, (p, u) in list(to_google.items())[:20]:
            print(f"  {p['slug']} -> {person_name(by_id[rid])}: " + ", ".join(f"{k} = {v!r}" for k, v in u.items()))
    if creates:
        print("\n--- creates -> Google (sample) ---")
        for p in creates[:20]:
            print(f"  {p['slug']} -> {' '.join(cs.contact_name(p['title'])).strip()}")
    if not apply_changes:
        return 0

    # d359 first: a vault write cannot fail half-way through a batch
    for slug, (p, updates) in to_d359.items():
        fm, body, _ = cs.split_frontmatter(p["path"].read_text(encoding="utf-8"))
        cs.patch_channel_fields(fm, updates)
        p["path"].write_text("---\n" + "\n".join(fm) + "\n---\n" + body, encoding="utf-8")

    # A failed Google write keeps its fields out of the snapshot, so the next
    # run sees them as it did this time instead of as "Google changed".
    failed = 0
    for rid, (p, updates) in to_google.items():
        body, mask = update_body(by_id[rid], updates)
        try:
            api.send("PATCH", f"{rid}:updateContact", {"updatePersonFields": mask}, body)
        except RuntimeError as e:
            failed += 1
            review.append(f"- **{p['title']}** (`{p['slug']}`): Google update failed: {e}")
            for field in updates:
                state["people"][p["slug"]]["last_synced"].pop(field, None)

    made = 0
    if creates and create:
        group = api.group(create=True)
        for p in creates[:MAX_CREATES]:
            try:
                res = api.send("POST", "people:createContact", {"personFields": "names,metadata"},
                               create_body(p, group))
            except RuntimeError as e:
                failed += 1
                review.append(f"- **{p['title']}** (`{p['slug']}`): Google create failed: {e}")
                continue
            made += 1
            ch = p["channels"]
            state["people"][p["slug"]] = {"id": res["resourceName"], "last_synced": {
                f: ch.get(f) for f in FIELDS if ch.get(f)}}
            save_state(account, state)          # a crash now cannot orphan what was just made
        print(f"\ncreated {made}/{len(creates[:MAX_CREATES])} Google contacts"
              + (f" ({len(creates) - MAX_CREATES} more next run)" if len(creates) > MAX_CREATES else ""))

    if unlinked and cs.REGISTRY.is_file() and not scoped:
        reg = cs.REGISTRY.read_text(encoding="utf-8")
        rows = []
        for person in unlinked:
            name = person_name(person)
            if not name or name in reg or any(name == r[1] for r in rows):
                continue
            v = google_values(person)
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            rows.append((f"| {slug} | {name} |  | {v['email'] or ''} | {v['work_email'] or ''} | {v['phone'] or ''} |  | google-contacts-sync |  |", name))
        if len(rows) > MAX_REGISTRY_ROWS:
            print(f"\nregistry: {len(rows)} candidates, adding the first {MAX_REGISTRY_ROWS} this run")
            rows = rows[:MAX_REGISTRY_ROWS]
        if rows:
            cs.REGISTRY.write_text(reg.rstrip() + "\n" + "\n".join(r[0] for r in rows) + "\n", encoding="utf-8")
            print(f"\nregistry: added {len(rows)} new rows")

    d = STATE_ROOT / account
    d.mkdir(parents=True, exist_ok=True)
    (d / "needs-review.md").write_text(f"# d359 Google Contacts Sync ({account}) — Needs Review\n\n" + "\n".join(review) + "\n")
    if overruled:               # a running record: what d359 held before Google's value replaced it
        with (d / "overruled.md").open("a") as f:
            f.write(f"\n## {time.strftime('%Y-%m-%d %H:%M')}\n\n" + "\n".join(overruled) + "\n")
    (d / "conflicts.md").write_text(f"# d359 Google Contacts Sync ({account}) — Conflicts\n\n" + "\n".join(conflicts) + "\n")
    save_state(account, state)
    print(f"\nstate saved to {d / 'state.json'}")
    if failed:
        raise RuntimeError(f"{failed} Google write(s) failed; see {d / 'needs-review.md'}")
    return len(to_d359)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--create", action="store_true", help="also create Google contacts for unlinked profiles")
    ap.add_argument("--account", action="append", choices=sorted(ACCOUNTS), help="default: every account that has a login")
    ap.add_argument("--person", action="append", default=[], metavar="SLUG")
    args = ap.parse_args()
    if args.apply and not cs.on_sync_host():
        # two Macs with a state file each would both create the missing contacts
        print(f"not the sync host ({', '.join(sorted(cs.SYNC_HOSTS))}): nothing written here; drop --apply for a dry run")
        return 0
    status = 0
    for account in args.account or list(ACCOUNTS):
        cred = ACCOUNTS[account]
        if not cred.is_file():
            print(f"\n=== Google ({account}) ===\nno login at {cred}; skipped")
            continue
        # profiles are re-read per account: the previous one may have filled some
        profiles = cs.load_d359_profiles()
        if args.person:
            missing = set(args.person) - {p["slug"] for p in profiles}
            if missing:
                ap.error(f"Unknown profile(s): {', '.join(sorted(missing))}")
            profiles = [p for p in profiles if p["slug"] in set(args.person)]
        try:
            sync_account(account, Api(cred), profiles, args.apply, bool(args.person), args.create,
                         account in AUTHORITY)
        except Exception as e:  # noqa: BLE001  one account failing must not stop the next
            print(f"✗ Google ({account}) failed: {e}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
