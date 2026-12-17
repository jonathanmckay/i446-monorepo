#!/usr/bin/env python3
"""d359-contacts-sync.py — weekly two-way sync between d359 vault profiles and
macOS Contacts, via the contacts-bridge Swift binary (the only thing holding
the TCC grant; this script never touches CNContactStore directly).

Default is --dry-run: report planned changes, write nothing. Pass --apply to
actually write. First run for any given contact is fill-blanks-only (no
diff-based conflict detection possible without a prior snapshot) — see the
design notes in the accompanying conversation for why naive mtime-based
last-write-wins was rejected.

Usage:
    python3 d359-contacts-sync.py [--apply] [--person SLUG] [--field FIELD]
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import unicodedata
from pathlib import Path

VAULT = Path.home() / "vault"
D359_DIR = VAULT / "d359"
REGISTRY = D359_DIR / "contacts-registry.md"
BRIDGE = Path.home() / "i446-monorepo/tools/d359/contacts-bridge"
STATE_DIR = Path.home() / ".local/state/jm/d359-apple-sync"
STATE_FILE = STATE_DIR / "state.json"
CONFLICTS_FILE = STATE_DIR / "conflicts.md"
REVIEW_FILE = STATE_DIR / "needs-review.md"

FIELDS = ["phone", "email", "work_email", "home_address"]
ADDRESS_FIELDS = (
    "street", "city", "state", "postalCode", "country", "isoCountryCode",
    "subAdministrativeArea", "subLocality",
)
# Creating Apple contacts (2026-12-10, JM: d359 people should be in iPhone
# Contacts automatically). Profiles with a phone or home address are created; at most
# MAX_CREATES a run; and only when the Apple-side count has not moved since
# the previous run, so a device still uploading its own cards to iCloud can't
# race us into duplicates.
MAX_CREATES = 150
MAX_REGISTRY_ROWS = 25
# The one Mac that writes. This script, the vault and the Google login are all
# mirrored to every Mac, so a second Mac's launchd job ran the same sync a few
# hours later: Contacts ids are per device, so it rewrote apple_contact_id on
# ~64 profiles each morning, Ix wrote them back at 03:50, and with the state
# keyed by id those contacts never got past their first, fill-only sync
# (2026-12-14..16, found 2026-12-17). iCloud already carries the cards to the
# other Macs. A dry run is allowed anywhere. None = no check (tests).
SYNC_HOSTS = {"ix"}


def on_sync_host() -> bool:
    return SYNC_HOSTS is None or socket.gethostname().split(".")[0].lower() in SYNC_HOSTS

# --- frontmatter helpers (text-level, matches the pattern used elsewhere in this vault's tooling) ---

def split_frontmatter(text: str):
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[4:end].split("\n"), text[end + 5:], True
    return [], text, False


def parse_channels_block(fm_lines: list[str]) -> dict:
    """Very small indented-YAML reader for just the channels: sub-block."""
    out = {}
    in_block = False
    for ln in fm_lines:
        if re.match(r"^channels\s*:\s*$", ln):
            in_block = True
            continue
        if in_block:
            m = re.match(r"^\s+([a-z_]+)\s*:\s*(.*)$", ln)
            if m:
                raw = m.group(2).strip()
                q = re.match(r'^(["\'])(.*?)\1', raw)
                # A quoted value ends at its closing quote; an unquoted one at
                # " #": the template's inline-comment style
                # (`phone: "+1650..."   # LinkedIn, 2026-12-01`) must not
                # leak into the value (2026-12-10).
                val = q.group(2).strip() if q else re.sub(r"\s+#.*$", "", raw).strip()
                # Guard against literal placeholder text ("None"/"null"/"n/a")
                # ending up in a frontmatter value (e.g. from a bad manual
                # edit or an earlier bug) and being treated as real contact
                # data — this exact bug got a duplicate "None" email appended
                # to a live Apple Contacts record on every sync run until
                # caught on 2026-07-30.
                if val.lower() in ("none", "null", "n/a", "nil", ""):
                    continue
                out[m.group(1)] = val
                continue
            if ln.strip() == "" or re.match(r"^\S", ln):
                in_block = False
    return out


def fm_get(fm_lines, key):
    pat = re.compile(rf"^{re.escape(key)}\s*:\s*(.*)$")
    for ln in fm_lines:
        m = pat.match(ln)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return None


def parse_home_address(fm_lines):
    """Read the top-level home_address mapping; JSON quotes preserve newlines."""
    address = {}
    in_block = False
    for line in fm_lines:
        if line == "home_address:":
            in_block = True
            continue
        if not in_block:
            continue
        if line and not line[0].isspace():
            break
        match = re.fullmatch(r"  ([A-Za-z]+):\s*(.*)", line)
        if match and match[1] in ADDRESS_FIELDS:
            raw = match[2].strip()
            if raw.startswith('"'):
                value = json.loads(raw)
            else:
                value = raw.strip("'")
            if not isinstance(value, str):
                raise ValueError(f"home_address.{match[1]} must be a string")
            if value:
                address[match[1]] = value
        elif line.strip():
            raise ValueError(f"Unsupported home_address entry: {line}")
    return address or None


def patch_home_address(fm, address):
    start = next((i for i, line in enumerate(fm) if line == "home_address:"), len(fm))
    end = start + 1
    while end < len(fm) and (not fm[end].strip() or fm[end][0].isspace()):
        end += 1
    replacement = []
    if address:
        replacement = ["home_address:"] + [
            f"  {field}: {json.dumps(address[field], ensure_ascii=False)}"
            for field in ADDRESS_FIELDS if address.get(field)
        ]
    fm[start:end] = replacement


def field_key(field, value):
    if not value:
        return None
    if field == "phone":
        return normalize_phone(value)
    if field == "home_address":
        return tuple((key, re.sub(r"\s+", " ", value.get(key, "")).strip().casefold())
                     for key in ADDRESS_FIELDS)
    return value.strip().lower()


OMIT = object()   # decide(): leave this field out of the snapshot


def decide(field, c_val, d_val, snap):
    """What one field needs, given the contact side (Apple or Google), the
    d359 side and that pair's last-synced snapshot: (op, value, baseline).
    op is "none", "to_d359", "to_contact", "review" or "conflict"; value is
    what to write for the two fills; baseline is the field's next snapshot
    value, or OMIT to leave it without one. Shared by every leg so the rules
    cannot drift.

    No snapshot for the field: fill blanks only. A mismatch is a review item
    and gets NO baseline (either value as baseline would make the next run
    read the other side as "changed" and overwrite it: the 2026-07-30 bug).

    With a snapshot: a 3-way diff. A value removed on one side is never
    carried to the other: it is restored from the side that still has it. d359
    is the hub of several legs, so a blank written into it would be read by
    the next leg as a d359-side loss and put back, and the legs would pass the
    value round (2026-12-17). To delete a value, delete it everywhere."""
    c_key, d_key = field_key(field, c_val), field_key(field, d_val)
    if field not in snap:
        if c_key and not d_key:
            return "to_d359", c_val, c_val
        if d_key and not c_key:
            return "to_contact", d_val, d_val
        if c_key and d_key and c_key != d_key:
            return "review", None, OMIT
        return "none", None, c_val or d_val
    s_val = snap[field]
    s_key = field_key(field, s_val)
    c_changed, d_changed = c_key != s_key, d_key != s_key
    if not c_changed and not d_changed:
        return "none", None, s_val
    if c_key == d_key:
        return "none", None, c_val
    if c_changed and not d_changed:
        return ("to_d359", c_val, c_val) if c_key else ("to_contact", d_val, d_val)
    if d_changed and not c_changed:
        return ("to_contact", d_val, d_val) if d_key else ("to_d359", c_val, c_val)
    return "conflict", None, s_val


def patch_channel_fields(fm: list, updates: dict) -> None:
    """Set channels: sub-fields in frontmatter lines, creating the block when
    missing. A None is never written (it used to land as the text "None")."""
    chan_idx = next((i for i, ln in enumerate(fm) if re.match(r"^channels\s*:\s*$", ln)), None)
    for field, val in updates.items():
        if val is None:
            continue
        if field == "home_address":
            patch_home_address(fm, val)
            continue
        if chan_idx is None:
            fm.append("channels:")
            chan_idx = len(fm) - 1
        line = f'  {field}: "{val}"' if field == "phone" else f"  {field}: {val}"
        sub_pat = re.compile(rf"^\s+{field}\s*:")
        j = chan_idx + 1
        while j < len(fm) and (fm[j].strip() == "" or re.match(r"^\s", fm[j])):
            if sub_pat.match(fm[j]):
                fm[j] = line
                break
            j += 1
        else:
            fm.insert(chan_idx + 1, line)


def add_apple_field(update, field, value):
    if field == "home_address":
        address = {key: value.get(key, "") for key in ADDRESS_FIELDS}
        update.setdefault("setPostalAddresses", {})["home"] = address
    else:
        label, key = {"phone": ("mobile", "setPhones"), "email": ("home", "setEmails"),
                      "work_email": ("work", "setEmails")}[field]
        update.setdefault(key, {})[label] = value


def normalize_name(s: str) -> str:
    """Lowercase + accent-fold Latin text, but keep non-Latin scripts (CJK,
    Arabic, etc.) intact rather than stripping them — the previous ASCII-only
    regex collapsed distinct CJK names like 何阿姨 and 西老师 to the same empty
    string, causing false unique-match links. Keep any alphanumeric character
    from any script, plus spaces; drop punctuation/titles noise."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = "".join(c if (c.isalnum() or c.isspace()) else " " for c in s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_phone(s: str | None) -> str | None:
    """Compare phone numbers by digits only, dropping a leading US country
    code, so formatting differences (+1 (509) 953-6437 vs (509) 953-6437)
    aren't reported as conflicts."""
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits or None


