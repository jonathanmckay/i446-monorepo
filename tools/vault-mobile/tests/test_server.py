import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

CONFIG = """---
title: t
include:
  - "*.md"
  - "g245/**"
  - "d359/**"
  - "z_ibx/new-notes.md"
exclude:
  - "i447/**"
  - "**/{todoist}/**"
  - "**/*.sync-conflict-*"
extensions: [".md"]
max_file_kb: 4
max_total_mb: 1
---
body
"""


@pytest.fixture
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "z_meta").mkdir(parents=True)
    (v / "z_meta/phone-subset.md").write_text(CONFIG)
    (v / "g245").mkdir()
    (v / "g245/a.md").write_text("alpha")
    (v / "g245/{todoist}").mkdir()
    (v / "g245/{todoist}/done.md").write_text("no")
    (v / "g245/b.sync-conflict-20260101-x.md").write_text("no")
    (v / "g245/big.md").write_text("x" * 5000)
    (v / "g245/note.txt").write_text("no")
    (v / "d359/sub").mkdir(parents=True)
    (v / "d359/sub/c.md").write_text("gamma")
    (v / "i447").mkdir()
    (v / "i447/secret.md").write_text("no")
    (v / "root.md").write_text("root")
    (v / "z_ibx").mkdir()
    (v / "z_ibx/new-notes.md").write_text("inbox")
    (v / "z_ibx/other.md").write_text("no")
    (v / ".obsidian").mkdir()
    (v / ".obsidian/x.md").write_text("no")
    monkeypatch.setenv("VAULT_MOBILE_VAULT", str(v))
    monkeypatch.setenv("VAULT_MOBILE_TOKENS", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("VAULT_MOBILE_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setenv("VAULT_MOBILE_APPENDS", str(tmp_path / "appends.json"))
    monkeypatch.setenv("VAULT_MOBILE_VERSIONS", str(tmp_path / "versions"))
    monkeypatch.setenv("VAULT_MOBILE_STORIES", str(tmp_path / "jmreads" / "stories"))
    for m in ("server", "manifest"):
        sys.modules.pop(m, None)
    import server  # noqa

    server.manifests.ttl = 0
    return v, server


@pytest.fixture
def client(vault):
    v, server = vault
    tok = server.mint_token("imago-c")
    c = server.app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {tok}"
    return c


def test_subset_selection(vault):
    v, server = vault
    m, _ = server.manifests.get()
    paths = sorted(f["p"] for f in m["files"])
    assert paths == ["d359/sub/c.md", "g245/a.md", "root.md", "z_ibx/new-notes.md"]
    assert m["skipped_large"] == 1
    assert m["count"] == 4


def test_double_star_does_not_leak_across_dirs(vault):
    from manifest import _match

    assert _match("g245/**", "g245/x/y.md")
    assert _match("*.md", "root.md")
    assert not _match("*.md", "g245/a.md")
    assert _match("**/{todoist}/**", "g245/{todoist}/x.md")
    assert not _match("g245/*", "g245/x/y.md")
    assert _match("h335/m5x2/**/drive-*/**", "h335/m5x2/m5x2-m/drive-main/a.md")


def test_auth_required(vault):
    v, server = vault
    c = server.app.test_client()
    assert c.get("/manifest").status_code == 401
    assert c.get("/healthz").status_code == 200
    c.environ_base["HTTP_AUTHORIZATION"] = "Bearer nope"
    assert c.get("/manifest").status_code == 401


def test_manifest_etag(client):
    r = client.get("/manifest")
    assert r.status_code == 200
    etag = r.headers["ETag"]
    assert client.get("/manifest", headers={"If-None-Match": etag}).status_code == 304


def test_file_only_from_manifest(client, vault):
    v, _ = vault
    r = client.get("/file", query_string={"p": "g245/a.md"})
    assert r.status_code == 200 and r.data == b"alpha"
    assert r.headers["X-Sha256"] == r.headers["X-Manifest-Sha256"]
    assert client.get("/file", query_string={"p": "i447/secret.md"}).status_code == 404
    assert client.get("/file", query_string={"p": "../tokens.json"}).status_code == 404
    assert client.get("/file", query_string={"p": "z_ibx/other.md"}).status_code == 404


def test_file_mid_write_mismatch(client, vault):
    v, server = vault
    client.get("/manifest")
    server.manifests.ttl = 3600  # freeze the published manifest, then write behind it
    (v / "g245/a.md").write_text("alpha2")
    r = client.get("/file", query_string={"p": "g245/a.md"})
    assert r.data == b"alpha2"
    assert r.headers["X-Sha256"] != r.headers["X-Manifest-Sha256"]


def test_drop_creates_file_and_is_idempotent(client, vault):
    v, _ = vault
    payload = {"id": "0f9a1b2c-1111-2222-3333-444444444444", "created_at": "2026-10-19T07:05:09", "body": "buy milk\nand eggs"}
    r = client.post("/drop", json=payload)
    assert r.status_code == 201, r.data
    path = r.get_json()["path"]
    assert path == "z_ibx/phone/2026-10-19-070509-0f9a-imago-c.md"
    text = (v / path).read_text()
    assert 'title: "buy milk"' in text and "id: 0f9a1b2c-1111-2222-3333-444444444444" in text
    assert text.endswith("buy milk\nand eggs\n")
    r2 = client.post("/drop", json=payload)
    assert r2.status_code == 200 and r2.get_json()["existing"] is True
    assert len(list((v / "z_ibx/phone").glob("*.md"))) == 1
    assert client.get("/captures").get_json()["captures"] == ["2026-10-19-070509-0f9a-imago-c.md"]


def test_drop_validation(client):
    assert client.post("/drop", json={"id": "zz", "body": "x"}).status_code == 400
    assert client.post("/drop", json={"id": "abcd1234", "body": "   "}).status_code == 400


def test_subset_too_large(vault, client):
    v, server = vault
    (v / "z_meta/phone-subset.md").write_text(CONFIG.replace("max_total_mb: 1", "max_total_mb: 0").replace("max_file_kb: 4", "max_file_kb: 4000"))
    r = client.get("/manifest", query_string={"force": "1"})
    assert r.status_code == 507
    assert r.get_json()["error"] == "subset_too_large"


def test_drop_with_target_appends_to_new_notes(client, vault):
    """2026-10-20: the phone appends to new-notes in place (allow-listed),
    with a YYYY.MM.DD date line once per day, idempotent on id."""
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("inbox header\n\nold block\n")
    a = {"id": "aaaa1111-0000-0000-0000-000000000001", "created_at": "2026-10-20T09:10:11",
         "body": "call LR about w225", "target": "z_ibx/new-notes.md"}
    r = client.post("/drop", json=a)
    assert r.status_code == 201, r.data
    j = r.get_json()
    assert {k: j[k] for k in ("ok", "path", "existing", "appended")} == {"ok": True, "path": "z_ibx/new-notes.md", "existing": False, "appended": True}
    assert j["body"] == "inbox header\n\nold block\n\n2026.10.20\ncall LR about w225\n" and len(j["sha"]) == 64
    assert p.read_text() == "inbox header\n\nold block\n\n2026.10.20\ncall LR about w225\n"
    # same day → no second date line; same id → no duplicate
    b = dict(a, id="aaaa1111-0000-0000-0000-000000000002", body="second thought")
    assert client.post("/drop", json=b).status_code == 201
    assert client.post("/drop", json=a).status_code == 200
    assert p.read_text() == "inbox header\n\nold block\n\n2026.10.20\ncall LR about w225\n\nsecond thought\n"
    assert not list((v / "z_ibx/phone").glob("*.md")) if (v / "z_ibx/phone").exists() else True
    # anything else stays read-only
    r = client.post("/drop", json=dict(a, id="aaaa1111-0000-0000-0000-000000000003", target="g245/a.md"))
    assert r.status_code == 400 and (v / "g245/a.md").read_text() == "alpha"


def test_drop_put_replaces_new_notes_and_merges_a_moved_on_base(client, vault):
    """2026-10-20: the phone edits new-notes in full. Same base sha → plain
    replace. 2026-10-21: a moved-on base is three-way merged against the
    snapshot of the version the phone edited; the pre-merge server copy is
    archived; the response carries the final text so the phone adopts it."""
    import hashlib
    v, server = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("header\n\nold\n")
    base = hashlib.sha256(p.read_bytes()).hexdigest()
    # the phone saw this version through /file → the server remembers it
    assert client.get("/file", query_string={"p": "z_ibx/new-notes.md"}).status_code == 200
    a = {"id": "bbbb1111-0000-0000-0000-000000000001", "created_at": "2026-10-20T10:00:00",
         "body": "header\n\nold\n\nnew line\n", "target": "z_ibx/new-notes.md", "mode": "put", "base_sha": base}
    r = client.post("/drop", json=a)
    assert r.status_code == 201, r.data
    j = r.get_json()
    assert j["put"] is True and "conflict" not in j and "merged" not in j
    assert j["sha"] == hashlib.sha256(b"header\n\nold\n\nnew line\n").hexdigest() and j["body"] == a["body"]
    assert p.read_text() == "header\n\nold\n\nnew line\n"
    assert client.post("/drop", json=a).status_code == 200          # idempotent
    # manifest advertises the new sha at once (no 30 s TTL lag)
    m = client.get("/manifest").get_json()
    assert next(f for f in m["files"] if f["p"] == "z_ibx/new-notes.md")["h"] == j["sha"]

    # the desktop cleared the inbox (/notes) while the phone, still on `base`,
    # appended one more line: the result is the cleared header + that line
    p.write_text("header\n")
    b = dict(a, id="bbbb1111-0000-0000-0000-000000000002", body="header\n\nold\n\nnew line\nlater line\n",
             base_sha=j["sha"])   # the phone adopted its landed put as the new base
    r = client.post("/drop", json=b)
    assert r.status_code == 201, r.data
    j = r.get_json()
    assert j["merged"] is True and "conflicted" not in j
    assert p.read_text() == "header\nlater line\n"
    assert j["body"] == "header\nlater line\n"
    conflict = j["conflict"]
    assert conflict.startswith("z_ibx/archive/2026-10/new-notes.conflict-20261020-100000-imago-c")
    assert (v / conflict).read_text() == "header\n"
    assert client.post("/drop", json=dict(b, id="bbbb1111-0000-0000-0000-000000000003", target="g245/a.md")).status_code == 400


def test_drop_put_own_successor_is_a_plain_replace(client, vault):
    """Typing across a round trip: put N lands, put N+1 still carries the
    base of put N-1. The file equals this device's last put, so the phone's
    text is a strict successor: no merge, no archive copy."""
    import hashlib
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    base = hashlib.sha256(b"h\n").hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    a = {"id": "cccc1111-0000-0000-0000-000000000001", "created_at": "2026-10-21T10:00:00",
         "body": "h\nfirst\n", "target": "z_ibx/new-notes.md", "mode": "put", "base_sha": base}
    assert client.post("/drop", json=a).status_code == 201
    r = client.post("/drop", json=dict(a, id="cccc1111-0000-0000-0000-000000000002", body="h\nfirst wor\n"))
    j = r.get_json()
    assert r.status_code == 201 and "merged" not in j and "conflict" not in j
    assert p.read_text() == "h\nfirst wor\n"
    assert not list((v / "z_ibx/archive").rglob("*.conflict-*")) if (v / "z_ibx/archive").exists() else True


def test_drop_put_stale_queued_put_after_merge_does_not_drop_desktop_text(client, vault):
    """2026-12-05: the phone woke with two queued puts from the day before,
    both on the old base. The first merged in the desktop's additions; the
    second was taken as the device's own successor and replaced the merge
    with the stale buffer. It must merge again instead."""
    import hashlib
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    base = hashlib.sha256(b"h\n").hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    p.write_text("h\n\ndesktop journal\n")
    a = {"id": "abab1111-0000-0000-0000-000000000001", "created_at": "2026-12-04T16:06:00",
         "body": "h\n\nphone\n", "target": "z_ibx/new-notes.md", "mode": "put", "base_sha": base}
    assert client.post("/drop", json=a).get_json()["merged"]
    assert "desktop journal" in p.read_text()
    b = dict(a, id="abab1111-0000-0000-0000-000000000002", created_at="2026-12-04T16:06:09",
             body="h\n\nphone\nmore\n")
    j = client.post("/drop", json=b).get_json()
    assert j.get("merged") and "desktop journal" in p.read_text() and "more" in p.read_text()


def _put_body(cid, body, base, created="2026-12-11T19:30:00"):
    return {"id": cid, "created_at": created, "body": body, "target": "z_ibx/new-notes.md",
            "mode": "put", "base_sha": base}


def test_drop_put_stale_queued_put_does_not_resurrect_filed_lines(client, vault):
    """2026-12-12 ("when notes are read here and put into DTD, they should be
    deleted from here"): the phone landed P1, P2 (+ request X). A later put
    was queued offline still carrying P1 as its base. /notes filed X into
    Todoist and cleared the inbox. The queued put, and a second one behind
    it, must add only what the phone typed after P2; X stays deleted."""
    import hashlib
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    assert client.post("/drop", json=_put_body("aaaa2222-0000-0000-0000-000000000001", "h\n\ntodos\n", sha("h\n"))).status_code == 201
    assert client.post("/drop", json=_put_body("aaaa2222-0000-0000-0000-000000000002", "h\n\ntodos\n1. X filed\n", sha("h\n"))).status_code == 201
    assert p.read_text() == "h\n\ntodos\n1. X filed\n"
    p.write_text("h\n\n")                                        # /notes: filed + cleared
    q1 = _put_body("aaaa2222-0000-0000-0000-000000000003", "h\n\ntodos\n1. X filed\n2. Y typed\n", sha("h\n\ntodos\n"),
                   created="2026-12-11T19:30:24")
    j = client.post("/drop", json=q1).get_json()
    assert j["merged"] and j["filtered"] == 1
    assert p.read_text() == "h\n\n2. Y typed\n" == j["body"]
    q2 = _put_body("aaaa2222-0000-0000-0000-000000000004", "h\n\ntodos\n1. X filed\n2. Y typed\n3. Z\n", sha("h\n\ntodos\n"),
                   created="2026-12-11T19:30:30")
    client.post("/drop", json=q2)
    assert p.read_text() == "h\n\n2. Y typed\n3. Z\n"            # no X, Y once, Z kept


def test_drop_put_stale_queued_put_on_a_byte_identical_cleared_base(client, vault):
    """Same incident, the path with no merge at all: the phone started from
    the cleared inbox, landed X, /notes cleared back to the very same bytes,
    and a put queued on that base arrived. base_sha == live sha is a plain
    replace, which would write X straight back."""
    import hashlib
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    base = hashlib.sha256(b"h\n").hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    assert client.post("/drop", json=_put_body("bbbb2222-0000-0000-0000-000000000001", "h\nX filed\n", base)).status_code == 201
    p.write_text("h\n")
    j = client.post("/drop", json=_put_body("bbbb2222-0000-0000-0000-000000000002", "h\nX filed\nY typed\n", base,
                                            created="2026-12-11T19:30:24")).get_json()
    assert j["filtered"] == 1 and "merged" not in j
    assert p.read_text() == "h\nY typed\n" == j["body"]


def test_drop_put_retyping_a_filed_line_after_fetching_the_cleared_inbox_keeps_it(client, vault):
    """The filter is for stale buffers only. Once the phone has fetched the
    cleared file, a put it creates afterwards is fresh typing: the same words
    typed again (a heading JM uses every day) must land."""
    import hashlib
    from datetime import datetime, timedelta
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    base = hashlib.sha256(b"h\n").hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    assert client.post("/drop", json=_put_body("cccc2222-0000-0000-0000-000000000001", "h\nInkwell todos\n", base)).status_code == 201
    p.write_text("h\n")
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})   # the phone adopts the cleared text
    later = (datetime.now() + timedelta(minutes=5)).isoformat(timespec="seconds")
    j = client.post("/drop", json=_put_body("cccc2222-0000-0000-0000-000000000002", "h\nInkwell todos\n", base,
                                            created=later)).get_json()
    assert "filtered" not in j and p.read_text() == "h\nInkwell todos\n"


