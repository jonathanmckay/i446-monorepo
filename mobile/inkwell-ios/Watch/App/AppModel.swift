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
        WidgetCenter.shared.reloadAllTimelines()
        Background.schedule()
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
    func prayerPlusOne() async {
        let now = Date().ms
        if PrayerCount.debounced(lastTapAt: store.lastTapAtMs, now: now) { say("already counted"); return }
        store.lastTapAtMs = now
        let out = await api.complete(tag: PrayerCount.tapTag(now))
        if out == .ok {
            let n = store.snapshot.numbers
            store.prayerOptimistic = PrayerCount.afterTap(
                view.numbersToday ? n.prayers : nil, n.updatedAt == .distantPast ? 0 : n.updatedAt.ms,
                store.prayerOptimistic, now, .current)
        } else {
            say(out == .unknown ? "no answer: check count" : "Ix unreachable")
        }
        buzz(out == .ok)
        await settle()
        if out == .ok { reconcile(after: 3.5) }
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
