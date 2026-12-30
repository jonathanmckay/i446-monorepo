import XCTest

/// End-to-end check that a ritual row completes on ONE rightward swipe with
/// no confirm tap (2026-12-29, Todoist 6jGjVHVHqMx7G2P6), on a watchOS
/// Simulator against UITests/fake_neg1n.py, which records every request at
/// /__state. The app is pointed there by NEON_E2E_BASE (DEBUG simulator hook
/// in Watch/Shared/NeonSync.swift); nothing reaches Ix.
///
/// The only taps are before the swipe (the notification prompt, if it shows,
/// and the home row that opens the ritual list). From the swipe to the last
/// assertion each test synthesizes no touch at all.
final class NeonWatchSwipeUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["NEON_E2E_FAKE"] ?? "http://127.0.0.1:5598"
    private let shots = ProcessInfo.processInfo.environment["NEON_E2E_SHOTS"] ?? ""
    private var app: XCUIApplication!

    private let prayer = "سمش", ibx = "-1ibx", timelog = "-1t"

    // MARK: fake server

    private func http(_ method: String, _ path: String) -> [String: Any] {
        var req = URLRequest(url: URL(string: base + path)!)
        req.httpMethod = method
        req.timeoutInterval = 5
        var out: [String: Any] = [:]
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            if let data, let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] { out = j }
            done.signal()
        }.resume()
        done.wait()
        return out
    }
    private func state() -> [String: Any] { http("GET", "/__state") }
    private func completedTags() -> [String] {
        (state()["completions"] as? [[String: Any]] ?? []).compactMap { $0["tag"] as? String }
    }
    /// Polls until the fake has `count` completions or `timeout` passes.
    private func waitForCompletions(_ count: Int, timeout: TimeInterval) {
        let deadline = Date().addingTimeInterval(timeout)
        while completedTags().count < count && Date() < deadline { usleep(200_000) }
    }

    // MARK: screen

    private func shot(_ name: String) {
        let png = XCUIScreen.main.screenshot().pngRepresentation
        let a = XCTAttachment(data: png, uniformTypeIdentifier: "public.png")
        a.name = name; a.lifetime = .keepAlways
        add(a)
        if !shots.isEmpty { try? png.write(to: URL(fileURLWithPath: shots + "/" + name + ".png")) }
    }
    private func row(_ tag: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", tag)).firstMatch
    }
    /// One rightward drag of `dx` points (and `dy` down) starting near the
    /// row's left edge, held for `hold` seconds before the finger lifts.
    private func drag(_ tag: String, dx: CGFloat, dy: CGFloat = 0, hold: TimeInterval, during: (() -> Void)? = nil) {
        let from = row(tag).coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.5))
        if let during {
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.6 + hold / 2) { during() }
        }
        from.press(forDuration: 0.1, thenDragTo: from.withOffset(CGVector(dx: dx, dy: dy)),
                   withVelocity: .slow, thenHoldForDuration: hold)
    }

    override func setUp() {
        continueAfterFailure = false
        XCTAssertEqual(http("POST", "/__reset")["ok"] as? Bool, true, "fake_neg1n.py is listening on \(base)")
        app = XCUIApplication()
        app.launchEnvironment["NEON_E2E_BASE"] = base + "/neg1n"
        app.launch()
        // Setup taps, all before any swipe: the first-launch notification
        // prompt, then the home row that opens the ritual list.
        // Any element type: on watchOS 27 the home row is one button with no text child.
        let home = app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@", "-1n")).firstMatch
        if !home.waitForExistence(timeout: 15) {
            for label in ["Allow", "Don’t Allow", "Don't Allow"] {
                let b = XCUIApplication(bundleIdentifier: "com.apple.Carousel").buttons[label]
                if b.exists { b.tap(); break }
            }
        }
        XCTAssertTrue(home.waitForExistence(timeout: 15), "home screen with the -1n row")
        home.tap()
        XCTAssertTrue(row(prayer).waitForExistence(timeout: 15), "ritual list shows row A (\(prayer)) from the fake's status")
        XCTAssertTrue(row(ibx).exists, "row B (\(ibx)) shown")
        XCTAssertTrue(row(timelog).exists, "row C (\(timelog)) shown")
        XCTAssertEqual(completedTags(), [], "nothing completed before the swipe")
    }

    /// After a completion: exactly `tag` reached the server, its row is gone,
    /// the others stay, and that is still true after the app's 3 s re-fetch.
    private func assertOnlyCompleted(_ tag: String, untouched: [String]) {
        waitForCompletions(1, timeout: 10)
        XCTAssertEqual(completedTags(), [tag], "the fake received exactly one completion, for \(tag)")
        let gone = NSPredicate(format: "exists == false")
        XCTAssertEqual(XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: gone, object: row(tag))], timeout: 5),
                       .completed, "row \(tag) left the list")
        for t in untouched { XCTAssertTrue(row(t).exists, "row \(t) still listed") }
        sleep(6)   // past the app's reconcile re-fetch
        XCTAssertEqual(completedTags(), [tag], "still exactly one completion after the re-fetch")
        XCTAssertFalse(row(tag).exists, "row \(tag) stays gone")
        for t in untouched { XCTAssertTrue(row(t).exists, "row \(t) still listed after the re-fetch") }
        let s = state()
        XCTAssertEqual(s["not_done"] as? [String], untouched, "server side: only \(tag) moved to done")
        XCTAssertEqual(s["foreign_token"] as? Bool, false, "no real token was sent to the fake")
        let body = (s["completions"] as? [[String: Any]])?.first?["body"] as? [String: Any]
        XCTAssertEqual(body?["tag"] as? String, tag)
        XCTAssertEqual(body?["async"] as? Bool, true)
    }

    /// One slow rightward drag of 80 pt (past the 56 pt commit distance, short
    /// of the 96 pt full swipe), held, then released. No tap follows.
    func test1_oneDragCompletesRowA() {
        shot("1-before")
        drag(prayer, dx: 80, hold: 2.0) { self.shot("2-mid-swipe") }
        assertOnlyCompleted(prayer, untouched: [ibx, timelog])
        shot("3-after")
    }

    /// A quick flick on another row: 80 pt at XCUITest's fast velocity, finger
    /// lifted at once. No tap. (XCUITest's stock swipeRight() is not used: on
    /// the watchOS 27.3 Simulator it completed nothing, at either velocity,
    /// while explicit flicks of 60, 80 and 120 pt all did, 2026-12-29.)
    func test2_quickFlickCompletesRowB() {
        let from = row(ibx).coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.5))
        from.press(forDuration: 0.05, thenDragTo: from.withOffset(CGVector(dx: 80, dy: 0)),
                   withVelocity: .fast, thenHoldForDuration: 0)
        assertOnlyCompleted(ibx, untouched: [prayer, timelog])
        shot("4-after-flick")
    }

    /// Below the threshold, or not mostly horizontal, completes nothing.
    func test3_shortOrDiagonalDragCompletesNothing() {
        drag(prayer, dx: 30, hold: 0.8)            // short: under 56 pt, no flick
        sleep(2)
        XCTAssertEqual(completedTags(), [], "a 30 pt drag completes nothing")
        drag(prayer, dx: 70, dy: 50, hold: 0.8)    // far enough, but diagonal (dx < 2·dy)
        sleep(2)
        XCTAssertEqual(completedTags(), [], "a diagonal drag completes nothing")
        row(prayer).swipeLeft()                    // wrong way
        sleep(2)
        XCTAssertEqual(completedTags(), [], "a leftward swipe completes nothing")
        for t in [prayer, ibx, timelog] { XCTAssertTrue(row(t).exists, "row \(t) still listed") }
        XCTAssertEqual(state()["not_done"] as? [String], [prayer, ibx, timelog])
        shot("5-after-non-swipes")
    }
}
