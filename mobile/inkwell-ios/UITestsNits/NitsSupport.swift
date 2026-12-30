import XCTest

/// Shared plumbing for the proof tests (2026-12-29) against
/// UITestsNits/fake_nits.py. Simulator only: the runner reads 127.0.0.1 and
/// writes screenshots to a host folder.
enum Nits {
    static let base = ProcessInfo.processInfo.environment["NITS_BASE"] ?? "http://127.0.0.1:18411"
    static let shots = ProcessInfo.processInfo.environment["NITS_SHOTS"] ?? ""

    /// Every endpoint the app knows is pointed at the fake, and the vault
    /// token is a dummy, so no build secret leaves the simulator.
    static func launch(extra: [String] = []) -> XCUIApplication {
        post("/__reset")
        let app = XCUIApplication()
        app.launchArguments += ["-dtd_base", base, "-janus_base", base, "-dashboard_url", base + "/",
                                "-vault_base", base, "-vault_token", "e2e"]
        app.launchArguments += extra
        app.launch()
        return app
    }

    static func state() -> [String: Any] {
        let data = try! Data(contentsOf: URL(string: base + "/__state")!)
        return try! JSONSerialization.jsonObject(with: data) as! [String: Any]
    }
    static func list(_ key: String) -> [[String: Any]] { state()[key] as? [[String: Any]] ?? [] }

    static func post(_ path: String) {
        var req = URLRequest(url: URL(string: base + path)!)
        req.httpMethod = "POST"
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { _, _, _ in done.signal() }.resume()
        _ = done.wait(timeout: .now() + 5)
    }

    static func shot(_ name: String) {
        guard !shots.isEmpty else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: shots + "/" + name + ".png"))
    }

    /// The colour drawn at a point of an element (fractions of its frame), 0...1.
    static func pixel(_ el: XCUIElement, dx: CGFloat, dy: CGFloat) -> (r: Double, g: Double, b: Double) {
        guard let cg = el.screenshot().image.cgImage else { return (0, 0, 0) }
        var px = [UInt8](repeating: 0, count: 4)
        let ctx = CGContext(data: &px, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                            space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        let x = CGFloat(cg.width) * dx, y = CGFloat(cg.height) * dy
        // Draw the image shifted so the wanted pixel lands on the 1x1 context (CG's y runs up).
        ctx.draw(cg, in: CGRect(x: -x, y: -(CGFloat(cg.height) - 1 - y), width: CGFloat(cg.width), height: CGFloat(cg.height)))
        return (Double(px[0]) / 255, Double(px[1]) / 255, Double(px[2]) / 255)
    }

    /// Wait until `cond` holds (polling the fake), up to `timeout` seconds.
    static func wait(_ timeout: TimeInterval = 10, _ cond: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline { if cond() { return true }; usleep(200_000) }
        return cond()
    }
}
