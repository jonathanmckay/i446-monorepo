import XCTest

/// What the janus offline queue does today when Ix cannot be reached
/// (2026-12-29, for "airplane mode, cache-only time tracking"). Against
/// ProofUITests/fake_janus_proof.py; its control server (port + 1) takes
/// the main server down and up and injects the two transport faults.
/// Phases C and D assert the DEFECTS observed (a duplicate, a lost entry):
/// they pass while the queue is not exactly-once, and must be inverted when
/// it is made so.
final class JanusOfflineReplayUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["JANUS_E2E_BASE"] ?? "http://127.0.0.1:18163"
    private let shots = ProcessInfo.processInfo.environment["JANUS_E2E_SHOTS"] ?? ""
    private var ctl: String {
        var c = URLComponents(string: base)!; c.port = c.port! + 1; return c.string!
    }
    private var app: XCUIApplication!

    private func launch() {
        app = XCUIApplication()
        app.launchArguments += ["-janus_base", base]
        app.launch()
    }
    @discardableResult private func get(_ path: String) -> [String: Any] {
        guard let data = try? Data(contentsOf: URL(string: ctl + path)!) else { return [:] }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
    }
    private func posts(_ containing: String) -> [[String: Any]] {
        (get("/__state")["posts"] as? [[String: Any]] ?? []).filter {
            (($0["body"] as? [String: Any])?["text"] as? String ?? "").contains(containing) }
    }
    private func entries(_ desc: String) -> [[String: Any]] {
        (get("/__state")["entries"] as? [[String: Any]] ?? []).filter { ($0["desc"] as? String) == desc }
    }
    private func shot(_ name: String) {
        guard !shots.isEmpty else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: shots + "/" + name + ".png"))
    }
    private func text(_ s: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", s)).firstMatch
    }
    private var title: String { text("tracked").label }
    private func type(_ cmd: String) {
        let bar = app.textFields.matching(NSPredicate(format: "placeholderValue CONTAINS %@", "same as the CLI")).firstMatch
        XCTAssertTrue(bar.waitForExistence(timeout: 10), "command bar")
        // The bar takes focus by itself 350 ms after launch; tap only if it has not.
        for _ in 0..<5 {
            if (bar.value(forKey: "hasKeyboardFocus") as? Bool) == true { break }
            bar.tap(); usleep(800_000)
        }
        bar.typeText(cmd + "\n")
    }
    private func wait(_ seconds: TimeInterval, until ok: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end { if ok() { return true }; usleep(300_000) }
        return ok()
    }

    func testQueueAndReplay() throws {
        continueAfterFailure = true
        try XCTSkipUnless((get("/__state")["fixture"] as? String) == "running", "needs fake_janus_proof.py")
        get("/up")
        launch()
        XCTAssertTrue(text("▶ write memo").waitForExistence(timeout: 30), "running timer card, server up")

        // ── A. Ix unreachable: two typed entries queue, the screen carries on ──
        get("/down")
        type("coffee")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "first write queued: \(title)")
        XCTAssertTrue(text("▶ coffee").waitForExistence(timeout: 5), "the new timer shows as running while unreachable")
        type("tea 0100-0115")
        XCTAssertTrue(wait(10) { self.title.contains("⇡2") }, "second write queued: \(title)")
        sleep(1)
        shot("offline-A1-two-queued")
        XCTAssertEqual((get("/__state")["posts"] as? [Any])?.count, 0, "nothing reached the server while it was down")
        get("/up")
        app.terminate(); launch()                 // a relaunch: the queue is on disk
        XCTAssertTrue(wait(30) { !self.posts("tea").isEmpty }, "queue replayed after reconnect")
        XCTAssertTrue(wait(15) { self.text("tracked").exists && !self.title.contains("⇡") }, "queue drained: \(title)")
        sleep(2)
        shot("offline-A2-replayed")
        XCTAssertEqual(posts("coffee").count, 1, "coffee sent once")
        XCTAssertEqual(posts("tea").count, 1, "tea sent once")
        XCTAssertEqual(entries("coffee").count, 1, "coffee exists once")
        XCTAssertEqual(entries("tea").count, 1, "tea exists once")
        let sentCoffee = (posts("coffee").first?["body"] as? [String: Any])?["text"] as? String ?? ""
        XCTAssertNotNil(sentCoffee.range(of: #"^\d{4} coffee$"#, options: .regularExpression),
                        "replayed with its typed-at start pinned: \(sentCoffee)")
        XCTAssertTrue(entries("coffee").first?["stop"] is NSNull, "coffee is the running timer")
        XCTAssertFalse(entries("write memo").first?["stop"] is NSNull, "the earlier timer was closed at coffee's start")

        // ── B. Unreachable again: stopping the running timer is refused, not queued ──
        get("/down")
        XCTAssertTrue(text("▶ coffee").waitForExistence(timeout: 10))
        app.buttons["checkmark.circle.fill"].tap()
        let refused = text("unreachable").waitForExistence(timeout: 8)
        shot("offline-B-stop-refused")
        XCTAssertTrue(refused, "GAP: a stop with Ix unreachable shows an error")
        XCTAssertFalse(title.contains("⇡"), "GAP: and it is not queued: \(title)")

        // ── C. DEFECT: answer lost after the server did the write → a duplicate ──
        sleep(4)
        type("juice 0200-0215")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "juice queued: \(title)")
        get("/__mode?hang=1"); get("/up")
        app.terminate(); launch()                 // replay 1: processed, answer held 50 s, client gives up at 45 s
        XCTAssertTrue(wait(20) { self.posts("juice").count == 1 }, "juice reached the server")
        XCTAssertEqual(entries("juice").count, 1, "the server created juice")
        sleep(52)
        shot("offline-C1-after-timeout")
        app.terminate(); launch()                 // replay 2
        XCTAssertTrue(wait(30) { self.posts("juice").count == 2 }, "juice sent a second time")
        sleep(2)
        XCTAssertEqual(entries("juice").count, 2, "DEFECT observed: the timed-out write was replayed, two juice entries")

        // ── D. DEFECT: connection cut before the server saw the write → the entry is lost ──
        XCTAssertTrue(wait(15) { self.text("tracked").exists && !self.title.contains("⇡") }, "queue drained: \(title)")
        get("/down")
        type("soda 0300-0315")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "soda queued: \(title)")
        get("/__mode?reset=1"); get("/up")
        app.terminate(); launch()
        XCTAssertTrue(wait(30) { self.posts("soda").count == 1 }, "soda attempted once")
        _ = text("sync refused").waitForExistence(timeout: 5)
        shot("offline-D-dropped")
        sleep(3)
        app.terminate(); launch()                 // a later launch has nothing left to send
        XCTAssertTrue(text("tracked").waitForExistence(timeout: 20))
        sleep(4)
        XCTAssertFalse(title.contains("⇡"), "queue is empty: \(title)")
        XCTAssertEqual(posts("soda").count, 1, "never retried")
        XCTAssertEqual(entries("soda").count, 0, "DEFECT observed: the soda entry was dropped and never created")
    }
}