def test_append_keeps_the_sent_and_adopted_ledger_maps(client, vault):
    import hashlib
    v, server = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\n")
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    client.post("/drop", json=_put_body("dddd2222-0000-0000-0000-000000000001", "h\nA\n", hashlib.sha256(b"h\n").hexdigest()))
    sent = server._load_ledger()["sent"]
    assert sent
    client.post("/drop", json={"id": "dddd2222-0000-0000-0000-000000000002", "created_at": "2026-12-11T20:00:00",
                               "body": "appended", "target": "z_ibx/new-notes.md"})
    assert server._load_ledger()["sent"] == sent


def test_drop_put_unknown_base_keeps_phone_text_and_archives_server_copy(client, vault):
    """A base this server never served or wrote cannot be merged: the phone's
    text wins (as before 2026-10-21) and the server copy is archived."""
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("desktop\n")
    a = {"id": "dddd1111-0000-0000-0000-000000000001", "created_at": "2026-10-21T10:00:00",
         "body": "phone\n", "target": "z_ibx/new-notes.md", "mode": "put", "base_sha": "0" * 64}
    r = client.post("/drop", json=a)
    j = r.get_json()
    assert r.status_code == 201 and "merged" not in j and j["conflict"]
    assert p.read_text() == "phone\n" and (v / j["conflict"]).read_text() == "desktop\n"


