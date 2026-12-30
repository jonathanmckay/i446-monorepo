import XCTest

final class JanusRunningEditUITests: XCTestCase {
    private let base = ProcessInfo.processInfo.environment["JANUS_E2E_BASE"] ?? "http://127.0.0.1:18163"
    private let shots = ProcessInfo.processInfo.environment["JANUS_E2E_SHOTS"] ?? ""
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = true
        app = XCUIApplication()
        app.launchArguments += ["-janus_base", base]
        app.launch()
    }
    private func shot(_ name: String) {
        guard !shots.isEmpty else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: shots + "/" + name + ".png"))
    }
    private func dump(_ name: String) {
        guard !shots.isEmpty else { return }
        try? app.debugDescription.write(toFile: shots + "/" + name + ".txt", atomically: true, encoding: .utf8)
    }
    func testRepro() {
        let card = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "▶ write memo")).firstMatch
        XCTAssertTrue(card.waitForExistence(timeout: 30))
        sleep(2)
        shot("repro-0-launch"); dump("repro-0-launch")
    }
}
