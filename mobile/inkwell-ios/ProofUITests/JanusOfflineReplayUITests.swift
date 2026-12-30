import XCTest

/// janus airplane mode, end to end (2026-12-29, JM: "airplane mode triggered
/// by >80mph and no internet where everything is a cache but it behaves as
/// if connected ... really it's just time tracking"). Against
/// ProofUITests/fake_janus_proof.py: the real tools/janus/mobile.py over an
/// in-memory Toggl. Its control server (port + 1) takes the main server down
/// and up and injects transport faults.
///
/// What must hold: with no usable internet the app goes offline by itself,
/// starts / stops / edits carry on from the phone's copy, and when the
/// server is back every queued write lands exactly once, whether its first
/// answer timed out, the connection was cut before the server saw it, or it
/// was cut after the server did it.
final class JanusOfflineReplayUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["JANUS_E2E_BASE"] ?? "http://127.0.0.1:18163"
    private let shots = ProcessInfo.processInfo.environment["JANUS_E2E_SHOTS"] ?? ""
    private var ctl: String {
        var c = URLComponents(string: base)!; c.port = c.port! + 1; return c.string!
    }
    private var app: XCUIApplication!

    /// `-janus_location_off`: no permission alert over the app. `-dtd_base`:
    /// the foreground "where" beacon stays on this machine.
    private func launch(_ extra: [String] = []) {
        app = XCUIApplication()
        app.launchArguments += ["-janus_base", base, "-janus_location_off", "YES",
                                "-dtd_base", "http://127.0.0.1:9"] + extra
        app.launch()
    }
    @discardableResult private func get(_ path: String) -> [String: Any] {
        guard let data = try? Data(contentsOf: URL(string: ctl + path)!) else { return [:] }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
    }
    private var allPosts: [[String: Any]] { self.get("/__state")["posts"] as? [[String: Any]] ?? [] }
    private var allGets: [[String: Any]] {
        (self.get("/__state")["gets"] as? [[String: Any]] ?? []).filter { !(($0["path"] as? String) ?? "").hasPrefix("/api/neon") }
    }
    /// POSTs whose text or description mentions `s`.
    private func posts(_ s: String) -> [[String: Any]] {
        allPosts.filter {
            let b = $0["body"] as? [String: Any] ?? [:]
            return ((b["text"] as? String) ?? "").contains(s) || ((b["desc"] as? String) ?? "").contains(s)
        }
    }
    private func body(_ p: [String: Any]) -> [String: Any] { p["body"] as? [String: Any] ?? [:] }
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
    private var title: String { text("tracked").exists ? text("tracked").label : "" }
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
    private var offline: Bool { title.contains("✈") }
    private var drained: Bool { let t = title; return !t.isEmpty && !t.contains("⇡") && !t.contains("✈") }
    /// Server down, and the app has noticed by itself (its probe, ≤ 20 s apart).
    private func goDark(_ why: String) {
        get("/down")
        XCTAssertTrue(wait(40) { self.offline }, "\(why): the app went offline by itself when the server stopped answering: \(title)")
    }

    func testQueueAndReplay() throws {
        continueAfterFailure = true
        try XCTSkipUnless((get("/__state")["fixture"] as? String) == "running", "needs fake_janus_proof.py")
        get("/up")
        launch()
        XCTAssertTrue(text("▶ write memo").waitForExistence(timeout: 30), "running timer card, server up")
        XCTAssertFalse(offline, "online at the start: \(title)")
        let posts0 = allPosts.count

        // ── A. No usable internet (iOS still has a path): offline by itself; an
        //       edit, a start, a range, a stop and another start all carry on ──
        goDark("A")
        XCTAssertTrue(text("offline · time tracking is kept here").exists, "the status line says so")
        shot("A1-went-offline")
        (app.buttons["timer-edit"].exists ? app.buttons["timer-edit"] : app.buttons["pencil"]).tap()
        let desc = app.textFields["description"]
        XCTAssertTrue(desc.waitForExistence(timeout: 5), "edit sheet opens offline")
        desc.tap()
        desc.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 12) + "write memo v2")
        app.buttons["save"].tap()
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "the edit is queued: \(title)")
        XCTAssertTrue(text("▶ write memo v2").waitForExistence(timeout: 5), "and shows at once")
        type("coffee")
        XCTAssertTrue(text("⇡ coffee").waitForExistence(timeout: 10), "a timer started offline runs on screen")
        XCTAssertTrue(wait(5) { self.title.contains("⇡2") }, "the old timer's stop is queued: \(title)")
        type("tea 0100-0115")
        XCTAssertTrue(wait(10) { self.title.contains("⇡3") }, "a typed range is queued: \(title)")
        sleep(62)                                 // coffee must run a minute to be worth an entry
        app.buttons["checkmark.circle.fill"].tap()
        XCTAssertTrue(wait(10) { self.title.contains("⇡4") }, "stopping the offline timer queues its entry: \(title)")
        type("milk")
        XCTAssertTrue(text("⇡ milk").waitForExistence(timeout: 10), "a second offline timer runs")
        sleep(1)
        shot("A2-offline-work")
        XCTAssertEqual(allPosts.count, posts0, "nothing reached the server while it was down")
        get("/up")                                // no relaunch: the probe finds the server and the queue goes out
        XCTAssertTrue(wait(60) { self.drained }, "back online and the queue drained by itself: \(title)")
        XCTAssertTrue(text("▶ milk").waitForExistence(timeout: 20), "milk is now the server's running timer")
        sleep(3)
        shot("A3-replayed")
        let a = Array(allPosts.dropFirst(posts0))
        XCTAssertEqual(a.map { $0["path"] as? String ?? "" },
                       ["/api/edit", "/api/edit", "/api/run", "/api/fill", "/api/fill"], "five writes, in the order made")
        XCTAssertTrue(a.allSatisfy { ($0["fate"] as? String) == "ok" && ($0["replayed"] as? Bool) == false }, "each sent once")
        let cids = a.compactMap { self.body($0)["client_id"] as? String }
        XCTAssertEqual(Set(cids).count, 5, "each write carries its own client_id: \(cids)")
        XCTAssertEqual(body(a[1])["desc"] as? String, "write memo v2", "the queued stop carries the queued edit, not the old name")
        XCTAssertEqual(entries("write memo").count, 0, "the edit landed")
        XCTAssertEqual(entries("write memo v2").count, 1)
        XCTAssertFalse(entries("write memo v2").first?["stop"] is NSNull, "the first timer was stopped when coffee started")
        XCTAssertEqual(entries("coffee").count, 1, "coffee exists once")
        XCTAssertFalse(entries("coffee").first?["stop"] is NSNull, "and is closed")
        XCTAssertEqual(entries("tea").count, 1, "tea exists once")
        XCTAssertEqual(entries("milk").count, 1, "milk exists once")
        XCTAssertTrue(entries("milk").first?["stop"] is NSNull, "and is the running timer")

        // ── B. The forced switch, server UP: nothing is sent at all ──
        let (p1, g1) = (allPosts.count, allGets.count)
        app.terminate(); launch(["-janus_force_airplane", "YES"])
        XCTAssertTrue(wait(20) { self.offline }, "forced airplane mode: \(title)")
        XCTAssertTrue(text("▶ milk").waitForExistence(timeout: 10), "the kept copy of the day is on screen")
        type("juice 0200-0215")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "juice queued: \(title)")
        sleep(62)                                 // times are HH:MM: a stop in milk's own first minute is refused ("end must be after start")
        app.buttons["checkmark.circle.fill"].tap()
        XCTAssertTrue(wait(10) { self.title.contains("⇡2") }, "stopping the server's timer offline is queued: \(title)")
        XCTAssertFalse(app.buttons["checkmark.circle.fill"].waitForExistence(timeout: 2), "and the timer card is gone")
        sleep(3)
        shot("B-forced-airplane")
        XCTAssertEqual(allPosts.count, p1, "forced: no write reached the server though it is up")
        XCTAssertEqual(allGets.count, g1, "forced: no timeline read or probe either")

        // ── C. The answer is lost after the server did the write (timeout) ──
        get("/__mode?hang=1")
        app.terminate(); launch()                 // replay 1: processed, answer held 50 s, the phone gives up at 45 s
        XCTAssertTrue(wait(30) { self.posts("juice").count == 1 }, "juice reached the server")
        XCTAssertTrue(wait(5) { self.entries("juice").count == 1 }, "the server created juice")
        XCTAssertTrue(wait(110) { self.posts("juice").count == 2 && self.drained }, "sent again by itself, queue drained: \(title)")
        sleep(2)
        shot("C-timeout-replayed")
        XCTAssertEqual(posts("juice").map { $0["fate"] as? String ?? "" }, ["processed-then-hung", "ok"])
        XCTAssertEqual(posts("juice").last?["replayed"] as? Bool, true, "the second send was answered from the ledger")
        XCTAssertEqual(Set(posts("juice").compactMap { self.body($0)["client_id"] as? String }).count, 1, "same client_id both times")
        XCTAssertEqual(entries("juice").count, 1, "timeout then replay: exactly one juice")
        XCTAssertFalse(entries("milk").first?["stop"] is NSNull, "the queued stop behind it landed")
        XCTAssertEqual(entries("milk").count, 1)

        // ── D. The connection is cut before the server sees the write ──
        goDark("D")
        type("soda 0300-0315")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "soda queued: \(title)")
        get("/__mode?reset=1"); get("/up")
        XCTAssertTrue(wait(90) { self.entries("soda").count == 1 && self.drained }, "soda landed after the cut: \(title)")
        shot("D-cut-before-retried")
        XCTAssertEqual(posts("soda").map { $0["fate"] as? String ?? "" }, ["reset-before-processing", "ok"])
        XCTAssertEqual(posts("soda").last?["replayed"] as? Bool, false, "the server had never seen it: it ran now")
        XCTAssertEqual(entries("soda").count, 1, "cut before processing: exactly one soda, not lost")

        // ── E. The connection is cut after the server did the write ──
        goDark("E")
        type("wine 0400-0415")
        XCTAssertTrue(wait(10) { self.title.contains("⇡1") }, "wine queued: \(title)")
        get("/__mode?cutafter=1"); get("/up")
        XCTAssertTrue(wait(90) { self.posts("wine").count == 2 && self.drained }, "wine sent again: \(title)")
        XCTAssertEqual(posts("wine").map { $0["fate"] as? String ?? "" }, ["processed-then-cut", "ok"])
        XCTAssertEqual(posts("wine").last?["replayed"] as? Bool, true)
        XCTAssertEqual(entries("wine").count, 1, "cut after processing: exactly one wine")

        // ── F. Online all along, the answer to a direct write is lost ──
        get("/__mode?cutafter=1")
        type("beer 0500-0515")
        XCTAssertTrue(wait(90) { self.posts("beer").count == 2 && self.drained }, "beer queued under its id and sent again: \(title)")
        shot("F-direct-write-retried")
        XCTAssertEqual(posts("beer").last?["replayed"] as? Bool, true)
        XCTAssertEqual(Set(posts("beer").compactMap { self.body($0)["client_id"] as? String }).count, 1,
                       "the direct attempt and the queued retry are one write to the server")
        XCTAssertEqual(entries("beer").count, 1, "online, answer lost: exactly one beer")

        // ── G. Speed: over 80 mph alone is not offline; with no internet it is,
        //       and one good probe is not enough to come back ──
        app.terminate(); launch(["-janus_force_speed_mph", "500"])
        XCTAssertTrue(text("tracked").waitForExistence(timeout: 20))
        sleep(13)                                 // one fast-tempo probe has run
        XCTAssertFalse(offline, "500 mph with a working server: still online: \(title)")
        get("/down")
        XCTAssertTrue(wait(30) { self.title.contains("✈ 80+") }, "fast and no internet: airplane mode, marked 80+: \(title)")
        let dark = Date()
        shot("G-fast-offline")
        get("/up")
        _ = wait(75 - Date().timeIntervalSince(dark)) { false }
        XCTAssertTrue(offline, "75 s on, one good probe behind it: still offline: \(title)")
        XCTAssertTrue(wait(80) { self.drained }, "the second good probe ends it: \(title)")

        // ── The day on the server: one of each, none lost ──
        for d in ["write memo v2", "coffee", "tea", "milk", "juice", "soda", "wine", "beer"] {
            XCTAssertEqual(entries(d).count, 1, "\(d): exactly one entry")
        }
        // "blocked" lists what the fake refused to let out (mobile.py asking
        // the Excel daemon over ssh); a failed fault injection would be there too.
        let blocked = (get("/__state")["blocked"] as? [[Any]] ?? []).compactMap { $0.first as? String }
        XCTAssertFalse(blocked.contains("reset-failed"), "every injected cut was really cut")
        XCTAssertFalse(blocked.contains("connect"), "no outbound connection was attempted: \(blocked)")
    }
}