def test_drop_put_real_conflict_merges_without_markers(client, vault):
    import hashlib
    v, _ = vault
    p = v / "z_ibx/new-notes.md"
    p.write_text("h\nline\n")
    base = hashlib.sha256(b"h\nline\n").hexdigest()
    client.get("/file", query_string={"p": "z_ibx/new-notes.md"})
    p.write_text("h\nline desktop\n")
    a = {"id": "eeee1111-0000-0000-0000-000000000001", "created_at": "2026-10-21T10:00:00",
         "body": "h\nline phone\n", "target": "z_ibx/new-notes.md", "mode": "put", "base_sha": base}
    j = client.post("/drop", json=a).get_json()
    assert j["merged"] and j["lossy"] and "conflicted" not in j
    assert p.read_text() == "h\nline desktop\nline phone\n"


def test_old_list_ledger_still_read(client, vault):
    v, server = vault
    server.APPEND_LEDGER.write_text(json.dumps(["ffff1111-0000-0000-0000-000000000001"]))
    a = {"id": "ffff1111-0000-0000-0000-000000000001", "created_at": "2026-10-21T10:00:00",
         "body": "x", "target": "z_ibx/new-notes.md"}
    assert client.post("/drop", json=a).status_code == 200   # already applied


JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 600 * 1024  # bigger than the 256 KB text cap


