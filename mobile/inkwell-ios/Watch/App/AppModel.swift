import Foundation
import SwiftUI
import WatchKit
import WidgetKit
import NeonWatchCore

/// App state over SharedStore. Every change ends in `settle()`: recompute the
/// view, re-plan the nudges, reload the complications, re-arm the refresh.
@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()

    @Published var view: NeonView = SharedStore.shared.view()
    @Published var path: [Route] = []
    @Published var toast: String?
    @Published var busy = false
    @Published var nudgeDiagnostics: Nudges.Diagnostics?
    /// Swiped rows hidden at once, before Ix answers (removed on failure).
    @Published var inFlight: Set<String> = []

    private var store: SharedStore { .shared }
    private var api: DirectApi { NeonSync.api }

    func start() async {
        await Nudges.requestAuthorization()
        await refresh()
    }

    func open(_ url: URL) {
        switch url.host {
        case "rituals": path = [.rituals]
        case "prayer": path = [.prayer]
        // One tap = +1 (JM 2026-12-07); a second tap inside 5 s is debounced.
        case "prayer-plus": path = [.prayer]; Task { await prayerPlusOne() }
        default: path = []
        }
    }

    func refresh() async {
        busy = true
        await NeonSync.fetch()
        busy = false
        await settle()
    }

    func settle() async {
        view = store.view()
        await Nudges.rebuild(status: view.status)
        let report = await Nudges.diagnostics()
        nudgeDiagnostics = report
        WidgetCenter.shared.reloadAllTimelines()
        Background.schedule()
        _ = await api.diag(report.report, timeout: 4)   // last: never delays the re-plan
    }

    func checkReminders() async {
        nudgeDiagnostics = await Nudges.diagnostics()
    }

    func allowReminders() async {
        await Nudges.requestAuthorization()
        await settle()
    }

    func testReminder() async {
        let scheduled = await Nudges.testReminder()
        await checkReminders()
        say(scheduled ? "Test in 15s; lower your wrist" : (nudgeDiagnostics?.lastError ?? "Test failed"))
    }

    func say(_ text: String) {
        toast = text
        Task { try? await Task.sleep(nanoseconds: 2_500_000_000); if toast == text { toast = nil } }
    }

    private func buzz(_ ok: Bool) { WKInterfaceDevice.current().play(ok ? .success : .failure) }

    private func reconcile(after seconds: Double) {
        Task {
            try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
            await refresh()
        }
    }

    /// Swipe-complete one ritual (async 202 on Ix; did-fast runs after).
    func complete(_ tag: String) async {
        inFlight.insert(tag)
        let out = await api.complete(tag: tag)
        inFlight.remove(tag)
        switch out {
        case .ok: store.markCompleted(tag)
        case .unknown: say("no answer: check \(tag)")
        case .failed: say("Ix unreachable")
        }
        buzz(out == .ok)
        await settle()
        reconcile(after: 3)
    }

    /// -1g goal text; Ix also closes -1g (Todoist + did-fast, 10-20 s).
    func goal(_ text: String) async {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        inFlight.insert(RitualLabels.goalTag)
        let out = await api.goal(text: t)
        inFlight.remove(RitualLabels.goalTag)
        if out == .ok { store.markCompleted(RitualLabels.goalTag); say("goal: \(t)") } else { say(out == .unknown ? "goal: no answer" : "Ix unreachable") }
        buzz(out == .ok)
        await settle()
        reconcile(after: 12)
    }

    /// +1 prayer. The tap's ms is its nonce; Ix applies it at most once.
    /// Returns the line shown (toast, or the Action Button / Siri dialog).
    @discardableResult
    func prayerPlusOne() async -> String {
        let now = Date().ms
        if PrayerCount.debounced(lastTapAt: store.lastTapAtMs, now: now) { say("already counted"); return "already counted" }
        store.lastTapAtMs = now
        let out = await api.complete(tag: PrayerCount.tapTag(now))
        if out == .ok {
            let n = store.snapshot.numbers
            store.prayerOptimistic = PrayerCount.afterTap(
                view.numbersToday ? n.prayers : nil, n.updatedAt == .distantPast ? 0 : n.updatedAt.ms,
                store.prayerOptimistic, now, .current)
        }
        buzz(out == .ok)
        await settle()   // view now carries the optimistic count
        if out == .ok { reconcile(after: 3.5) }
        let line = out == .ok ? "صلاة \(view.prayersText)" : (out == .unknown ? "no answer: check count" : "Ix unreachable")
        say(line)
        return line
    }

    func prayerSet(_ count: Int) async {
        let now = Date().ms
        let out = await api.complete(tag: PrayerCount.setTag(count, now))
        if out == .ok { store.prayerOptimistic = PrayerCount.afterSet(count, now); say("صلاة = \(count)") }
        else { say(out == .unknown ? "no answer: check count" : "Ix unreachable") }
        buzz(out == .ok)
        await settle()
        if out == .ok { reconcile(after: 3.5) }
    }
}
