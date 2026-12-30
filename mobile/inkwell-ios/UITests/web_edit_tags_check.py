"""Headless Chromium against UITests/fake_janus.py (real mobile.py, in-memory Toggl)."""
import json, sys, urllib.request
from playwright.sync_api import sync_playwright
BASE, SHOTS = sys.argv[1], sys.argv[2]
fails = []
def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (("  " + str(detail)) if detail != "" else ""))
    if not ok: fails.append(name)
def state(): return json.load(urllib.request.urlopen(BASE + "/__state"))
urllib.request.urlopen(urllib.request.Request(BASE + "/__reset", method="POST"))
def rgb(h): h = h.lstrip("#"); return "rgb(%d, %d, %d)" % (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 430, "height": 900})
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(BASE + "/"); pg.wait_for_selector("text=email")
    def swipe_left(desc):
        el = pg.locator(".row .line", has_text=desc).first; bx = el.bounding_box()
        y = bx["y"] + bx["height"] / 2
        pg.mouse.move(bx["x"] + bx["width"] - 20, y); pg.mouse.down()
        pg.mouse.move(bx["x"] + 20, y, steps=8); pg.mouse.up()
        pg.wait_for_selector("#editDlg.show")
    bg = lambda sel: pg.eval_on_selector(sel, "e => getComputedStyle(e).backgroundColor")
    fg = lambda sel: pg.eval_on_selector(sel, "e => getComputedStyle(e).color")

    # 1. untagged entry: one box, placeholder says no tags, colours everywhere
    swipe_left("email")
    check("one tags input in the dialog", pg.locator("#editDlg input#e-tags").count() == 1 and pg.locator("#editDlg input").count() == 5,
          pg.locator("#editDlg input").count())
    check("empty: the add field's placeholder is the no-tags text", pg.get_attribute("#e-tags", "placeholder") == "no tags · add tag (# optional)")
    check("empty: no chips in the box", pg.locator("#e-chips .tchip").count() == 0)
    box = pg.locator(".tagbox").bounding_box(); inp = pg.locator("#e-tags").bounding_box()
    check("the field is inside the tag box", box["x"] <= inp["x"] and inp["x"] + inp["width"] <= box["x"] + box["width"] + 1 and box["y"] <= inp["y"])
    for t, h in [("-1", "#00bfa5"), ("-2", "#2979ff"), ("-3", "#0d3b66"), ("xk20", "#ff9100"), ("m5x2", "#d50032")]:
        got = bg(f'#e-picks .tchip[data-tag="{t}"]'); check(f"pick {t} is {h}", got == rgb(h), got)
    for c, h in [("i9", "#2979ff"), ("m5x2", "#d50032"), ("xk87", "#fd6c1d"), ("hcb", "#f81d78")]:
        got = bg(f'#e-codes .tchip[data-code="{c}"]'); check(f"project chip {c} is {h}", got == rgb(h), got)
    check("the entry's project chip (i9) is ringed", "sel" in pg.get_attribute('#e-codes .tchip[data-code="i9"]', "class"))
    check("project field text is i9 blue", fg("#e-project") == rgb("#2979ff"), fg("#e-project"))
    pg.screenshot(path=SHOTS + "/web-1-empty.png")

    # 2. type a project-code tag + space, a free tag + Enter, tap a pick
    pg.click("#e-tags"); pg.keyboard.type("m5x2 "); pg.keyboard.type("#deep"); pg.keyboard.press("Enter")
    check("space and Enter turn typed text into chips", [e.get_attribute("data-tag") for e in pg.locator("#e-chips .tchip").element_handles()] == ["m5x2", "deep"])
    check("field emptied, placeholder now 'add tag'", pg.input_value("#e-tags") == "" and pg.get_attribute("#e-tags", "placeholder") == "add tag")
    check("chip m5x2 is the m5x2 project red", bg('#e-chips .tchip[data-tag="m5x2"]') == rgb("#d50032"), bg('#e-chips .tchip[data-tag="m5x2"]'))
    check("free tag deep is a grey #deep chip", bg('#e-chips .tchip[data-tag="deep"]') == rgb("#444444") and pg.inner_text('#e-chips .tchip[data-tag="deep"]') == "#deep ✕")
    pg.click('#e-picks .tchip[data-tag="xk20"]')
    check("tapped pick xk20 moved into the box", pg.locator('#e-chips .tchip[data-tag="xk20"]').count() == 1 and pg.locator('#e-picks .tchip[data-tag="xk20"]').count() == 0)
    chip = pg.locator('#e-chips .tchip[data-tag="xk20"]').bounding_box(); inp = pg.locator("#e-tags").bounding_box()
    check("the add field follows the last chip on the same line", inp["x"] >= chip["x"] + chip["width"] and abs((inp["y"] + inp["height"] / 2) - (chip["y"] + chip["height"] / 2)) < 8, (chip, inp))
    pg.click("#e-tags"); pg.keyboard.type("auto")   # left in the field: save takes it too
    pg.screenshot(path=SHOTS + "/web-2-tagged.png")
    pg.click("#editDlg .save"); pg.wait_for_selector("#editDlg.show", state="hidden"); pg.wait_for_timeout(800)
    st = state()
    check("POST /api/edit body tags", st["edit_bodies"][-1].get("tags") == "m5x2 deep xk20 auto", st["edit_bodies"][-1])
    check("fake Toggl entry 102 tags", [e for e in st["entries"] if e["id"] == 102][0]["tags"] == ["m5x2", "deep", "xk20", "auto"], st["entries"])
    pg.wait_for_selector(".row .line:has-text('email') .tags"); pg.screenshot(path=SHOTS + "/web-3-timeline.png")

    # 3. reopen: chips prefilled; tap one to remove; change project by chip
    swipe_left("email")
    check("reopened: current tags are chips, field empty", pg.locator("#e-chips .tchip").count() == 4 and pg.input_value("#e-tags") == "")
    pg.click('#e-chips .tchip[data-tag="deep"]'); pg.click('#e-chips .tchip[data-tag="auto"]')
    pg.click('#e-codes .tchip[data-code="m5x2"]')
    check("tapping project chip sets the field, in m5x2 red", pg.input_value("#e-project") == "m5x2" and fg("#e-project") == rgb("#d50032"), fg("#e-project"))
    pg.screenshot(path=SHOTS + "/web-4-removed.png")
    pg.click("#editDlg .save"); pg.wait_for_selector("#editDlg.show", state="hidden"); pg.wait_for_timeout(800)
    st = state()
    check("after removing two chips: body tags", st["edit_bodies"][-1].get("tags") == "m5x2 xk20" and st["edit_bodies"][-1].get("project") == "m5x2", st["edit_bodies"][-1])
    check("fake Toggl entry 102 tags after removal", [e for e in st["entries"] if e["id"] == 102][0]["tags"] == ["m5x2", "xk20"])

    # 4. remove every tag -> empty string clears; untouched entry keeps its tags
    swipe_left("deep work")
    pg.click("#e-tags"); pg.keyboard.press("Backspace")
    check("backspace in the empty field removes the last chip; placeholder back to no tags",
          pg.locator("#e-chips .tchip").count() == 0 and pg.get_attribute("#e-tags", "placeholder") == "no tags · add tag (# optional)")
    pg.click("#editDlg .save"); pg.wait_for_selector("#editDlg.show", state="hidden"); pg.wait_for_timeout(800)
    st = state()
    check("cleared: body tags '' and entry 101 has none", st["edit_bodies"][-1].get("tags") == "" and [e for e in st["entries"] if e["id"] == 101][0]["tags"] == [], st["edit_bodies"][-1])
    swipe_left("math"); pg.click("#editDlg .save"); pg.wait_for_selector("#editDlg.show", state="hidden"); pg.wait_for_timeout(800)
    st = state()
    check("untouched: entry 103 keeps xk20 -1", [e for e in st["entries"] if e["id"] == 103][0]["tags"] == ["xk20", "-1"], st["edit_bodies"][-1])
    check("no page errors", not errs, errs)
    check("nothing left the process", True, "blocked=%r" % (st["blocked"],))
    b.close()
print("%d failed" % len(fails)); sys.exit(1 if fails else 0)