def _img(client, data=JPEG, cid="abcd1234-0000", created="2026-12-05T09:08:07"):
    return client.post("/image", data=data, content_type="image/jpeg",
                       headers={"X-Capture-Id": cid, "X-Created-At": created})


def test_image_lands_in_z_asts_with_embed(client, vault):
    v, _ = vault
    r = _img(client)
    assert r.status_code == 201
    j = r.get_json()
    assert j["name"] == "z_ibx--phone--2026-12-05-090807-abcd.jpg"
    assert j["path"] == "z_asts/" + j["name"]
    assert j["embed"] == "![[z_ibx--phone--2026-12-05-090807-abcd.jpg]]"
    assert (v / j["path"]).read_bytes() == JPEG
    assert not list((v / "z_ibx").glob("phone/*"))  # no capture note written


def test_image_idempotent_and_never_clobbers(client, vault):
    v, _ = vault
    a = _img(client).get_json()
    again = _img(client)
    assert again.status_code == 200 and again.get_json()["existing"] is True
    assert again.get_json()["name"] == a["name"]
    other = _img(client, data=b"\xff\xd8\xff\xe1other").get_json()
    assert other["name"] != a["name"]
    assert (v / "z_asts" / a["name"]).read_bytes() == JPEG
    assert len(list((v / "z_asts").iterdir())) == 2


