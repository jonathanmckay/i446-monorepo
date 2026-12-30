import XCTest

/// End-to-end check of the watch's two voice paths (2026-12-29, Todoist
/// 6jGjVHPWGFFRwFcc): the -1t / -1l mic describes the last two hours, the
/// goal mic sets the current block's goals. Runs on a watchOS Simulator
/// against a throwaway server that speaks tools/watch/neg1n_status.py's API
/// with Toggl, Todoist and the build order stubbed, and reports what it
/// received and would have written at /__state. Nothing reaches Ix.
///
/// The simulator has no microphone. NEON_E2E_VOICE (DEBUG simulator hook in
/// Watch/App/Views.swift, VoiceLink) is "what was said": tapping a mic row
/// hands that string to the same handler the system input sheet's onSubmit
/// calls. The sheet itself, and speech, are what this test does not cover.
final class NeonWatchVoiceUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["NEON_E2E_FAKE"] ?? "http://127.0.0.1:18431"
    private let shots = ProcessInfo.processInfo.environment["NEON_E2E_SHOTS"] ?? ""
    private var app: XCUIApplication!

    // MARK: server

    private func http(_ method: String, _ path: String, _ json: [String: Any]? = nil) -> [String: Any] {
        var req = URLRequest(url: URL(string: base + path)!)
        req.httpMethod = method
        req.timeoutInterval = 5
        if let json { req.httpBody = try? JSONSerialization.data(withJSONObject: json) }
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
    private func rows(_ key: String) -> [[String: Any]] { state()[key] as? [[String: Any]] ?? [] }

    // MARK: screen

    private func shot(_ name: String) {
        let png = XCUIScreen.main.screenshot().pngRepresentation
        let a = XCTAttachment(data: png, uniformTypeIdentifier: "public.png")
        a.name = name; a.lifetime = .keepAlways
        add(a)
        if !shots.isEmpty { try? png.write(to: URL(fileURLWithPath: shots + "/" + name + ".png")) }
    }
    private func element(_ format: String, _ arg: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: format, arg)).firstMatch
    }
    private func labelled(_ text: String) -> XCUIElement { element("label CONTAINS %@", text) }
    /// The toast: one line over the bottom of the screen.
    private func toast(_ prefix: String, timeout: TimeInterval = 20) -> XCUIElement {
        let t = element("label BEGINSWITH %@", prefix)
        XCTAssertTrue(t.waitForExistence(timeout: timeout), "the watch shows a line starting \"\(prefix)\"")
        return t
    }

    /// Launches with `said` as the dictated text and opens the ritual list.
    private func open(saying said: String?, appBase: String? = nil) {
        app = XCUIApplication()
        app.launchEnvironment["NEON_E2E_BASE"] = appBase ?? (base + "/neg1n")
        if let said { app.launchEnvironment["NEON_E2E_VOICE"] = said }
        app.launch()
        // Any element type: once a status is cached the home row is one button with no text child.
        let home = element("label BEGINSWITH %@", "-1n")
        if !home.waitForExistence(timeout: 15) {
            for label in ["Allow", "Don’t Allow", "Don't Allow"] {
                let b = XCUIApplication(bundleIdentifier: "com.apple.Carousel").buttons[label]
                if b.exists { b.tap(); break }
            }
        }
        XCTAssertTrue(home.waitForExistence(timeout: 15), "home screen with the -1n row")
        home.tap()
    }

    override func setUp() {
        continueAfterFailure = false
        XCTAssertEqual(http("POST", "/__reset")["ok"] as? Bool, true, "the proof server is listening on \(base)")
    }

    private let described = "worked on the reorg draft for about an hour then lunch with the kids"

    /// Path A: tap the -1t row's mic, "say" two activities. The server gets
    /// the words once, with a nonce; its stubbed Toggl gains fills only in
    /// the block's holes; the watch shows the server's line.
    func test1_describeLastTwoHoursFromTheTimeLogRow() {
        open(saying: described)
        let row = labelled("-1t")
        XCTAssertTrue(row.waitForExistence(timeout: 15), "the -1t row, from the server's status")
        shot("1-list-with-mics")
        row.tap()
        let line = toast("logged 3:")
        shot("2-describe-confirmation")
        XCTAssertEqual(line.label, "logged 3: reorg draft 60m, lunch with the kids 15m")

        let s = state()
        let sent = (s["requests"] as? [[String: Any]] ?? []).filter { $0["path"] as? String == "/api/neg1n/describe" }
        XCTAssertEqual(sent.count, 1, "one describe request")
        XCTAssertEqual(sent.first?["authorised"] as? Bool, true)
        let body = sent.first?["body"] as? [String: Any]
        XCTAssertEqual(body?["text"] as? String, described)
        XCTAssertFalse((body?["nonce"] as? String ?? "").isEmpty, "the request carries a nonce")
        let made = s["toggl_created"] as? [[String: Any]] ?? []
        XCTAssertEqual(made.compactMap { $0["desc"] as? String }, ["reorg draft", "reorg draft", "lunch with the kids"])
        XCTAssertEqual(made.last?["project"] as? String, "xk87", "the kids' lunch is family time")
        XCTAssertTrue(made.allSatisfy { !($0["project"] as? String ?? "").isEmpty }, "a project on every entry")
        XCTAssertTrue(made.allSatisfy { ($0["tags"] as? [String] ?? []).contains("😈") }, "every fill carries the agent tag")
        XCTAssertEqual(s["toggl_overlaps"] as? Int, 0, "no entry overlaps another")
        XCTAssertEqual((s["completions"] as? [Any])?.count, 0, "describing does not complete the ritual")
        XCTAssertEqual(s["foreign_token"] as? Bool, false, "no real token was sent")
        XCTAssertEqual((s["outbound_blocked"] as? [Any])?.count, 0, "the server tried no outside call")
        XCTAssertTrue(labelled("-1t").exists, "the -1t row is still listed")
    }

    /// Path B: -1g is done in the fixture, so its mic sits at the foot of the
    /// list as "goals". The words go through the goal route (/-1g's script).
    func test2_goalsForTheCurrentBlockFromTheFootMic() {
        let said = "finish the reorg draft, call the tenant about renewal"
        open(saying: said)
        XCTAssertTrue(labelled("-1t").waitForExistence(timeout: 15), "the ritual list")
        let mic = labelled("goals")
        for _ in 0..<4 where !mic.exists {                    // the foot of the list is below the fold
            let from = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.8))
            from.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3)))
        }
        shot("3a-foot-mic")
        XCTAssertTrue(mic.waitForExistence(timeout: 5), "the goals mic at the foot of the list")
        mic.tap()
        let line = element("label ENDSWITH %@", ": 2 goals set")
        XCTAssertTrue(line.waitForExistence(timeout: 20), "the watch shows \"<block>: 2 goals set\"")
        shot("3b-goal-confirmation")

        let s = state()
        XCTAssertEqual((s["goals"] as? [[String: Any]])?.compactMap { $0["text"] as? String }, [said])
        let block = (s["build_order_block"] as? [String] ?? []).joined(separator: "\n")
        XCTAssertTrue(block.contains("- [ ] finish the reorg draft {10}"), "build order (scratch) holds goal 1: \(block)")
        XCTAssertTrue(block.contains("- [ ] call the tenant about renewal {10}"), "build order (scratch) holds goal 2")
        let created = rows("todoist_calls").filter { $0["method"] as? String == "create_task" }
        XCTAssertEqual(created.compactMap { $0["content"] as? String },
                       ["finish the reorg draft {10}", "call the tenant about renewal {10}"])
        XCTAssertTrue(created.allSatisfy { ($0["labels"] as? [String] ?? []).contains("#-1g") }, "#-1g on every goal")
        XCTAssertEqual((s["toggl_created"] as? [Any])?.count, 0, "goals write no time entry")
        XCTAssertEqual((s["outbound_blocked"] as? [Any])?.count, 0)
    }

    /// Words that name clock times are not placed by rule: saved for the next
    /// -1t sweep, and the watch says so.
    func test3_aDescriptionWithClockTimesIsSavedNotLogged() {
        open(saying: "taxes from 9 to 10:30 then a call with mom at 11")
        let row = labelled("-1t")
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        row.tap()
        XCTAssertEqual(toast("saved for -1t").label, "saved for -1t: names a clock time")
        shot("4-saved-for-sweep")
        let s = state()
        XCTAssertEqual((s["toggl_created"] as? [Any])?.count, 0, "nothing written to Toggl")
        XCTAssertEqual(rows("voice_store").compactMap { $0["state"] as? String }, ["saved"], "kept for the sweep")
    }

    /// The server fails once (503). The watch keeps the words in a retry row;
    /// tapping it resends the same nonce, and the fills are written once.
    func test4_aFailedSendIsKeptAndRetriedWithTheSameNonce() {
        open(saying: described)
        let row = labelled("-1t")
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        XCTAssertEqual(http("POST", "/__fail", ["n": 1])["ok"] as? Bool, true)
        row.tap()
        _ = toast("Ix refused (503)")
        let retry = labelled("retry: worked on the reorg")
        XCTAssertTrue(retry.waitForExistence(timeout: 5), "a retry row holds the words")
        shot("5-failed-with-retry-row")
        XCTAssertEqual((state()["toggl_created"] as? [Any])?.count, 0)
        sleep(6)   // let the failure toast clear
        retry.tap()
        XCTAssertEqual(toast("logged 3:").label, "logged 3: reorg draft 60m, lunch with the kids 15m")
        let gone = NSPredicate(format: "exists == false")
        XCTAssertEqual(XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: gone, object: retry)], timeout: 5),
                       .completed, "the retry row leaves once the server confirms")
        let s = state()
        let nonces = (s["describes"] as? [[String: Any]] ?? []).compactMap { $0["nonce"] as? String }
        XCTAssertEqual(nonces.count, 2, "two describe requests")
        XCTAssertEqual(Set(nonces).count, 1, "both carry the same nonce")
        XCTAssertEqual((s["toggl_created"] as? [Any])?.count, 3, "written once")
        XCTAssertEqual(s["toggl_overlaps"] as? Int, 0)
    }

    /// Nothing listening: the same words every other failed write uses, and
    /// the text is kept.
    func test5_unreachableServerSaysSoAndKeepsTheWords() {
        open(saying: described, appBase: "http://127.0.0.1:18439/neg1n")   // no listener
        let mic = labelled("last 2h")
        XCTAssertTrue(mic.waitForExistence(timeout: 15), "with no status, the describe mic is at the foot of the list")
        mic.tap()
        _ = toast("Ix unreachable")
        XCTAssertTrue(labelled("retry: worked on the reorg").waitForExistence(timeout: 5), "a retry row holds the words")
        shot("6-unreachable")
        XCTAssertEqual((state()["requests"] as? [Any])?.count, 0, "nothing reached the proof server")
    }

    /// Without the hook, as on the wrist: the mic row opens the system text
    /// input sheet (dictation, scribble, keyboard). Typed there and confirmed
    /// with Done, the words take the real TextFieldLink onSubmit path.
    func test6_theSystemInputSheetSubmitsWhatWasEntered() {
        open(saying: nil)
        let row = labelled("-1t")
        XCTAssertTrue(row.waitForExistence(timeout: 15))
        row.tap()
        let field = app.textViews.firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 10), "the system input sheet, prompt \"last 2 hours\"")
        shot("7-system-input-sheet")
        XCTAssertEqual((state()["describes"] as? [Any])?.count, 0, "opening the sheet sends nothing")
        field.typeText("reorg draft then lunch with the kids")
        shot("8-system-input-typed")
        app.buttons["Done"].tap()
        // No lengths were given, so the two activities share the 75 free minutes.
        XCTAssertEqual(toast("logged 3:").label, "logged 3: reorg draft 37m, lunch with the kids 38m")
        shot("9-system-input-confirmation")
        let s = state()
        XCTAssertEqual((s["describes"] as? [[String: Any]])?.compactMap { $0["text"] as? String },
                       ["reorg draft then lunch with the kids"])
        XCTAssertEqual((s["toggl_created"] as? [Any])?.count, 3)
        XCTAssertEqual(s["toggl_overlaps"] as? Int, 0)
    }
}
