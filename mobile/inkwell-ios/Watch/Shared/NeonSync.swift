import Foundation
import SwiftUI
import WidgetKit
import NeonWatchCore

/// One fetch path for the app and the complication extension: GET /api/watch
/// over the Funnel into the App Group store, or a short reason it failed.
enum NeonSync {
    static let api: DirectApi = {
        #if DEBUG && targetEnvironment(simulator)
        // UI test hook (UITests/Watch, 2026-12-29): NEON_E2E_BASE points the
        // app at UITests/fake_neg1n.py with a dummy token and an empty cache.
        // Loopback only; compiled out of device and Release builds.
        if let s = ProcessInfo.processInfo.environment["NEON_E2E_BASE"], let base = URL(string: s), base.host == "127.0.0.1" {
            UserDefaults(suiteName: NeonConfig.appGroup)?.removePersistentDomain(forName: NeonConfig.appGroup)
            return DirectApi(token: "e2e", base: base)
        }
        #endif
        return DirectApi(token: WatchSecrets.token)
    }()
    static var store: SharedStore { .shared }

    /// Four complications each ask for a timeline at once: one fetch serves all.
    static func fetchIfOlder(than seconds: TimeInterval, timeout: TimeInterval = 8) async {
        if Date().timeIntervalSince(store.snapshot.status.updatedAt) < seconds { return }
        await fetch(timeout: timeout)
    }

    @discardableResult
    static func fetch(timeout: TimeInterval = 10) async -> Bool {
        guard api.enabled else { store.lastError = "no token"; return false }
        do {
            store.save(try await api.fetchSnapshot(timeout: timeout))
            return true
        } catch DirectApi.FetchError.http(let code) {
            store.lastError = "http \(code)"
        } catch StatusParseError.server(let e) {
            store.lastError = "Ix: " + String(e.prefix(40))
        } catch let e as URLError {
            store.lastError = e.code == .notConnectedToInternet ? "offline" : (e.code == .timedOut ? "timeout" : "net \(e.code.rawValue)")
        } catch {
            store.lastError = "bad reply"
        }
        return false
    }
}

extension Color {
    init(rgb: UInt32) {
        self.init(red: Double((rgb >> 16) & 0xFF) / 255, green: Double((rgb >> 8) & 0xFF) / 255,
                  blue: Double(rgb & 0xFF) / 255)
    }
}

/// The 5 -1n bars in fixed ritual order (BarRenderer.kt): ritual colour when
/// done, shared gray when not. On tinted faces colour is gone, so done bars
/// are the accented ones and undone bars are faint.
struct RitualBars: View {
    let done: Set<String>
    var spacing: CGFloat = 3
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        HStack(spacing: spacing) {
            ForEach(NeonConfig.rituals, id: \.tag) { r in
                let isDone = done.contains(r.tag)
                RoundedRectangle(cornerRadius: 2)
                    .fill(fill(r.rgb, isDone))
                    .widgetAccentable(isDone)
            }
        }
    }

    private func fill(_ rgb: UInt32, _ isDone: Bool) -> Color {
        if mode == .fullColor { return Color(rgb: isDone ? rgb : NeonConfig.notDoneRGB) }
        return isDone ? .white : .white.opacity(0.25)
    }
}