def test_image_rejects_non_image_bad_id_and_noauth(client, vault):
    v, server = vault
    assert _img(client, data=b"<html>").status_code == 400
    assert _img(client, cid="../x").status_code == 400
    png = _img(client, data=b"\x89PNG\r\n\x1a\nxx", cid="ffff0000")
    assert png.status_code == 201 and png.get_json()["name"].endswith("-ffff.png")
    anon = server.app.test_client().post("/image", data=JPEG, content_type="image/jpeg",
                                         headers={"X-Capture-Id": "abcd"})
    assert anon.status_code == 401


def test_image_cap_and_text_cap_unchanged(client, vault):
    _, server = vault
    big = b"\xff\xd8\xff" + b"\x00" * (server.MAX_IMAGE + 1)
    assert _img(client, data=big).status_code == 413
    # /drop keeps its 256 KB limit
    r = client.post("/drop", json={"id": "abcd", "body": "x" * (server.MAX_BODY + 10)})
    assert r.status_code == 413


# ---- /asset: embedded images for the phone to display (2026-12-05) ----

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _asset(client, n, p=""):
    return client.get("/asset", query_string={"n": n, "p": p})


def test_asset_serves_image_embedded_in_published_note(client, vault):
    v, _ = vault
    (v / "z_asts").mkdir()
    (v / "z_asts/g245--x--chart.png").write_bytes(PNG)
    (v / "g245/a.md").write_text("alpha\n![[g245--x--chart.png|300]]\n")
    r = _asset(client, "g245--x--chart.png", "g245/a.md")
    assert r.status_code == 200 and r.data == PNG
    cc = r.headers["Cache-Control"]
    assert "private" in cc and "public" not in cc


def test_asset_resolves_outside_z_asts_and_by_trailing_path(client, vault):
    v, _ = vault
    (v / "g245/charts").mkdir()
    (v / "g245/charts/q4.png").write_bytes(PNG)
    (v / "root.md").write_text("![[charts/q4.png]] and ![[q4.png]]")
    assert _asset(client, "charts/q4.png", "root.md").data == PNG
    assert _asset(client, "q4.png", "root.md").data == PNG