def contact_name(title: str) -> tuple[str, str]:
    """(givenName, familyName) for a new Apple contact from a d359 title."""
    t = re.sub(r"\s+d359$", "", (title or "").strip(), flags=re.I).strip()
    if "(" in t or any(ord(c) > 0x24F for c in t) or " " not in t:
        return t, ""
    given, family = t.split(" ", 1)
    return given, family


def set_apple_id(fm: list, aid: str) -> bool:
    """Set apple_contact_id in frontmatter lines, replacing a stale one.
    True when the lines changed."""
    line = f'apple_contact_id: "{aid}"'
    idx = next((i for i, ln in enumerate(fm) if re.match(r"^apple_contact_id\s*:", ln)), None)
    if idx is None:
        fm.append(line)
        return True
    if fm[idx] == line:
        return False
    fm[idx] = line
    return True


# --- load d359 profiles ---

def load_d359_profiles():
    profiles = []
    for f in sorted(D359_DIR.glob("*.md")):
        if f.name == "contacts-registry.md" or f.name == "d359.md":
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        fm, body, had_fm = split_frontmatter(text)
        if not had_fm:
            continue
        title = fm_get(fm, "title") or f.stem
        channels = parse_channels_block(fm)
        apple_id = fm_get(fm, "apple_contact_id")
        relationship = fm_get(fm, "relationship")
        profiles.append({
            "path": f, "slug": f.stem, "title": title,
            # the " d359" title suffix is not part of the name: left in, no title
            # that carries it ever matched a contact by name, and an address-only
            # profile got a fresh duplicate card every night (2026-12-17: four
            # Elliot Silvers)
            "norm_name": normalize_name(re.sub(r"\s+d359$", "", title.strip(), flags=re.I)),
            "channels": channels, "apple_contact_id": apple_id,
            "home_address": parse_home_address(fm),
            "relationship": relationship, "fm_lines": fm, "body": body,
        })
    return profiles


