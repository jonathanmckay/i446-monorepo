"""d359 <-> Google Contacts sync. No network: the People API is a fake."""
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def gs(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("google_sync", Path(__file__).with_name("d359-google-sync.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.cs.D359_DIR = tmp_path
    m.cs.REGISTRY = tmp_path / "contacts-registry.md"
    m.STATE_ROOT = tmp_path / "state"
    m.WRITE_GAP_S = 0
    return m


class FakeApi:
    def __init__(self, people=(), fail=False):
        self.people, self.calls, self.fail = list(people), [], fail

    def connections(self):
        return self.people

    def group(self, create):
        return "contactGroups/d359"

    def send(self, method, path, query=None, body=None):
        self.calls.append((method, path, query, body))
        if self.fail:
            raise RuntimeError("HTTP 400")
        return {"resourceName": "people/new%d" % len(self.calls)}


def person(rid, name, phones=(), emails=()):
    src = {"source": {"type": "CONTACT", "id": rid}}
    return {"resourceName": rid, "etag": "e1",
            "metadata": {"sources": [{"type": "CONTACT", "id": rid, "etag": "s1"}]},
            "names": [{"displayName": name, "metadata": src}],
            "phoneNumbers": [dict(p, metadata=src) for p in phones],
            "emailAddresses": [dict(e, metadata=src) for e in emails]}


def profile(gs, slug="test-person-d359", title="Test Person d359", **channels):
    fm = [f'title: "{title}"'] + (["channels:"] + [f'  {k}: "{v}"' for k, v in channels.items()] if channels else [])
    (gs.cs.D359_DIR / f"{slug}.md").write_text("---\n" + "\n".join(fm) + "\n---\nBody\n")


def run(gs, api, apply=True, create=True, authority=False):
    return gs.sync_account("t", api, gs.cs.load_d359_profiles(), apply, False, create, authority)


def channels(gs, slug="test-person-d359"):
    fm, _, _ = gs.cs.split_frontmatter((gs.cs.D359_DIR / f"{slug}.md").read_text())
    return gs.cs.parse_channels_block(fm)


def state(gs):
    return json.loads((gs.STATE_ROOT / "t" / "state.json").read_text())["people"]


@pytest.mark.parametrize("c,d,snap,want", [
    # no snapshot: fill blanks, never choose between two values
    ("a@x.com", None, {}, ("to_d359", "a@x.com", "a@x.com")),
    (None, "a@x.com", {}, ("to_contact", "a@x.com", "a@x.com")),
    ("a@x.com", "A@X.com", {}, ("none", None, "a@x.com")),
    (None, None, {}, ("none", None, None)),
    # with a snapshot: the side that changed wins
    ("new@x.com", "a@x.com", {"email": "a@x.com"}, ("to_d359", "new@x.com", "new@x.com")),
    ("a@x.com", "new@x.com", {"email": "a@x.com"}, ("to_contact", "new@x.com", "new@x.com")),
    ("a@x.com", "a@x.com", {"email": "a@x.com"}, ("none", None, "a@x.com")),
    ("n@x.com", "n@x.com", {"email": "a@x.com"}, ("none", None, "n@x.com")),
    # a value removed on one side is put back from the other, never carried over
    (None, "a@x.com", {"email": "a@x.com"}, ("to_contact", "a@x.com", "a@x.com")),
    ("a@x.com", None, {"email": "a@x.com"}, ("to_d359", "a@x.com", "a@x.com")),
    (None, None, {"email": "a@x.com"}, ("none", None, None)),
    # a snapshot of nothing: a new value on either side is a change
    ("a@x.com", None, {"email": None}, ("to_d359", "a@x.com", "a@x.com")),
    (None, "a@x.com", {"email": None}, ("to_contact", "a@x.com", "a@x.com")),
])
def test_decide(gs, c, d, snap, want):
    assert gs.cs.decide("email", c, d, snap) == want


def test_decide_mismatch_gets_no_baseline_and_both_changed_is_a_conflict(gs):
    assert gs.cs.decide("email", "a@x.com", "b@x.com", {}) == ("review", None, gs.cs.OMIT)
    assert gs.cs.decide("email", "b@x.com", "c@x.com", {"email": "a@x.com"}) == ("conflict", None, "a@x.com")
    assert gs.cs.decide("phone", "+1 (509) 953-6437", "5099536437", {}) == ("none", None, "+1 (509) 953-6437")


def test_first_link_fills_blanks_both_ways_in_one_update(gs):
    profile(gs, phone="+15095550100")
    api = FakeApi([person("people/c1", "Test Person", emails=[{"value": "t@x.com", "type": "home"},
                                                               {"value": "t@work.com", "type": "work"}])])
    run(gs, api)
    assert channels(gs) == {"phone": "+15095550100", "email": "t@x.com", "work_email": "t@work.com"}
    (method, path, query, body), = api.calls                       # one update for the contact
    assert (method, path, query) == ("PATCH", "people/c1:updateContact", {"updatePersonFields": "phoneNumbers"})
    assert body["phoneNumbers"] == [{"value": "+15095550100", "type": "mobile"}]
    assert body["etag"] == "e1" and body["metadata"]["sources"][0]["etag"] == "s1"
    assert "emailAddresses" not in body                            # an untouched list is not resent
    assert state(gs)["test-person-d359"]["id"] == "people/c1"


def test_first_link_mismatch_is_reviewed_and_never_resolved(gs):
    profile(gs, email="mine@x.com")
    api = FakeApi([person("people/c1", "Test Person", emails=[{"value": "theirs@x.com", "type": "home"}])])
    for _ in range(2):
        run(gs, api)
        assert channels(gs) == {"email": "mine@x.com"} and api.calls == []
        assert "email" not in state(gs)["test-person-d359"]["last_synced"]
    assert "pre-existing mismatch" in (gs.STATE_ROOT / "t" / "needs-review.md").read_text()


def test_update_keeps_the_contacts_other_entries_and_skips_foreign_ones(gs):
    profile(gs, email="new@x.com", work_email="w@x.com")
    p = person("people/c1", "Test Person", emails=[{"value": "old@x.com", "type": "home"},
                                                    {"value": "w@x.com", "type": "work"},
                                                    {"value": "alt@x.com", "type": "other"}])
    p["emailAddresses"].append({"value": "dir@corp.com", "type": "work",
                                "metadata": {"source": {"type": "DOMAIN_PROFILE"}}})
    api = FakeApi([p])
    gs.save_state("t", {"schema": 1, "people": {"test-person-d359": {
        "id": "people/c1", "last_synced": {"email": "old@x.com", "work_email": "w@x.com"}}}})
    run(gs, api)
    assert api.calls[0][3]["emailAddresses"] == [{"value": "new@x.com", "type": "home"},
                                                 {"value": "w@x.com", "type": "work"},
                                                 {"value": "alt@x.com", "type": "other"}]


def test_value_already_on_the_contact_under_another_label_is_in_sync(gs):
    """email == work_email in d359, held once as "work" in Google: not added again."""
    profile(gs, email="t@x.com", work_email="t@x.com", phone="+15095550111")
    api = FakeApi([person("people/c1", "Test Person", emails=[{"value": "t@x.com", "type": "work"}],
                          phones=[{"value": "(509) 555-0100", "type": "mobile"},
                                  {"value": "509-555-0111", "type": "home"}])])
    run(gs, api)
    assert api.calls == [] and channels(gs)["phone"] == "+15095550111"


def test_removed_value_is_restored_not_propagated(gs):
    profile(gs, phone="+15095550100")
    api = FakeApi([person("people/c1", "Test Person")])            # the phone was removed in Google
    gs.save_state("t", {"schema": 1, "people": {"test-person-d359": {
        "id": "people/c1", "last_synced": {"phone": "+15095550100"}}}})
    run(gs, api)
    assert channels(gs) == {"phone": "+15095550100"}               # d359 is not blanked
    assert api.calls[0][3]["phoneNumbers"] == [{"value": "+15095550100", "type": "mobile"}]


def test_unlinked_profile_is_created_once_in_the_d359_group(gs):
    profile(gs, phone="+15095550100", email="t@x.com", work_email="t@x.com")
    profile(gs, slug="no-channels-d359", title="No Channels d359")
    profile(gs, slug="bad-d359", title="Bad Phone d359", phone="+07704430300")
    api = FakeApi()
    run(gs, api)
    (method, path, _, body), = api.calls
    assert (method, path) == ("POST", "people:createContact")
    assert body["names"] == [{"givenName": "Test", "familyName": "Person"}]
    assert body["emailAddresses"] == [{"value": "t@x.com", "type": "home"}]      # the same address once
    assert [m["contactGroupMembership"]["contactGroupResourceName"] for m in body["memberships"]] == [
        "contactGroups/myContacts", "contactGroups/d359"]
    made = state(gs)["test-person-d359"]
    assert made["last_synced"]["phone"] == "+15095550100" and "bad-d359" not in state(gs)
    # the next run finds the contact by its stored id and makes nothing
    api2 = FakeApi([person(made["id"], "Test Person", phones=[{"value": "+15095550100", "type": "mobile"}],
                           emails=[{"value": "t@x.com", "type": "home"}])])
    run(gs, api2)
    assert api2.calls == []


def test_a_lone_first_name_never_links_by_name(gs):
    profile(gs, slug="kate-d359", title="Kate d359")
    profile(gs, slug="kate-bryan-d359", title="Kate Bryan d359")
    api = FakeApi([person("people/c1", "Kate", phones=[{"value": "5095550100"}]),
                   person("people/c2", "Kate Bryan", phones=[{"value": "5095550101"}])])
    run(gs, api)
    assert channels(gs, "kate-d359") == {} and channels(gs, "kate-bryan-d359") == {"phone": "5095550101"}


def test_failed_write_does_not_advance_the_snapshot_and_dry_run_writes_nothing(gs):
    profile(gs, phone="+15095550100")
    people = [person("people/c1", "Test Person")]
    run(gs, FakeApi(people), apply=False)
    assert not (gs.STATE_ROOT / "t").exists()
    with pytest.raises(RuntimeError):
        run(gs, FakeApi(people, fail=True))
    assert "phone" not in state(gs)["test-person-d359"]["last_synced"]


def test_unlinked_google_contact_with_an_email_becomes_a_registry_row(gs):
    gs.cs.REGISTRY.write_text("| slug | name |\n| amy-old | Amy Old |\n")
    api = FakeApi([person("people/c1", "Amy Old", emails=[{"value": "a@x.com"}]),
                   person("people/c2", "Bo New", emails=[{"value": "b@x.com", "type": "work"}]),
                   person("people/c3", "Phone Only", phones=[{"value": "5095550100"}])])
    run(gs, api)
    reg = gs.cs.REGISTRY.read_text()
    assert "| bo-new | Bo New |  |  | b@x.com |  |  | google-contacts-sync |  |" in reg
    assert reg.count("Amy Old") == 1 and "Phone Only" not in reg


def test_creates_are_off_unless_asked_for(gs):
    profile(gs, phone="+15095550100")
    api = FakeApi()
    run(gs, api, create=False)
    assert api.calls == [] and "test-person-d359" not in state(gs)


def test_source_of_truth_account_wins_a_mismatch_and_a_conflict(gs):
    """JM 2026-12-17: "jbm gmail should be the source of truth"."""
    profile(gs, email="mine@x.com", phone="+15095550100")
    people = [person("people/c1", "Test Person", emails=[{"value": "theirs@x.com", "type": "home"}])]
    api = FakeApi(people)
    run(gs, api, authority=True)
    assert channels(gs)["email"] == "theirs@x.com"                 # first-link mismatch: Google's value
    assert api.calls[0][3]["phoneNumbers"][0]["value"] == "+15095550100"   # blanks still fill the other way
    assert "mine@x.com" in (gs.STATE_ROOT / "t" / "overruled.md").read_text()
    # both sides then change the same field: Google's again
    profile(gs, email="mine2@x.com", phone="+15095550100")
    people[0]["emailAddresses"][0]["value"] = "theirs2@x.com"
    people[0]["phoneNumbers"] = [{"value": "+15095550100", "type": "mobile", "metadata": {"source": {"type": "CONTACT"}}}]
    run(gs, FakeApi(people), authority=True)
    assert channels(gs)["email"] == "theirs2@x.com"
    # a value missing in Google never blanks d359, authority or not
    people[0]["phoneNumbers"] = []
    api = FakeApi(people)
    run(gs, api, authority=True)
    assert channels(gs)["phone"] == "+15095550100" and api.calls[0][3]["phoneNumbers"][0]["value"] == "+15095550100"