def test_asset_refuses_unembedded_unpublished_and_traversal(client, vault):
    v, _ = vault
    (v / "i447/secret.png").write_bytes(PNG)
    (v / "i447/secret.md").write_text("![[secret.png]]")   # not in the subset
    (v / "g245/a.md").write_text("alpha")                   # published, no embed
    assert _asset(client, "secret.png", "i447/secret.md").status_code == 404
    assert _asset(client, "secret.png", "g245/a.md").status_code == 404
    assert _asset(client, "secret.png").status_code == 404
    (v / "root.md").write_text("![[../etc/x.png]] ![[.obsidian/y.png]]")
    assert _asset(client, "../etc/x.png", "root.md").status_code == 404
    assert _asset(client, ".obsidian/y.png", "root.md").status_code == 404
    assert _asset(client, "root.md", "root.md").status_code == 404          # not an image


def test_asset_phone_upload_readable_without_a_note(client, vault):
    r = _img(client)
    name = r.get_json()["name"]
    got = _asset(client, name)
    assert got.status_code == 200 and got.data == JPEG


def test_asset_needs_auth(client, vault):
    client.environ_base.pop("HTTP_AUTHORIZATION")
    assert _asset(client, "x.png", "root.md").status_code == 401


def test_brief_serves_recent_stories_newest_first_techmeme_leading(vault, tmp_path, monkeypatch):
    import json as _json
    from datetime import date, timedelta
    v, server = vault
    d = tmp_path / "stories"
    d.mkdir()
    today = date.today()
    sec = [{"name": "S", "sub": "", "items": [{"title": "t", "text": "x", "url": "https://e.com"}]}]
    (d / f"brief-{today}.json").write_text(_json.dumps({"date": today.isoformat(), "source": "The Economist", "sections": sec}))
    (d / f"techmeme-{today}.json").write_text(_json.dumps({"date": today.isoformat(), "source": "Techmeme", "minutes": 14, "sections": sec}))
    old = today - timedelta(days=10)
    (d / f"brief-{old}.json").write_text(_json.dumps({"date": old.isoformat(), "sections": sec}))
    (d / "junk.json").write_text("{not json")
    monkeypatch.setattr(server, "STORIES_DIR", d)
    c = server.app.test_client()
    assert c.get("/brief").status_code == 401
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {server.mint_token('imago-c')}"
    got = c.get("/brief").get_json()["stories"]
    assert [s["source"] for s in got] == ["Techmeme", "The Economist"]
    assert got[0]["minutes"] == 14
    assert got[0]["sections"][0]["items"][0]["url"] == "https://e.com"
    assert len(c.get("/brief?days=14").get_json()["stories"]) == 3


def test_brief_hides_vocab_and_legacy_today_items_and_caps_every_source(vault, tmp_path, monkeypatch):
    """2026-12-17, JM: "remove cal goals and vocab", "limit all cards". The
    files stay as written; /brief stops serving them, and a vote on a card
    the cap cut is still accepted."""
    import json as _json
    from datetime import date
    v, server = vault
    d = tmp_path / "stories"
    d.mkdir()
    today = date.today().isoformat()

    def write(stem, source, sections):
        (d / f"{stem}-{today}.json").write_text(_json.dumps({"date": today, "source": source, "sections": [
            {"name": n, "items": [{"title": t, "text": "x"} for t in titles]} for n, titles in sections]}, ensure_ascii=False))
    write("vocab", "中文词汇", [("中文词汇", ["维持原判"])])
    write("today", "Today", [("Today", ["Weather · 60° / 50°", "Calendar · 2 events", "Goals · 1 for today"])])
    write("techmeme", "Techmeme", [("Techmeme", ["t1", "t2", "t3", "t4"])])
    write("brief", "The Economist", [("财新", ["c1", "c2", "c3"]), ("The Economist", ["e1"])])
    write("letters", "Letters", [("Stratechery", ["s1", "s2", "s3"])])
    monkeypatch.setattr(server, "STORIES_DIR", d)
    monkeypatch.setattr(server.feed_policy, "CARDS_PER_SOURCE_PER_DAY", 2)
    monkeypatch.setattr(server.feed_policy, "CARD_CAPS", {})
    c = server.app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {server.mint_token('imago-c')}"
    got = c.get("/brief").get_json()["stories"]
    assert [s["source"] for s in got] == ["Techmeme", "Letters", "The Economist"]   # Today cut 2026-12-17
    cards = {sec["name"]: [i["title"] for i in sec["items"]] for s in got for sec in s["sections"]}
    assert cards == {"Techmeme": ["t1", "t2"], "Stratechery": ["s1", "s2"],
                     "财新": ["c1", "c2"], "The Economist": ["e1"]}
    import hashlib
    cut = hashlib.sha1(b"t4\nx").hexdigest()[:12]
    assert c.post("/brief/feedback", json={"story": f"techmeme-{today}", "key": cut, "vote": 1}).status_code == 200


