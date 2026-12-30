import XCTest

/// End-to-end check that the RUNNING entry can be opened and edited
/// (2026-12-29, "/bug janus ios won't let me edit currently running event")
/// against ProofUITests/fake_janus_proof.py: the real tools/janus/mobile.py
/// over an in-memory Toggl with one running entry (id 201, "write memo").
final class JanusRunningEditUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["JANUS_E2E_BASE"] ?? "http://127.0.0.1:18163"
    private let shots = ProcessInfo.processInfo.environment["JANUS_E2E_SHOTS"] ?? ""
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments += ["-janus_base", base, "-janus_location_off", "YES", "-dtd_base", "http://127.0.0.1:9"]
        app.launch()
    }
    private func state() -> [String: Any] {
        let data = try! Data(contentsOf: URL(string: base + "/__state")!)
        return try! JSONSerialization.jsonObject(with: data) as! [String: Any]
    }
    private func posts(_ path: String) -> [[String: Any]] {
        (state()["posts"] as! [[String: Any]]).filter { ($0["path"] as? String) == path }
    }
    private func entry(_ id: Int) -> [String: Any] {
        (state()["entries"] as! [[String: Any]]).first { ($0["id"] as? Int) == id } ?? [:]
    }
    private func shot(_ name: String) {
        guard !shots.isEmpty else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: shots + "/" + name + ".png"))
    }
    private func dump(_ name: String) {
        guard !shots.isEmpty else { return }
        try? app.debugDescription.write(toFile: shots + "/" + name + ".txt", atomically: true, encoding: .utf8)
    }
    private func text(_ s: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", s)).firstMatch
    }
    private func retype(_ field: XCUIElement, _ new: String) {
        field.tap()
        let old = (field.value as? String) ?? ""
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: old.count + 2) + new)
    }
    private func hhmm(_ iso: String, minus: Int) -> String {
        // "2026-12-29T15:41:00-08:00" → "15:36"
        let t = iso.split(separator: "T")[1]
        let h = Int(t.prefix(2))!, m = Int(t.dropFirst(3).prefix(2))!
        let total = h * 60 + m - minus
        return String(format: "%02d:%02d", total / 60, total % 60)
    }

    /// The timer card's pencil opens the sheet; description, start and
    /// project all save; the server gets one /api/edit and the entry runs on.
    func testEditRunningFromTimerCard() throws {
        try XCTSkipUnless((state()["fixture"] as? String) == "running", "needs fake_janus_proof.py")
        XCTAssertTrue(text("▶ write memo").waitForExistence(timeout: 30), "running timer card")
        shot("1-running-card")
        let pencil = app.buttons["timer-edit"].exists ? app.buttons["timer-edit"] : app.buttons["pencil"]
        pencil.tap()
        let desc = app.textFields["description"]
        if !desc.waitForExistence(timeout: 5) { shot("1x-no-sheet"); dump("1x-no-sheet") }
        XCTAssertTrue(desc.exists, "the edit sheet opened for the running entry")
        shot("2-sheet-open")
        let before = entry(201)
        let newStart = hhmm(before["start"] as! String, minus: 6)
        retype(desc, "write memo v2")
        retype(app.textFields["start HH:MM"], newStart)
        retype(app.textFields["project code (free text)"], "m5x2")
        shot("3-sheet-edited")
        let n = posts("/api/edit").count
        app.buttons["save"].tap()
        let deadline = Date().addingTimeInterval(10)
        while posts("/api/edit").count == n && Date() < deadline { usleep(200_000) }
        let sent = posts("/api/edit")
        XCTAssertEqual(sent.count, n + 1, "one /api/edit sent")
        let body = sent.last!["body"] as! [String: Any]
        XCTAssertEqual(body["id"] as? String, "201")
        XCTAssertEqual(body["desc"] as? String, "write memo v2")
        XCTAssertEqual(body["start"] as? String, newStart)
        XCTAssertEqual(body["end"] as? String, "", "a running entry is saved with no end")
        XCTAssertEqual(body["project"] as? String, "m5x2")
        let after = entry(201)
        XCTAssertEqual(after["desc"] as? String, "write memo v2")
        XCTAssertEqual(after["project"] as? String, "m5x2")
        XCTAssertEqual(hhmm(after["start"] as! String, minus: 0), newStart)
        XCTAssertTrue(after["stop"] is NSNull, "still running after the edit")
        XCTAssertTrue(text("▶ write memo v2").waitForExistence(timeout: 10), "the card shows the new description")
        XCTAssertTrue(text("since " + newStart).waitForExistence(timeout: 10), "the card shows the new start")
        sleep(1)
        shot("4-card-after-save")
    }

    /// Same sheet from the running row in the list: half swipe left, edit.
    func testEditRunningFromRowSwipe() throws {
        try XCTSkipUnless((state()["fixture"] as? String) == "running", "needs fake_janus_proof.py")
        XCTAssertTrue(text("▶ ").waitForExistence(timeout: 30), "running timer card")
        if app.buttons["Hide Keyboard"].exists { app.buttons["Hide Keyboard"].tap() }
        sleep(1)
        // The row in the list, not the card: the one inside a cell.
        let row = app.cells.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "▶ ")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10), "running row in the timeline")
        let from = row.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: -150, dy: 0)),
                   withVelocity: .slow, thenHoldForDuration: 0.3)
        let edit = app.buttons["edit · split"]
        if !edit.waitForExistence(timeout: 5) { shot("5x-no-swipe-action"); dump("5x-no-swipe-action") }
        XCTAssertTrue(edit.exists, "edit action on the running row")
        shot("5-row-swipe")
        edit.tap()
        let desc = app.textFields["description"]
        XCTAssertTrue(desc.waitForExistence(timeout: 5), "the edit sheet opened from the row")
        let cur = (desc.value as? String) ?? ""
        retype(desc, cur + " b")
        let n = posts("/api/edit").count
        app.buttons["save"].tap()
        let deadline = Date().addingTimeInterval(10)
        while posts("/api/edit").count == n && Date() < deadline { usleep(200_000) }
        XCTAssertEqual(posts("/api/edit").count, n + 1, "one /api/edit sent")
        XCTAssertEqual(entry(201)["desc"] as? String, cur + " b")
        XCTAssertTrue(entry(201)["stop"] is NSNull, "still running")
    }
    /// The reported failure (Ix log 2026-12-26 16:42, twice): an end time
    /// typed into the running entry's sheet. The server used to answer
    /// "still running — stop it first to set an end time" and drop the whole
    /// edit; now the entry stops at that time and keeps the other changes.
    func testEndTimeStopsRunningEntry() throws {
        try XCTSkipUnless((state()["fixture"] as? String) == "running", "needs fake_janus_proof.py")
        XCTAssertTrue(text("▶ ").waitForExistence(timeout: 30), "running timer card")
        let before = entry(201)
        try XCTSkipUnless(before["stop"] is NSNull, "entry 201 already stopped: restart the fake server")
        let pencil = app.buttons["timer-edit"].exists ? app.buttons["timer-edit"] : app.buttons["pencil"]
        pencil.tap()
        let desc = app.textFields["description"]
        XCTAssertTrue(desc.waitForExistence(timeout: 5), "the edit sheet opened for the running entry")
        let end = hhmm(before["start"] as! String, minus: -20)   // 20 min after it started, in the past
        retype(desc, "lego")
        let endField = app.textFields["end (blank = still running)"]
        endField.tap(); endField.typeText(end.replacingOccurrences(of: ":", with: ""))
        shot("6-sheet-end-typed")
        let n = posts("/api/edit").count
        app.buttons["save"].tap()
        let deadline = Date().addingTimeInterval(10)
        while posts("/api/edit").count == n && Date() < deadline { usleep(200_000) }
        usleep(600_000)
        shot("7-after-save-end")
        let body = posts("/api/edit").last!["body"] as! [String: Any]
        XCTAssertEqual(body["id"] as? String, "201")
        XCTAssertEqual(body["end"] as? String, end.replacingOccurrences(of: ":", with: ""))
        let after = entry(201)
        XCTAssertFalse(after["stop"] is NSNull, "the entry stopped (server said: see screenshot 7)")
        XCTAssertEqual(hhmm(after["stop"] as! String, minus: 0), end)
        XCTAssertEqual(after["desc"] as? String, "lego", "the description change was kept")
        XCTAssertTrue(text("lego").waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["checkmark.circle.fill"].waitForExistence(timeout: 3), "no timer card: nothing runs")
        sleep(1)
        shot("8-timeline-after-stop")
    }
}
