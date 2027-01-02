"""Load tools/blocksite unpacked into a throwaway Chromium profile and watch
where each site lands. Nothing leaves the machine: every request is answered
locally, the target by a stub page, anything else by a "not redirected" page.

Usage: python3 check_redirect.py [EXTENSION_DIR [SCREENSHOT.png]]   (needs playwright + its chromium)
Exit 0 when every listed site lands on the target and every control does not."""
import json, sys, tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
EXT = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent)
SHOT = sys.argv[2] if len(sys.argv) > 2 else None
TARGET = "http://ix:5558/jmreads"
SITES = ["https://www.economist.com/", "https://www.economist.com/the-world-in-brief",
         "https://www.theverge.com/", "https://www.theverge.com/tech/1063999/google-pixel-11-price-hike",
         "https://www.techmeme.com/", "https://techmeme.com/river",
         "https://www.memeorandum.com/", "http://memeorandum.com/",
         "https://io9.com/", "https://gizmodo.com/io9", "https://gizmodo.com/io9/",
         "https://www.engadget.com/", "https://www.engadget.com/gaming/"]
CONTROLS = ["https://gizmodo.com/", "https://gizmodo.com/io9-something-else", "https://news.ycombinator.com/", "https://example.com/"]
rows, out = [], {}
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(tempfile.mkdtemp(prefix="blocksite-e2e-"), channel="chromium", headless=True,
        args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
    def handle(route):
        u = route.request.url
        if u.startswith("http://ix:5558/"):
            route.fulfill(status=200, content_type="text/html", body="<title>jm reads (stub target)</title><h1>jm reads</h1><p>stub target for the blocksite check</p>")
        else:
            route.fulfill(status=200, content_type="text/html", body=f"<title>NOT REDIRECTED</title><h1>not redirected</h1><p>{u}</p>")
    ctx.route("**/*", handle)
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
    out["extension"] = sw.url
    import time
    for _ in range(50):
        rules = sw.evaluate("chrome.declarativeNetRequest.getDynamicRules()")
        if len(rules) == 7: break
        time.sleep(0.2)
    out["dynamic_rules"] = [(r["id"], r["condition"].get("requestDomains") or r["condition"].get("urlFilter")) for r in sorted(rules, key=lambda r: r["id"])]
    out["manifest"] = sw.evaluate("({v: chrome.runtime.getManifest().version, hosts: chrome.runtime.getManifest().host_permissions})")
    pg = ctx.new_page()
    for url in SITES + CONTROLS:
        pg.goto("about:blank")
        pg.goto(url, wait_until="load")
        rows.append((url, pg.url, pg.title()))
    if SHOT:
        pg.goto(SITES[0]); pg.screenshot(path=SHOT)
    # sync() again (a Chrome restart does this): still exactly the seven rules
    sw.evaluate("sync()")
    out["rules_after_resync"] = len(sw.evaluate("chrome.declarativeNetRequest.getDynamicRules()"))
    ctx.close()
bad = [r for r in rows if (r[0] in SITES) != (r[1] == TARGET)]
out["rows"] = rows; out["wrong"] = bad
print(json.dumps(out, indent=1))
sys.exit(1 if bad else 0)
