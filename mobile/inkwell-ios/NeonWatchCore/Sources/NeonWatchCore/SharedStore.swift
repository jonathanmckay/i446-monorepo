import Foundation

/// The App Group cache both the watch app and the complication extension read
/// (StatusStore + the per-complication caches + PrayerTapStore +
/// PendingCompletions prefs on Wear). Every reader goes through `view(at:)`,
/// so a swiped ritual and a tapped prayer show the same everywhere.
public final class SharedStore {
    public static let shared = SharedStore(defaults: UserDefaults(suiteName: NeonConfig.appGroup) ?? .standard)

    let d: UserDefaults
    public init(defaults: UserDefaults) { d = defaults }

    enum Key {
        static let snapshot = "snapshot"
        static let pending = "pending_completions"
        static let prayerOpt = "prayer_opt"
        static let lastTapAt = "prayer_last_tap_at"
        static let lastError = "last_fetch_error"
        static let nudgeDelay = "nudge_delay"
    }

    private func get<T: Decodable>(_ k: String, _ t: T.Type) -> T? {
        d.data(forKey: k).flatMap { try? JSONDecoder().decode(T.self, from: $0) }
    }
    private func put<T: Encodable>(_ k: String, _ v: T?) {
        if let v, let data = try? JSONEncoder().encode(v) { d.set(data, forKey: k) } else { d.removeObject(forKey: k) }
    }

    public var snapshot: WatchSnapshot {
        get { get(Key.snapshot, WatchSnapshot.self) ?? .empty }
        set { put(Key.snapshot, newValue) }
    }

    /// Keep whichever is newer (a slow fetch landing late must not win).
    public func save(_ s: WatchSnapshot) {
        if s.status.updatedAt >= snapshot.status.updatedAt { snapshot = s }
        lastError = nil
    }

    public var pending: PendingCompletions {
        get { PendingCompletions(entries: get(Key.pending, [String: PendingCompletions.Entry].self) ?? [:]) }
        set { put(Key.pending, newValue.entries) }
    }

    public var prayerOptimistic: PrayerCount.Optimistic? {
        get { get(Key.prayerOpt, PrayerCount.Optimistic.self) }
        set { put(Key.prayerOpt, newValue) }
    }

    public var lastTapAtMs: Int64 {
        get { Int64(d.double(forKey: Key.lastTapAt)) }
        set { d.set(Double(newValue), forKey: Key.lastTapAt) }
    }

    /// Short reason the last fetch failed ("401", "offline"), nil after a success.
    public var lastError: String? {
        get { d.string(forKey: Key.lastError) }
        set { d.set(newValue, forKey: Key.lastError) }
    }

    /// The block's own nudge interval, set by "delay" on the nudge page. Kept
    /// here so every re-plan (they happen on each refresh) lays the same
    /// times down again.
    public var nudgeDelay: NudgeLogic.Delay? {
        get { get(Key.nudgeDelay, NudgeLogic.Delay.self) }
        set { put(Key.nudgeDelay, newValue) }
    }

    /// The delay if it belongs to the block containing `now`, else nil.
    public func activeDelay(at now: Date = Date()) -> NudgeLogic.Delay? {
        NudgeLogic.slotAt(now).flatMap { NudgeLogic.delay(nudgeDelay, for: $0) }
    }

    public func markCompleted(_ tag: String, at now: Date = Date()) {
        var p = pending
        p.markCompleted(tag, block: snapshot.status.block, at: now)
        pending = p
    }

    /// What every screen and complication shows at `now`.
    public func view(at now: Date = Date(), calendar: Calendar = .current) -> NeonView {
        NeonView.make(snapshot: snapshot, pending: pending, prayerOpt: prayerOptimistic,
                      lastError: lastError, now: now, calendar: calendar)
    }
}
