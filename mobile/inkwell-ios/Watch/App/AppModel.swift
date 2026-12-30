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
    /// This block's own nudge interval ("delay" on the nudge page), nil on the
    /// 20-minute grid.
    @Published var delay: NudgeLogic.Delay? = SharedStore.shared.activeDelay()
    /// Swiped rows hidden at once, before Ix answers (removed on failure).
    @Published var inFlight: Set<String> = []
    /// A dictation Ix did not confirm: the ritual list shows it as a retry row.
    @Published var unsent: VoiceInput.Unsent?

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
        delay = store.activeDelay()
        await Nudges.rebuild(status: view.status, delay: delay)
        let report = await Nudges.diagnostics()
        nudgeDiagnostics = report
        WidgetCenter.shared.reloadAllTimelines()
        Background.schedule()
        var fields = report.report
        if let d = delay, let slot = NudgeLogic.slotAt(Date()) {
            fields["delay_min"] = d.minutes
            fields["delay_block"] = slot.block
            fields["delay_at"] = ISO8601DateFormatter().string(from: d.anchor)
        }
        _ = await api.diag(fields, timeout: 4)   // last: never delays the re-plan
    }

    /// "Delay" on the nudge page: this block nudges every `minutes` from now
    /// instead of every 20 (JM 2026-12-26: "that number of minutes replaces
    /// the 20m heartbeat for that block"). A number longer than what is left
    /// of the block leaves the rest of it quiet.
    func delayNudges(minutes: Int) async {
        let now = Date()
        guard let slot = NudgeLogic.slotAt(now) else { say("outside block hours"); return }
        let m = NudgeLogic.clampDelay(minutes)
        let d = NudgeLogic.Delay(blockStart: slot.start, anchor: now, minutes: m)
        store.nudgeDelay = d
        let end = slot.end.formatted(date: .omitted, time: .shortened)
        say(NudgeLogic.fireTimes(slot, delay: d).isEmpty ? "quiet until \(end)" : "every \(m)m until \(end)")
        buzz(true)
        path = []
        await settle()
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

    func say(_ text: String, seconds: Double = 2.5) {
        toast = text
        Task { try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000)); if toast == text { toast = nil } }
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
    func goal(_ text: String) async { await voice(.goal, text) }

    /// What was said into a mic (2026-12-29): the last two hours (-1t / -1l)
    /// or the block's goals (-1g). The toast is Ix's own account of what it
    /// did. Text that got no answer stays in `unsent` with its nonce, so the
    /// retry row resends the same dictation and Ix applies it at most once.
    func voice(_ kind: VoiceInput.Kind, _ said: String, nonce: String? = nil) async {
        guard let t = VoiceInput.clean(said) else { return }
        let n = nonce ?? VoiceInput.nonce(at: Date())
        if kind == .goal { inFlight.insert(RitualLabels.goalTag) }
        say("sending…", seconds: 30)
        let reply = kind == .goal ? await api.goalReply(text: t) : await api.describe(text: t, nonce: n)
        if kind == .goal {
            inFlight.remove(RitualLabels.goalTag)
            if reply.outcome == .ok { store.markCompleted(RitualLabels.goalTag) }
        }
        unsent = VoiceInput.keepsForRetry(reply) ? VoiceInput.Unsent(kind: kind, text: t, nonce: n) : nil
        say(VoiceInput.toast(kind, text: t, reply: reply), seconds: 6)
        buzz(reply.outcome == .ok)
        await settle()
        reconcile(after: kind == .goal ? 12 : 4)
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