def test_brief_url_passthrough_https_only_key_unchanged(vault, tmp_path, monkeypatch):
    import hashlib
    import json as _json
    from datetime import date
    v, server = vault
    d = tmp_path / "stories"
    d.mkdir()
    today = date.today().isoformat()
    items = [{"title": "Wild Geese", "text": "x", "url": "https://poets.org/poem/wild-geese"},
             {"title": "b", "text": "y", "url": "http://insecure.example"},
             {"title": "c", "text": "z", "url": "javascript:alert(1)"},
             {"title": "d", "text": "w", "url": 5}]
    (d / f"poem-{today}.json").write_text(_json.dumps({"date": today, "source": "Mary Oliver", "sections": [{"name": "P", "items": items}]}))
    monkeypatch.setattr(server, "STORIES_DIR", d)
    c = server.app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {server.mint_token('imago-c')}"
    got = c.get("/brief").get_json()["stories"][0]["sections"][0]["items"]
    assert got[0]["url"] == "https://poets.org/poem/wild-geese"
    assert all("url" not in i for i in got[1:])
    assert got[0]["key"] == hashlib.sha1(b"Wild Geese\nx").hexdigest()[:12]


def _feedback_setup(vault, tmp_path):
    import json as _json
    from datetime import date
    v, server = vault
    d = server.STORIES_DIR
    d.mkdir(parents=True)
    today = date.today().isoformat()
    items = [{"title": "Same", "text": "x"}, {"title": "Same", "text": "x"}, {"title": "Other", "text": "y"}]
    (d / f"techmeme-{today}.json").write_text(_json.dumps(
        {"date": today, "source": "Techmeme", "sections": [{"name": "A", "items": items[:2]}, {"name": "B", "items": items[2:]}]}))
    c = server.app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {server.mint_token('imago-c')}"
    return server, c, f"techmeme-{today}"


def test_brief_feedback_ledger_and_votes(vault, tmp_path):
    server, c, sid = _feedback_setup(vault, tmp_path)
    assert server.feedback_file() == tmp_path / "jmreads" / "feedback.jsonl"
    items = [i for sec in c.get("/brief").get_json()["stories"][0]["sections"] for i in sec["items"]]
    keys = [i["key"] for i in items]
    assert len(set(keys)) == 3 and keys[1] == keys[0] + "-1"  # exact duplicates stay distinct
    assert all(i["vote"] == 0 for i in items)
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[2], "vote": 1}).status_code == 200
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[1], "vote": -1}).status_code == 200
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[2], "vote": 0}).status_code == 200
    got = [i["vote"] for sec in c.get("/brief").get_json()["stories"][0]["sections"] for i in sec["items"]]
    assert got == [0, -1, 0]  # last vote wins
    import json as _json
    rows = [_json.loads(l) for l in server.feedback_file().read_text().splitlines()]
    assert rows[1]["section"] == "A" and rows[1]["source"] == "Techmeme" and rows[1]["title"] == "Same"


def test_brief_feedback_rejects_bad_input(vault, tmp_path):
    server, c, sid = _feedback_setup(vault, tmp_path)
    key = c.get("/brief").get_json()["stories"][0]["sections"][0]["items"][0]["key"]
    assert c.post("/brief/feedback", json={"story": sid, "key": key, "vote": 2}).status_code == 400
    assert c.post("/brief/feedback", json={"story": sid, "key": key, "vote": True}).status_code == 400
    assert c.post("/brief/feedback", json={"story": "../x", "key": key, "vote": 1}).status_code == 400
    assert c.post("/brief/feedback", json={"story": "techmeme-1999-01-01", "key": key, "vote": 1}).status_code == 404
    assert c.post("/brief/feedback", json={"story": sid, "key": "0" * 12, "vote": 1}).status_code == 404
    assert not server.feedback_file().exists()


# --- /brief/anki (2026-12-18): Anki cards in the phone feed; anki_link stubbed


@pytest.fixture
def anki(vault, client, monkeypatch):
    _, server = vault
    calls = []
    replies = {"session": (True, {"sync": "in sync", "due": 3, "cards": [
                   {"id": "7", "front": "<b>f</b>", "back": "<b>b</b>", "front_text": "f", "back_text": "b\nmore",
                    "next": ["1m", "6m", "10m", "3d"]}]}),
               "answer": (True, {"ok": True, "left": 0}), "finish": (True, {"sync": "merged"})}
    monkeypatch.setattr(server.anki_link, "call", lambda *a, **k: (calls.append(a), replies[a[0]])[1])
    return client, calls, replies, server


