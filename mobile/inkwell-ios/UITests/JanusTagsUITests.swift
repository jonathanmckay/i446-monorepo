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
        XCTAssertTrue(app.staticTexts["no tags"].exists, "an untagged entry says so")
        let field = app.textFields["tag-add-field"]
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
        XCTAssertTrue(app.staticTexts["no tags"].waitForExistence(timeout: 3), "chip removed")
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
}
