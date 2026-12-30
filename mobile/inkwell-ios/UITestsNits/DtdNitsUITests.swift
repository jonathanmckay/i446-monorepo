import XCTest

/// dtd on the simulator against the fake (2026-12-29): the coding-key row,
/// swipe left = start the timer, and the swipe travelling the full width.
final class DtdNitsUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = Nits.launch()
    }

    private func row(_ text: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }

    /// A finger across the whole row, edge to edge. (XCUIElement.swipeLeft on
    /// the title text only travels the width of the text: a partial swipe.)
    private func fullSwipe(_ r: XCUIElement, left: Bool, velocity: XCUIGestureVelocity) {
        let width = app.windows.firstMatch.frame.width
        let o = r.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5)).withOffset(CGVector(dx: -r.frame.minX, dy: 0))
        let from = o.withOffset(CGVector(dx: left ? width - 10 : 10, dy: 0))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: left ? -(width - 30) : width - 30, dy: 0)),
                   withVelocity: velocity, thenHoldForDuration: 0.4)
    }

    /// Task 6hq5JPwG7g3mW976: focusing the entry field shows the key row above
    /// the keyboard, and a key inserts its character at the caret.
    func testCodingKeysInsertAtCaret() {
        XCTAssertTrue(row("call the plumber").waitForExistence(timeout: 20), "fixture list loaded")
        let field = app.textFields["task (N) [pts] @code"]
        XCTAssertTrue(field.waitForExistence(timeout: 5), "entry field")
        XCTAssertFalse(app.buttons["("].exists, "no key row before the field has focus")
        field.tap()
        for k in ["(", ")", "[", "]", "{", "}", "@", "#", "-", "，", "1", "0"] {   // exists = in the row, on screen or scrolled off
            XCTAssertTrue(app.buttons[k].waitForExistence(timeout: 5), "key \(k) in the row")
        }
        Nits.shot("dtd-keys-1-row")
        field.typeText("buy milk ")
        // The row scrolls sideways: symbols first, digits to their right.
        let y = app.buttons["("].frame.midY
        func scrollKeys(toDigits: Bool) {
            let o = app.coordinate(withNormalizedOffset: .zero)
            let a = o.withOffset(CGVector(dx: toDigits ? 340 : 60, dy: y)), b = o.withOffset(CGVector(dx: toDigits ? 40 : 380, dy: y))
            a.press(forDuration: 0.05, thenDragTo: b, withVelocity: .slow, thenHoldForDuration: 0.2)
        }
        app.buttons["("].tap(); scrollKeys(toDigits: true)
        Nits.shot("dtd-keys-1b-digits")
        app.buttons["5"].tap(); scrollKeys(toDigits: false); app.buttons[")"].tap()
        field.typeText(" ")
        app.buttons["["].tap(); scrollKeys(toDigits: true); app.buttons["2"].tap(); scrollKeys(toDigits: false); app.buttons["]"].tap()
        field.typeText(" ")
        app.buttons["@"].tap()
        field.typeText("xk87")
        XCTAssertEqual(field.value as? String, "buy milk (5) [2] @xk87", "keys inserted their characters in order")
        Nits.shot("dtd-keys-2-typed")
        // The text really is what the app sends: submit it and read the add body.
        field.typeText("\n")
        XCTAssertTrue(Nits.wait { Nits.list("requests").contains { ($0["p"] as? String) == "/api/add" } }, "one /api/add sent")
        let add = Nits.list("requests").last { ($0["p"] as? String) == "/api/add" }
        XCTAssertEqual((add?["body"] as? [String: Any])?["content"] as? String, "buy milk (5) [2] @xk87")
    }

    /// Task 6hq5JQ3jjfVJxWw6: a full left swipe on a row sends /api/start for
    /// that row and nothing else.
    func testSwipeLeftStartsTimer() {
        // The banner is up for 2 s in the app; 8 s here so XCUITest (about a
        // second a query) can read it, then watch it go.
        app.terminate()
        app = Nits.launch(extra: ["-dtd_start_banner_secs", "8"])
        let r = row("review rent roll")
        XCTAssertTrue(r.waitForExistence(timeout: 20), "fixture row")
        Nits.shot("dtd-start-1-before")
        XCTAssertEqual(Nits.list("starts").count, 0)
        fullSwipe(r, left: true, velocity: 1500)
        // Task 6jH9VXpHjGJ8ppXc: the started row says why it jumped. For 2 s it
        // is a green "start now" banner, already in its new place at the top.
        let banner = app.staticTexts["start-now-banner"]
        XCTAssertTrue(banner.waitForExistence(timeout: 2), "the started row shows the start now banner")
        XCTAssertEqual(banner.label, "▶ start now")
        let win = app.windows.firstMatch
        let px = Nits.pixel(win, dx: (banner.frame.minX - 6) / win.frame.width, dy: banner.frame.midY / win.frame.height)
        Nits.shot("dtd-start-2a-banner")
        XCTAssertTrue(px.g > px.r + 0.25 && px.g > px.b + 0.15, "the banner row is green, got \(px)")
        XCTAssertLessThan(banner.frame.minY, row("write the proof note").frame.minY, "the banner is on the top row")
        XCTAssertTrue(Nits.wait { Nits.list("starts").count == 1 }, "one /api/start after a left swipe")
        let body = Nits.list("starts")[0]
        XCTAssertEqual(body["id"] as? String, "fx3")
        XCTAssertEqual(body["content"] as? String, "review rent roll (30) [40]")
        XCTAssertEqual(Nits.list("dones").count, 0, "a left swipe completes nothing")
        XCTAssertTrue(app.staticTexts["🧮"].waitForExistence(timeout: 5), "the started row shows the running abacus")
        XCTAssertTrue(banner.waitForNonExistence(timeout: 10), "the banner gives way to the normal running row")
        sleep(1)
        Nits.shot("dtd-start-2-after")
        // The started row is now the first row of the list.
        let first = row("write the proof note")
        XCTAssertLessThan(row("review rent roll").frame.minY, first.frame.minY, "started row floated to the top")
    }

    /// The partial swipe: the start button is the one at the edge.
    func testPartialSwipeRevealsStart() {
        let r = row("call the plumber")
        XCTAssertTrue(r.waitForExistence(timeout: 20), "fixture row")
        let from = r.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: -200, dy: 0)),
                   withVelocity: .slow, thenHoldForDuration: 0.3)
        let start = app.buttons["start now"]
        XCTAssertTrue(start.waitForExistence(timeout: 5), "the edge button reads \"start now\"")
        XCTAssertFalse(app.buttons["start"].exists, "the old bare \"start\" label is gone")
        Nits.shot("dtd-start-3-partial")
        // Task 6jH9VXpHjGJ8ppXc: it is green (Theme.done, 0.13 / 0.62 / 0.33), not the old blue.
        let px = Nits.pixel(start, dx: 0.15, dy: 0.3)
        XCTAssertTrue(px.g > px.r + 0.25 && px.g > px.b + 0.15, "start now is green, got \(px)")
        XCTAssertEqual(Nits.list("starts").count, 0, "a partial swipe sends nothing")
        start.tap()
        XCTAssertTrue(Nits.wait { Nits.list("starts").count == 1 }, "tapping start sends /api/start")
        XCTAssertEqual(Nits.list("starts")[0]["id"] as? String, "fx2")
    }

    /// Task 6jH9VXpHjGJ8ppXc: a slow full left swipe, the finger held at the
    /// far edge for 3 s before it lifts so the host can photograph the row
    /// (`simctl io screenshot`; XCUITest cannot look while it is dragging).
    /// Asserts that nothing is sent while held and one start after the lift.
    func testFullSwipeHoldShowsStartNow() {
        let r = row("review rent roll")
        XCTAssertTrue(r.waitForExistence(timeout: 20), "fixture row")
        sleep(1)
        let width = app.windows.firstMatch.frame.width
        let o = r.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5)).withOffset(CGVector(dx: -r.frame.minX, dy: 0))
        let from = o.withOffset(CGVector(dx: width - 10, dy: 0))
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: -(width - 30), dy: 0)),
                   withVelocity: 200, thenHoldForDuration: 3)
        XCTAssertTrue(Nits.wait { Nits.list("starts").count == 1 }, "one /api/start after the lift")
        XCTAssertEqual(Nits.list("starts")[0]["id"] as? String, "fx3")
        XCTAssertTrue(app.staticTexts["🧮"].waitForExistence(timeout: 5), "the started row shows the running abacus")
        sleep(2)
    }

    /// Task 6hq3wp45gw9vPM5c: slow full swipes both ways, for the screen
    /// recording the host takes while this runs. Asserts only the requests.
    func testSwipeTravelForRecording() {
        let r = row("stretch")
        XCTAssertTrue(r.waitForExistence(timeout: 20), "fixture row")
        sleep(1)
        // Right swipe = done, finger from the left edge to the right edge.
        fullSwipe(r, left: false, velocity: 250)
        XCTAssertTrue(Nits.wait { Nits.list("dones").count == 1 }, "full right swipe sends /api/done")
        XCTAssertEqual(Nits.list("dones")[0]["id"] as? String, "fx4")
        sleep(2)
        // Left swipe = start.
        let r2 = row("read a chapter")
        fullSwipe(r2, left: true, velocity: 250)
        XCTAssertTrue(Nits.wait { Nits.list("starts").count == 1 }, "full left swipe sends /api/start")
        XCTAssertEqual(Nits.list("starts")[0]["id"] as? String, "fx5")
        sleep(2)
    }
}