# --- Apple side via contacts-bridge ---

def bridge_dump():
    r = subprocess.run([str(BRIDGE), "dump"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print(f"✗ contacts-bridge dump failed: {r.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    return json.loads(r.stdout)


def apple_field_values(contact):
    """Map Apple's labeled arrays to the three flat d359 slots. Deterministic
    tie-break for multiple same-labeled values: first one encountered in the
    dump (stable given Swift dict iteration is not guaranteed-ordered, so this
    is 'a' deterministic choice, not 'the' semantically correct one — flagged
    in the design review as worth revisiting if it ever matters in practice)."""
    phones, emails = contact["phones"], contact["emails"]
    phone = phones.get("mobile") or next(iter(phones.values()), None)
    email = emails.get("home") or emails.get("iCloud") or next(iter(emails.values()), None)
    work_email = emails.get("work")
    return {"phone": phone, "email": email, "work_email": work_email,
            "home_address": contact.get("postalAddresses", {}).get("home") or None}


# --- state ---

def load_state():
    if STATE_FILE.is_file():
        return json.loads(STATE_FILE.read_text())
    return {"schema": 1, "contacts": {}}


def save_state(state, apply_changes):
    if not apply_changes:
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False))


# --- main sync ---

def match_apple(p, by_phone, by_email, by_name, by_id, claimed):
    """(contact, "") on a unique unclaimed match by phone, then email, then
    name; (None, "ambiguous") when a key hits several; (None, "") for none."""
    ch = p["channels"]
    keys = [(by_phone, normalize_phone(ch.get("phone"))),
            (by_email, (ch.get("email") or "").strip().lower() or None),
            (by_email, (ch.get("work_email") or "").strip().lower() or None)]
    for index, k in keys:
        if not k:
            continue
        ids = [i for i in index.get(k, []) if i not in claimed]
        if len(ids) == 1:
            return by_id[ids[0]], ""
        if len(ids) > 1:
            return None, "ambiguous"
    # by name only for a full name: a lone first name ("Kate") is not a person
    if " " not in p["norm_name"]:
        return None, ""
    names = [c for c in by_name.get(p["norm_name"], []) if c["id"] not in claimed]
    if len(names) == 1:
        return names[0], ""
    if len(names) > 1:
        return None, "ambiguous"
    return None, ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--person", action="append", default=[], metavar="SLUG",
                        help="Sync only this exact d359 filename stem (repeatable); skip registry.")
    parser.add_argument("--field", action="append", choices=FIELDS,
                        help="Sync only this field (repeatable); default is all supported fields.")
    args = parser.parse_args()
    apply_changes = args.apply
    fields = args.field or FIELDS
    if apply_changes and not on_sync_host():
        print(f"not the sync host ({', '.join(sorted(SYNC_HOSTS))}): nothing written here; drop --apply for a dry run")
        return

    if not BRIDGE.is_file():
        print(f"✗ contacts-bridge not found at {BRIDGE}", file=sys.stderr)
        sys.exit(1)

    profiles = load_d359_profiles()
    if args.person:
        selected = set(args.person)
        missing = selected - {p["slug"] for p in profiles}
        if missing:
            parser.error(f"Unknown profile(s): {', '.join(sorted(missing))}")
        profiles = [p for p in profiles if p["slug"] in selected]
    apple_contacts = bridge_dump()
    if any("postalAddresses" not in c for c in apple_contacts):
        sys.exit("contacts-bridge lacks postal-address support; rebuild it before syncing")
    apple_by_id = {c["id"]: c for c in apple_contacts}
    apple_by_name = {}
    for c in apple_contacts:
        n = normalize_name(f"{c['givenName']} {c['familyName']}")
        apple_by_name.setdefault(n, []).append(c)

    apple_by_phone, apple_by_email = {}, {}
    for c in apple_contacts:
        for v in c["phones"].values():
            k = normalize_phone(v)
            if k and c["id"] not in apple_by_phone.setdefault(k, []):
                apple_by_phone[k].append(c["id"])
        for v in c["emails"].values():
            k = (v or "").strip().lower()
            if k and c["id"] not in apple_by_email.setdefault(k, []):
                apple_by_email[k].append(c["id"])

    state = load_state()
    prev_count = state.get("apple_count")
    creates_allowed = prev_count is not None and prev_count == len(apple_contacts)
    claimed: set[str] = set()       # one Apple contact per profile
    creates: list = []              # (profile, update dict)
    create_phones: set[str] = set()
    create_names: set[str] = set()
    relinked = 0
    conflicts, review, fills_to_d359, fills_to_apple = [], [], [], []
    linked, newly_linked, ambiguous, no_match = 0, 0, 0, 0

    for p in profiles:
        aid = p["apple_contact_id"]
        contact = apple_by_id.get(aid) if aid else None
        if contact is not None and contact["id"] in claimed:
            contact = None
        if contact is None and aid:
            # Stale id: CNContact identifiers are per-device, so an id written
            # on another Mac never resolves here. Relink by phone/email/name.
            p["apple_contact_id"] = None
            p["stale_id"] = aid

        if contact is None:
            contact, why = match_apple(p, apple_by_phone, apple_by_email, apple_by_name, apple_by_id, claimed)
            if why == "ambiguous":
                ambiguous += 1
                review.append(f"- **{p['title']}** (`{p['slug']}`): AMBIGUOUS — several Apple contacts match by phone/email/name")
                continue
            if contact is None:
                no_match += 1
                ph = p["channels"].get("phone")
                k = normalize_phone(ph)
                if ph and re.match(r"^\+0", ph.strip()):
                    review.append(f"- **{p['title']}** (`{p['slug']}`): phone `{ph}` has a + then 0 (national prefix kept); fix it to create the contact")
                    continue
                has_phone = k and len(k) >= 7 and k not in create_phones
                has_address = p["home_address"] and p["norm_name"] not in create_names
                if has_phone or has_address:
                    if k:
                        create_phones.add(k)
                    create_names.add(p["norm_name"])
                    given, family = contact_name(p["title"])
                    u = {"id": None, "givenName": given, "familyName": family,
                         "setPhones": {"mobile": ph} if has_phone else {}, "setEmails": {}}
                    if p["channels"].get("email"):
                        u["setEmails"]["home"] = p["channels"]["email"]
                    if p["channels"].get("work_email"):
                        u["setEmails"]["work"] = p["channels"]["work_email"]
                    if p["home_address"]:
                        add_apple_field(u, "home_address", p["home_address"])
                    creates.append((p, u))
                continue
            if p.get("stale_id"):
                relinked += 1
            else:
                newly_linked += 1
            p["apple_contact_id"] = contact["id"]

        claimed.add(contact["id"])
        linked += 1
        aid = contact["id"]
        apple_vals = apple_field_values(contact)
        d359_vals = {f: p["channels"].get(f) or None for f in FIELDS}
        d359_vals["home_address"] = p["home_address"]
        snap = state["contacts"].get(aid, {}).get("last_synced", {})
        first_sync_contact = aid not in state["contacts"]

        resolved = dict(snap)
        for field in fields:
            a_val, d_val = apple_vals.get(field), d359_vals.get(field)
            op, val, baseline = decide(field, a_val, d_val, {} if first_sync_contact else snap)
            if op == "to_d359":
                fills_to_d359.append((p, field, val))
            elif op == "to_contact":
                fills_to_apple.append((p, contact, field, val))
            elif op == "review":
                review.append(f"- **{p['title']}** (`{p['slug']}`): pre-existing mismatch on `{field}` — d359=`{d_val}` vs Apple=`{a_val}` (first sync, not auto-resolving)")
            elif op == "conflict":
                conflicts.append((p, field, snap.get(field), a_val, d_val))
            if baseline is OMIT:
                resolved.pop(field, None)
            else:
                resolved[field] = baseline

        state["contacts"][aid] = {"d359_path": str(p["path"]), "last_synced": resolved}

    # --- unlinked Apple contacts -> registry candidates ---
    # Narrowed to "has an email" only (not just a phone): 1191 of 1854 Apple
    # contacts are phone-only with no email, which skews heavily toward
    # one-off saves from a call/text rather than someone worth tracking.
    # Having an email is a much more deliberate signal. Cuts candidates from
    # ~1809 to ~635 (per the 2026-07-29 dry-run analysis).
    linked_ids = {c.get("apple_contact_id") for c in profiles if c.get("apple_contact_id")}
    unlinked_apple = [c for c in apple_contacts if c["id"] not in linked_ids
                       and c["emails"]]

    # --- report ---
    print(f"d359 profiles: {len(profiles)} | Apple contacts: {len(apple_contacts)}")
    print(f"linked: {linked} (newly linked this run: {newly_linked}, relinked stale ids: {relinked})")
    gate = "open" if creates_allowed else f"closed (Apple count {prev_count} -> {len(apple_contacts)}; creates wait for a stable count)"
    print(f"creates -> Apple: {len(creates)} queued, cap {MAX_CREATES}, gate {gate}")
    print(f"unlinked d359 profiles: no-Apple-match={no_match}, ambiguous={ambiguous}")
    print(f"unlinked Apple contacts (candidates for registry): {len(unlinked_apple)}")
    print(f"fills -> d359: {len(fills_to_d359)}")
    print(f"fills -> Apple: {len(fills_to_apple)}")
    print(f"conflicts (not auto-resolved): {len(conflicts)}")
    print(f"review items: {len(review)}")
    print(f"mode: {'APPLY' if apply_changes else 'DRY-RUN (nothing written)'}")

    if conflicts:
        print("\n--- conflicts ---")
        for p, field, s, a, d in conflicts[:20]:
            print(f"  {p['slug']}: {field} — snapshot={s!r} apple={a!r} d359={d!r}")

    if review:
        print("\n--- review items ---")
        for line in review:
            print(" ", line)

    if fills_to_d359:
        print("\n--- fills -> d359 (sample) ---")
        for p, field, val in fills_to_d359[:20]:
            print(f"  {p['slug']}: {field} = {val!r}")

    if creates:
        print("\n--- creates -> Apple (sample) ---")
        for p, u in creates[:20]:
            print(f"  {p['slug']} -> {u['givenName']} {u['familyName']}")

    if fills_to_apple:
        print("\n--- fills -> Apple (sample) ---")
        for p, contact, field, val in fills_to_apple[:20]:
            print(f"  {p['slug']} -> {contact['givenName']} {contact['familyName']}: {field} = {val!r}")

    if not apply_changes:
        print("\nRe-run with --apply to write these changes.")
        return

    # --- apply: write d359 frontmatter fills ---
    touched_paths = set()
    by_path = {}
    for p, field, val in fills_to_d359:
        by_path.setdefault(p["path"], (p, {}))[1][field] = val
    for path, (p, updates) in by_path.items():
        text = path.read_text(encoding="utf-8")
        fm, body, had_fm = split_frontmatter(text)
        patch_channel_fields(fm, updates)
        if p["apple_contact_id"]:
            aid_idx = next((i for i, ln in enumerate(fm) if re.match(r"^apple_contact_id\s*:", ln)), None)
            line = f'apple_contact_id: "{p["apple_contact_id"]}"'
            if aid_idx is not None:
                fm[aid_idx] = line
            else:
                fm.append(line)
        path.write_text("---\n" + "\n".join(fm) + "\n---\n" + body, encoding="utf-8")
        touched_paths.add(path)

    # newly-linked profiles with no field fills still need apple_contact_id written
    for p in profiles:
        if p["apple_contact_id"] and p["path"] not in touched_paths:
            text = p["path"].read_text(encoding="utf-8")
            fm, body, had_fm = split_frontmatter(text)
            if set_apple_id(fm, p["apple_contact_id"]):
                p["path"].write_text("---\n" + "\n".join(fm) + "\n---\n" + body, encoding="utf-8")

    # --- apply: write Apple-side updates via contacts-bridge ---
    if fills_to_apple:
        updates_json = []
        for p, contact, field, val in fills_to_apple:
            if val is None:
                # contacts-bridge's Swift schema takes non-optional String
                # values in setPhones/setEmails — a null here fails JSON
                # decoding for the WHOLE batch, silently dropping every
                # other pending update too. Never let one reach this point.
                continue
            existing = next((u for u in updates_json if u["id"] == contact["id"]), None)
            if existing is None:
                existing = {"id": contact["id"], "setPhones": {}, "setEmails": {}}
                updates_json.append(existing)
            add_apple_field(existing, field, val)
        tmp = STATE_DIR / "pending-apple-updates.json"
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(updates_json))
        r = subprocess.run([str(BRIDGE), "apply", str(tmp)], capture_output=True, text=True, timeout=300)
        print("\ncontacts-bridge apply:", r.stdout.strip() or r.stderr.strip())
        results = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
        if (not isinstance(results, list) or len(results) != len(updates_json)
                or any(not item.get("ok") for item in results)):
            sys.exit("contacts-bridge update failed; sync snapshot was not advanced")
        tmp.unlink()

    # --- apply: create Apple contacts, then write their ids back ---
    if creates and creates_allowed:
        batch = creates[:MAX_CREATES]
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_DIR / "pending-apple-creates.json"
        tmp.write_text(json.dumps([u for _, u in batch], ensure_ascii=False))
        r = subprocess.run([str(BRIDGE), "apply", str(tmp)], capture_output=True, text=True, timeout=300)
        try:
            results = json.loads(r.stdout) if r.stdout.strip() else None
        except json.JSONDecodeError:
            results = None
        if not isinstance(results, list) or len(results) != len(batch):
            print(f"\n✗ contacts-bridge create failed: {(r.stderr or r.stdout).strip()[:300]}", file=sys.stderr)
            save_state(state, apply_changes)
            sys.exit(1)
        tmp.unlink()
        made = 0
        for (p, u), res in zip(batch, results):
            if not res.get("ok") or not res.get("id"):
                review.append(f"- **{p['title']}** (`{p['slug']}`): create failed: {res.get('error')}")
                continue
            made += 1
            text = p["path"].read_text(encoding="utf-8")
            fm, body, _ = split_frontmatter(text)
            if set_apple_id(fm, res["id"]):
                p["path"].write_text("---\n" + "\n".join(fm) + "\n---\n" + body, encoding="utf-8")
            state["contacts"][res["id"]] = {"d359_path": str(p["path"]), "last_synced": {
                "phone": u["setPhones"].get("mobile"), "email": u["setEmails"].get("home"),
                "work_email": u["setEmails"].get("work"),
                "home_address": u.get("setPostalAddresses", {}).get("home")}}
        print(f"\ncreated {made}/{len(batch)} Apple contacts")
        # New cards change the count; record it so tomorrow's gate stays open.
        state["apple_count"] = len(apple_contacts) + made
    else:
        state["apple_count"] = len(apple_contacts)

    # --- registry rows for unlinked Apple contacts ---
    if unlinked_apple and REGISTRY.is_file() and not args.person:
        reg_text = REGISTRY.read_text(encoding="utf-8")
        new_rows = []
        for c in unlinked_apple:
            name = f"{c['givenName']} {c['familyName']}".strip()
            if not name or name in reg_text:
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            vals = apple_field_values(c)
            new_rows.append(f"| {slug} | {name} |  | {vals.get('email') or ''} | {vals.get('work_email') or ''} | {vals.get('phone') or ''} |  | apple-contacts-sync |  |")
        if len(new_rows) > MAX_REGISTRY_ROWS:
            print(f"\nregistry: {len(new_rows)} candidates, adding the first {MAX_REGISTRY_ROWS} this run")
            new_rows = new_rows[:MAX_REGISTRY_ROWS]
        if new_rows:
            reg_text = reg_text.rstrip() + "\n" + "\n".join(new_rows) + "\n"
            REGISTRY.write_text(reg_text, encoding="utf-8")
            print(f"\nregistry: added {len(new_rows)} new rows")

    # --- write review/conflict files ---
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if review:
        REVIEW_FILE.write_text("# d359 Contacts Sync — Needs Review\n\n" + "\n".join(review) + "\n")
        print(f"\nreview items written to {REVIEW_FILE}")
    if conflicts:
        lines = [f"- **{p['title']}** (`{p['slug']}`): `{field}` — snapshot={s!r} apple={a!r} d359={d!r}" for p, field, s, a, d in conflicts]
        CONFLICTS_FILE.write_text("# d359 Contacts Sync — Conflicts\n\n" + "\n".join(lines) + "\n")
        print(f"conflicts written to {CONFLICTS_FILE}")

    save_state(state, apply_changes)
    print(f"\nstate saved to {STATE_FILE}")


if __name__ == "__main__":
    main()
