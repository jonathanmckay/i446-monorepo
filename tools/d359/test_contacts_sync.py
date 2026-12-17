"""Postal-address sync regression tests. No live Contacts access."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def load_sync(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "contacts_sync", Path(__file__).with_name("d359-contacts-sync.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.D359_DIR = tmp_path
    module.STATE_DIR = tmp_path / "state"
    module.STATE_FILE = module.STATE_DIR / "state.json"
    module.REVIEW_FILE = module.STATE_DIR / "review.md"
    module.CONFLICTS_FILE = module.STATE_DIR / "conflicts.md"
    module.REGISTRY = tmp_path / "contacts-registry.md"
    module.SYNC_HOSTS = None                # the host check is its own test
    monkeypatch.setattr(sys, "argv", ["sync", "--apply", "--person", "test-person-d359"])
    return module


ADDRESS = {"street": "123 Example St\nUnit 4", "city": "Example",
           "state": "WA", "postalCode": "00123", "country": "United States",
           "isoCountryCode": "US"}


def profile(module, address=None):
    fm = ['title: "Test Person"', "channels:", '  email: "test@example.com"',
          '  work_email: "test@example.com"',
          'apple_contact_id: "one"']
    if address:
        module.patch_home_address(fm, address)
    path = module.D359_DIR / "test-person-d359.md"
    path.write_text("---\n" + "\n".join(fm) + "\n---\nProfile body\n")
    return path


def setup_bridge(module, monkeypatch, address=None, fail=False):
    contact = {"id": "one", "givenName": "Test", "familyName": "Person",
               "phones": {}, "emails": {"work": "test@example.com"},
               "postalAddresses": {"home": address} if address else {}}
    monkeypatch.setattr(module, "bridge_dump", lambda: [contact])
    applied = []

    def run(command, **kwargs):
        updates = json.loads(Path(command[2]).read_text())
        applied.extend(updates)
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps([
            {"id": u["id"] or "created", "ok": not fail, "created": not u["id"]}
            for u in updates]))

    monkeypatch.setattr(module.subprocess, "run", run)
    return applied


def test_postal_round_trip_preserves_multiline_and_leading_zero(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module, ADDRESS)
    fm, body, _ = module.split_frontmatter(path.read_text())
    assert module.parse_home_address(fm) == ADDRESS
    module.patch_home_address(fm, {**ADDRESS, "street": '4 "Example" Lane'})
    assert module.parse_home_address(fm)["street"] == '4 "Example" Lane'
    assert "  work_email:" in "\n".join(fm)
    assert body == "Profile body\n"


@pytest.mark.parametrize("direction", ["to_apple", "to_vault"])
def test_first_sync_fills_only_missing_home_address(tmp_path, monkeypatch, direction):
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module, ADDRESS if direction == "to_apple" else None)
    applied = setup_bridge(module, monkeypatch, ADDRESS if direction == "to_vault" else None)
    module.main()
    if direction == "to_apple":
        assert applied[0]["setPostalAddresses"]["home"]["street"] == ADDRESS["street"]
        assert applied[0]["setPhones"] == applied[0]["setEmails"] == {}
    else:
        assert applied == []
        assert module.parse_home_address(module.split_frontmatter(path.read_text())[0]) == ADDRESS
    assert path.read_text().endswith("Profile body\n")


def test_first_sync_mismatch_stays_unresolved_on_repeat(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module, ADDRESS)
    applied = setup_bridge(module, monkeypatch, {**ADDRESS, "street": "456 Other St"})
    before = path.read_text()
    module.main()
    module.main()
    assert applied == []
    assert path.read_text() == before
    snap = json.loads(module.STATE_FILE.read_text())["contacts"]["one"]["last_synced"]
    assert "home_address" not in snap


def test_failed_postal_update_does_not_advance_snapshot(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    profile(module, ADDRESS)
    setup_bridge(module, monkeypatch, fail=True)
    with pytest.raises(SystemExit, match="snapshot was not advanced"):
        module.main()
    assert not module.STATE_FILE.exists()


@pytest.mark.parametrize("changed", ["apple", "vault", "both", "cleared_vault"])
def test_postal_three_way_merge(tmp_path, monkeypatch, changed):
    module = load_sync(tmp_path, monkeypatch)
    edited = {**ADDRESS, "street": "456 Other St"}
    vault_address = edited if changed in ("vault", "both") else ADDRESS
    if changed == "cleared_vault":
        vault_address = None
    apple_address = edited if changed == "apple" else ADDRESS
    if changed == "both":
        apple_address = {**ADDRESS, "street": "789 Third St"}
    path = profile(module, vault_address)
    applied = setup_bridge(module, monkeypatch, apple_address)
    module.STATE_DIR.mkdir()
    module.STATE_FILE.write_text(json.dumps({"contacts": {"one": {
        "last_synced": {"home_address": ADDRESS}}}, "apple_count": 1}))
    module.main()
    actual = module.parse_home_address(module.split_frontmatter(path.read_text())[0])
    if changed == "vault":
        assert applied[0]["setPostalAddresses"]["home"]["street"] == edited["street"]
    elif changed == "both":
        assert not applied
        assert actual == edited
        assert module.CONFLICTS_FILE.exists()
    else:
        assert not applied
        assert actual == apple_address


def test_scoped_run_does_not_import_unrelated_contacts(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    profile(module, ADDRESS)
    other = tmp_path / "other-person-d359.md"
    other.write_text('---\ntitle: "Other Person"\n---\n')
    module.REGISTRY.write_text("Registry\n")
    setup_bridge(module, monkeypatch)
    module.main()
    assert other.read_text() == '---\ntitle: "Other Person"\n---\n'
    assert module.REGISTRY.read_text() == "Registry\n"


def test_postal_only_run_preserves_channels_and_other_snapshots(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module, ADDRESS)
    path.write_text(path.read_text().replace('  email: "test@example.com"\n', ""))
    applied = setup_bridge(module, monkeypatch)
    module.STATE_DIR.mkdir()
    module.STATE_FILE.write_text(json.dumps({"contacts": {"one": {
        "last_synced": {"phone": "1234567890"}}}, "apple_count": 1}))
    monkeypatch.setattr(sys, "argv", sys.argv + ["--field", "home_address"])
    module.main()
    assert "\n  email:" not in path.read_text()
    assert applied[0]["setPhones"] == applied[0]["setEmails"] == {}
    snap = json.loads(module.STATE_FILE.read_text())["contacts"]["one"]["last_synced"]
    assert snap["phone"] == "1234567890"


def test_address_only_profile_creates_contact_once(tmp_path, monkeypatch):
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module, ADDRESS)
    applied = setup_bridge(module, monkeypatch)
    monkeypatch.setattr(module, "bridge_dump", lambda: [])
    module.STATE_DIR.mkdir()
    module.STATE_FILE.write_text(json.dumps({"contacts": {}, "apple_count": 0}))
    module.main()
    assert len(applied) == 1
    assert applied[0]["id"] is None
    assert applied[0]["setPhones"] == {}
    assert applied[0]["setPostalAddresses"]["home"]["postalCode"] == "00123"
    assert 'apple_contact_id: "created"' in path.read_text()
    snap = json.loads(module.STATE_FILE.read_text())["contacts"]["created"]["last_synced"]
    assert snap["home_address"]["street"] == ADDRESS["street"]
    contact = {"id": "created", "givenName": "Test", "familyName": "Person",
               "phones": {}, "emails": applied[0]["setEmails"],
               "postalAddresses": applied[0]["setPostalAddresses"]}
    monkeypatch.setattr(module, "bridge_dump", lambda: [contact])
    module.main()
    assert len(applied) == 1


def test_title_suffix_is_not_part_of_the_name_and_a_first_name_never_links(tmp_path, monkeypatch):
    """2026-12-17: " d359" stayed in norm_name, so a suffixed title never
    matched a contact by name and an address-only profile got a new card
    every night. A lone first name must not link by name at all."""
    module = load_sync(tmp_path, monkeypatch)
    for slug, title in (("elliot-silvers-d359", "Elliot Silvers d359"), ("kate-d359", "Kate d359")):
        (tmp_path / f"{slug}.md").write_text(f'---\ntitle: "{title}"\n---\nBody\n')
    by_slug = {p["slug"]: p for p in module.load_d359_profiles()}
    assert by_slug["elliot-silvers-d359"]["norm_name"] == "elliot silvers"
    elliot = {"id": "e", "givenName": "Elliot", "familyName": "Silvers", "phones": {}, "emails": {}}
    kate = {"id": "k", "givenName": "Kate", "familyName": "", "phones": {}, "emails": {}}
    by_name = {"elliot silvers": [elliot], "kate": [kate]}
    by_id = {"e": elliot, "k": kate}
    assert module.match_apple(by_slug["elliot-silvers-d359"], {}, {}, by_name, by_id, set()) == (elliot, "")
    assert module.match_apple(by_slug["kate-d359"], {}, {}, by_name, by_id, set()) == (None, "")


def test_apply_writes_nothing_off_the_sync_host(tmp_path, monkeypatch, capsys):
    """2026-12-17: a second Mac ran the mirrored script every morning and
    rewrote ~64 profiles' apple_contact_id with its own per-device ids."""
    module = load_sync(tmp_path, monkeypatch)
    path = profile(module)
    before = path.read_text()
    applied = setup_bridge(module, monkeypatch, ADDRESS)
    module.SYNC_HOSTS = {"ix"}
    monkeypatch.setattr(module.socket, "gethostname", lambda: "Straylight-Refit.local")
    module.main()
    assert path.read_text() == before and applied == [] and not module.STATE_FILE.exists()
    assert "not the sync host" in capsys.readouterr().out
    monkeypatch.setattr(module.socket, "gethostname", lambda: "Ix.local")
    module.main()
    assert module.STATE_FILE.exists()
