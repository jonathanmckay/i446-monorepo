import XCTest

/// End-to-end check of the edit sheet's tags section (2026-12-29) against
/// UITests/fake_janus.py: the real tools/janus/mobile.py over an in-memory
/// Toggl, which records every /api/edit body at /__state. Simulator only
/// (the runner reads 127.0.0.1 and writes screenshots to a host folder).
final class JanusTagsUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["JANUS_E2E_BASE"] ?? "http://127.0.0.1:5599"
    private let shots = ProcessInfo.processInfo.environment["JANUS_E2E_SHOTS"] ?? ""
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        var req = URLRequest(url: URL(string: base + "/__reset")!)
        req.httpMethod = "POST"
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { _, _, _ in done.signal() }.resume()
        _ = done.wait(timeout: .now() + 5)
        app = XCUIApplication()
        app.launchArguments += ["-janus_base", base]
        app.launch()
    }

    private func state() -> [String: Any] {
        let data = try! Data(contentsOf: URL(string: base + "/__state")!)
        return try! JSONSerialization.jsonObject(with: data) as! [String: Any]
    }
    private func lastEditBody() -> [String: Any] {
        (state()["edit_bodies"] as! [[String: Any]]).last ?? [:]
    }
    private func entryTags(_ id: Int) -> [String] {
        let e = (state()["entries"] as! [[String: Any]]).first { ($0["id"] as? Int) == id }
        return e?["tags"] as? [String] ?? ["<missing>"]
    }
    private func shot(_ name: String) {
        guard !shots.isEmpty else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: shots + "/" + name + ".png"))
    }
    private func row(_ text: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }
    /// Half swipe left on a row, then the "edit · split" action.
    private func openEdit(_ text: String) {
        let r = row(text)
        XCTAssertTrue(r.waitForExistence(timeout: 20), "row \(text) on the timeline")
        let from = r.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: -150, dy: 0)),
                   withVelocity: .slow, thenHoldForDuration: 0.3)
        let edit = app.buttons["edit · split"]
        XCTAssertTrue(edit.waitForExistence(timeout: 5), "edit action revealed")
        edit.tap()
        XCTAssertTrue(app.textFields["tag-add-field"].waitForExistence(timeout: 5), "tags section in the sheet")
    }
    private func save() {
        let n = (state()["edit_bodies"] as! [[String: Any]]).count
        app.buttons["save"].tap()
        let deadline = Date().addingTimeInterval(10)
        while (state()["edit_bodies"] as! [[String: Any]]).count == n && Date() < deadline { usleep(200_000) }
        XCTAssertEqual((state()["edit_bodies"] as! [[String: Any]]).count, n + 1, "one /api/edit sent")
    }

    func testAddRemoveAndLeaveAlone() {
        // 1. Untagged entry: type one tag, pick another, save.
        openEdit("email")
        let field = app.textFields["tag-add-field"]
        XCTAssertEqual(field.placeholderValue, "no tags · add tag (# optional)", "an untagged entry says so in the add field itself")
        XCTAssertFalse(app.staticTexts["no tags"].exists, "no separate \"no tags\" line")
        field.tap(); field.typeText("#deep\n")
        XCTAssertTrue(app.buttons["tag-chip-deep"].waitForExistence(timeout: 3), "typed tag becomes a chip, # dropped")
        app.buttons["tag-pick--1"].tap()
        XCTAssertTrue(app.buttons["tag-chip--1"].waitForExistence(timeout: 3), "quick pick becomes a chip")
        XCTAssertFalse(app.buttons["tag-pick--1"].exists, "a picked tag leaves the suggestions")
        shot("ios-1-sheet-added")
        save()
        XCTAssertEqual(lastEditBody()["tags"] as? [String], ["deep", "-1"], "edit body carries the new set")
        XCTAssertEqual(entryTags(102), ["deep", "-1"])
        XCTAssertTrue(row("deep").waitForExistence(timeout: 10), "the row shows the new chips")
        shot("ios-2-timeline-after-add")

        // 2. Remove the only tag: the body carries [] and the entry is cleared.
        openEdit("deep work")
        let chip = app.buttons["tag-chip--2"]
        XCTAssertTrue(chip.exists, "the current tag shows as a chip")
        shot("ios-3-sheet-current-tags")
        chip.tap()
        XCTAssertFalse(chip.waitForExistence(timeout: 1), "chip removed")
        XCTAssertEqual(app.textFields["tag-add-field"].placeholderValue, "no tags · add tag (# optional)", "empty again: the field says no tags")
        shot("ios-4-sheet-removed")
        save()
        XCTAssertEqual(lastEditBody()["tags"] as? [String], [], "removing the last tag sends []")
        XCTAssertEqual(entryTags(101), [])

        // 3. Tags untouched: no tags key, the entry keeps what it has.
        openEdit("math")
        XCTAssertTrue(app.buttons["tag-chip-xk20"].exists && app.buttons["tag-chip--1"].exists)
        save()
        XCTAssertNil(lastEditBody()["tags"], "an edit that leaves tags alone sends no tags key")
        XCTAssertEqual(entryTags(103), ["xk20", "-1"])
        sleep(2)
        shot("ios-5-timeline-final")
    }

    /// The colour drawn at a point of an element (fractions of its frame), 0...255.
    private func pixel(_ el: XCUIElement, dx: CGFloat = 0.12, dy: CGFloat = 0.5) -> [Int] {
        guard let cg = el.screenshot().image.cgImage else { return [] }
        var px = [UInt8](repeating: 0, count: 4)
        let ctx = CGContext(data: &px, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                            space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        let x = CGFloat(cg.width) * dx, y = CGFloat(cg.height) * dy
        ctx.draw(cg, in: CGRect(x: -x, y: -(CGFloat(cg.height) - 1 - y), width: CGFloat(cg.width), height: CGFloat(cg.height)))
        return [Int(px[0]), Int(px[1]), Int(px[2])]
    }
    private func assertFill(_ el: XCUIElement, _ hex: String, _ what: String) {
        XCTAssertTrue(el.waitForExistence(timeout: 5), what + " exists")
        let v = Int(hex.dropFirst(), radix: 16)!
        let want = [(v >> 16) & 255, (v >> 8) & 255, v & 255], got = pixel(el)
        XCTAssertTrue(got.count == 3 && zip(got, want).allSatisfy { abs($0 - $1) <= 14 }, "\(what) is \(hex) \(want), drew \(got)")
    }

    /// 2026-12-30 (Todoist 6jH9VXqh7PCQFhpc): one tag box, and colour on the
    /// edit sheet: tags in the colour of what they stand for (a project-code
    /// tag in its project's colour), project codes in their project colours.
    func testOneTagBoxAndColours() {
        openEdit("email")
        let field = app.textFields["tag-add-field"]
        XCTAssertEqual(field.placeholderValue, "no tags · add tag (# optional)")
        XCTAssertFalse(app.buttons["tag-add-button"].exists, "no separate add button")
        // Quick picks in their own colours; the day's m5x2 tag in the m5x2 project red.
        assertFill(app.buttons["tag-pick--1"], "#00bfa5", "pick -1")
        assertFill(app.buttons["tag-pick--2"], "#2979ff", "pick -2")
        assertFill(app.buttons["tag-pick-xk20"], "#ff9100", "pick xk20")
        // Project code chips in project colours (the entry's own, i9, is ringed).
        assertFill(app.buttons["code-pick-epcn"], "#00bfa5", "project chip epcn")
        assertFill(app.buttons["code-pick-g245"], "#00e676", "project chip g245")
        shot("ios-6-colours-empty")
        // Type a project code as a tag, then a free tag with a space: both become chips in the same box.
        field.tap(); field.typeText("m5x2 deep ")
        // Focused, the box is scrolled clear of the keyboard and its key row.
        XCTAssertLessThan(field.frame.maxY, app.keyboards.firstMatch.frame.minY - 44, "the add field is above the keyboard's key row")
        assertFill(app.buttons["tag-chip-m5x2"], "#d50032", "tag m5x2, a project code")
        XCTAssertTrue(app.buttons["tag-chip-deep"].exists, "a space commits the typed tag")
        XCTAssertEqual(field.placeholderValue, "add tag", "with tags, the same field just says add tag")
        app.buttons["tag-pick-xk20"].tap()
        assertFill(app.buttons["tag-chip-xk20"], "#ff9100", "tag xk20")
        // The field sits in the chips' box: on the last chip's line, to its right.
        let last = app.buttons["tag-chip-xk20"].frame
        XCTAssertTrue(field.frame.minX >= last.maxX && abs(field.frame.midY - last.midY) < 12,
                      "add field follows the last chip on its line: field \(field.frame), chip \(last)")
        shot("ios-7-colours-tagged")
        save()
        XCTAssertEqual(lastEditBody()["tags"] as? [String], ["m5x2", "deep", "xk20"])
        XCTAssertEqual(entryTags(102), ["m5x2", "deep", "xk20"])
        sleep(2)
        shot("ios-8-colours-timeline")
    }
}
