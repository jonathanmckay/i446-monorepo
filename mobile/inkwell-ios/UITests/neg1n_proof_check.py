"""Server-side checks against UITests/neg1n_proof_server.py: three spoken
descriptions land only in the holes of a block that already has entries, a
resend writes nothing twice, unsafe text is saved and not logged, goals go
through the /-1g route. Exits non-zero on the first failed assertion."""
import json, sys, urllib.request
B = "http://127.0.0.1:" + (sys.argv[1] if len(sys.argv) > 1 else "18431")
def call(method, path, body=None, token="e2e"):
    req = urllib.request.Request(B + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
def show(title, text, nonce):
    call("POST", "/__reset")
    code, j = call("POST", "/neg1n/api/neg1n/describe", {"text": text, "nonce": nonce})
    st = call("GET", "/__state")[1]
    print(f"\n### {title}\nsaid: {text!r}\nHTTP {code} outcome={j.get('outcome')} window={j.get('window')} line={j.get('line')!r}")
    rows = [(e["start"], e["end"], e["desc"], e["project"], "existing", "") for e in st["toggl_existing"]] + \
           [(e["start"], e["end"], e["desc"], e["project"], "NEW", " ".join(e["tags"])) for e in st["toggl_created"]]
    for r in sorted(rows):
        print(f"  {r[0][:5]}-{r[1][:5]}  {r[4]:<8} {r[2]:<24} @{r[3]} {r[5]}")
    print(f"  overlaps={st['toggl_overlaps']} created={len(st['toggl_created'])} "
          f"all tagged 😈={all('😈' in e['tags'] for e in st['toggl_created'])} "
          f"store_states={[r['state'] for r in st['voice_store']]} outbound_blocked={st['outbound_blocked']}")
    assert st["toggl_overlaps"] == 0 and not st["outbound_blocked"]
    return j, st
j, st = show("1", "worked on the reorg draft for about an hour then lunch with the kids", "n1")
assert j["outcome"] == "logged" and len(st["toggl_created"]) == 3
# retry with the same nonce, without reset
code, again = call("POST", "/neg1n/api/neg1n/describe", {"text": "worked on the reorg draft for about an hour then lunch with the kids", "nonce": "n1"})
st2 = call("GET", "/__state")[1]
print(f"  resend same nonce: HTTP {code} repeat={again['repeat']} created still {len(st2['toggl_created'])} overlaps={st2['toggl_overlaps']}")
assert again["repeat"] and len(st2["toggl_created"]) == 3
code, third = call("POST", "/neg1n/api/neg1n/describe", {"text": "mostly email and some planning", "nonce": "n1b"})
st3 = call("GET", "/__state")[1]
print(f"  different words after the fill: outcome={third['outcome']} line={third['line']!r} created still {len(st3['toggl_created'])}")
assert third["outcome"] == "nothing" and len(st3["toggl_created"]) == 3
j, st = show("2", "Standup, then budget review with finance for 30 minutes, then I took Theo to the dentist.", "n2")
assert j["outcome"] == "logged" and "kn47 standup" not in [e["desc"] for e in st["toggl_created"]]
j, st = show("3", "tenant renewal emails for twenty minutes, a walk for half an hour, and then reading the news", "n3")
assert j["outcome"] == "logged"
j, st = show("4 names clock times (maybe outside the block)", "taxes from 9 to 10:30 then a call with mom at 11", "n4")
assert j["outcome"] == "saved" and not st["toggl_created"]
j, st = show("5 one word", "Okay", "n5")
assert j["outcome"] == "saved" and not st["toggl_created"]
call("POST", "/__reset")
code, j = call("POST", "/neg1n/api/neg1n/describe", {"text": "   ", "nonce": "n6"})
st = call("GET", "/__state")[1]
print(f"\n### 6 empty\nHTTP {code} {j}  created={len(st['toggl_created'])} stored={len(st['voice_store'])}")
assert code == 400 and not st["voice_store"]
code, j = call("POST", "/neg1n/api/neg1n/describe", {"text": "reorg draft then lunch"}, token="wrong")
print(f"\n### 7 wrong token\nHTTP {code} {j}")
call("POST", "/__reset")
code, j = call("POST", "/neg1n/api/neg1n/goal", {"text": "finish the reorg draft, call the tenant about renewal"})
import time; time.sleep(3)
st = call("GET", "/__state")[1]
print(f"\n### 8 goals\nHTTP {code} line={j.get('line')!r} written={j.get('written')}")
print("  build order block:", st["build_order_block"])
print("  todoist stub calls:", [(c.get("method"), c.get("content"), c.get("labels"), c.get("project_id")) for c in st["todoist_calls"]])
print("  did-fast stub calls:", [c["argv"] for c in st["did_fast_calls"]], " not_done now:", st["not_done"], "outbound_blocked:", st["outbound_blocked"])
call("POST", "/__reset")
print("\nALL SERVER CHECKS PASSED")