def test_anki_session_goes_out_as_plain_text_then_answer_and_finish(anki):
    c, calls, _, _ = anki
    got = c.post("/brief/anki/session").get_json()
    assert got == {"sync": "in sync", "due": 3,
                   "cards": [{"id": "7", "front": "f", "back": "b\nmore", "next": ["1m", "6m", "10m", "3d"]}]}
    assert c.post("/brief/anki/answer", json={"id": "7", "grade": 3, "ms": 4200.0}).get_json() == {"ok": True, "left": 0}
    assert c.post("/brief/anki/finish").get_json() == {"sync": "merged"}
    assert calls == [("session", "10"), ("answer", "7", "3", "4200"), ("finish",)]


def test_anki_needs_a_token_and_post(anki):
    c, calls, _, server = anki
    for cmd in ("session", "answer", "finish"):
        assert c.get(f"/brief/anki/{cmd}").status_code == 405
        assert server.app.test_client().post(f"/brief/anki/{cmd}").status_code == 401
    assert c.post("/brief/anki/upload").status_code == 404
    assert calls == []


@pytest.mark.parametrize("body", [{}, {"id": "7"}, {"id": "7", "grade": 5}, {"id": "7", "grade": True},
                                  {"id": "7; rm", "grade": 3}, {"id": "7", "grade": "3"}])
def test_anki_malformed_answer_never_reaches_anki(anki, body):
    c, calls, _, _ = anki
    assert c.post("/brief/anki/answer", json=body).status_code == 400
    assert calls == []


def test_anki_skip_is_200_and_a_failed_anki_link_is_502(anki):
    c, _, replies, _ = anki
    replies["answer"] = (True, {"ok": False, "why": "card changed since it was handed out"})
    r = c.post("/brief/anki/answer", json={"id": "7", "grade": 1})
    assert r.status_code == 200 and r.get_json()["ok"] is False
    replies["session"] = (False, {"error": "anki_link: not logged in; run `anki_link.py login`"})
    r = c.post("/brief/anki/session")
    assert r.status_code == 502 and "not logged in" in r.get_json()["error"]


# --- AI report on a thumbs-upped item (2027-01-02); the writer is never started

def test_brief_thumbs_up_asks_for_a_report_and_brief_serves_the_finished_text(vault, tmp_path, monkeypatch):
    server, c, sid = _feedback_setup(vault, tmp_path)
    asked = []
    real = server.story_report.request
    monkeypatch.setattr(server.story_report, "request",
                        lambda s, k, **kw: (asked.append((s, k, kw["stories_dir"])), real(s, k, spawn=lambda *a: None, **kw))[1])
    items = [i for sec in c.get("/brief").get_json()["stories"][0]["sections"] for i in sec["items"]]
    keys = [i["key"] for i in items]
    assert all("report" not in i for i in items)
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[1], "vote": -1}).get_json() == {"ok": True}
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[2], "vote": 0}).status_code == 200
    assert asked == []                                               # only a thumbs-up asks
    assert c.post("/brief/feedback", json={"story": sid, "key": keys[2], "vote": 1}).get_json() == {"ok": True}
    assert asked == [(sid, keys[2], server.STORIES_DIR)]
    items = [i for sec in c.get("/brief").get_json()["stories"][0]["sections"] for i in sec["items"]]
    assert all("report" not in i for i in items)                     # pending: nothing to show yet
    server.story_report.generate(sid, keys[2], stories_dir=server.STORIES_DIR, ask=lambda p: "Context: x.", article=lambda u: "")
    items = [i for sec in c.get("/brief").get_json()["stories"][0]["sections"] for i in sec["items"]]
    assert [i.get("report") for i in items] == [None, None, "Context: x."]
    assert (tmp_path / "jmreads" / "reports").is_dir()               # beside the fixture stories, not JM's


def test_brief_thumbs_up_is_saved_even_when_the_report_cannot_start(vault, tmp_path, monkeypatch):
    server, c, sid = _feedback_setup(vault, tmp_path)
    key = c.get("/brief").get_json()["stories"][0]["sections"][0]["items"][0]["key"]
    def boom(*a, **k):
        raise RuntimeError("writer exploded")
    monkeypatch.setattr(server.story_report, "request", boom)
    assert c.post("/brief/feedback", json={"story": sid, "key": key, "vote": 1}).get_json() == {"ok": True}
    assert '"vote": 1' in server.feedback_file().read_text()
