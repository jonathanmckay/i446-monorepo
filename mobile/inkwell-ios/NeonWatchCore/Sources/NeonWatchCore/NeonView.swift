import Foundation

/// Display model for the app and the four complications, pure so it is
/// tested: the cached snapshot with the swipe overlay and optimistic prayer
/// count applied, plus loud staleness.
public struct NeonView: Equatable {
    /// Status with the swipe overlay applied.
    public let status: Neg1nStatus
    /// Current block glyph at `now` (nil outside 04:00-22:00).
    public let block: String?
    /// Done tags to colour (empty when the status is from another block).
    public let done: Set<String>
    public let doneCount: Int
    public let total: Int
    /// Inside a block, and no status read in it within freshWithin.
    public let stale: Bool
    /// Minutes since the last good fetch (nil = never).
    public let ageMinutes: Int?
    public let numbers: DayNumbers
    /// Today's numbers are from today (else shown as no data).
    public let numbersToday: Bool
    public let numbersAgeMinutes: Int
    public let prayers: Int?
    public let lastError: String?

    public var isComplete: Bool { block != nil && !stale && total > 0 && doneCount == total }

    public static func make(snapshot: WatchSnapshot, pending: PendingCompletions, prayerOpt: PrayerCount.Optimistic?,
                            lastError: String?, now: Date, calendar: Calendar = .current) -> NeonView {
        let status = pending.apply(to: snapshot.status, now: now)
        let slot = NudgeLogic.slotAt(now)
        let sameBlock = slot.map { NudgeLogic.isFor(status, $0) } ?? false
        let done: Set<String> = sameBlock ? status.doneSet : []
        let fetchedAt = snapshot.status.updatedAt
        let age = fetchedAt == .distantPast ? nil : max(0, Int(now.timeIntervalSince(fetchedAt) / 60))
        let stale = slot != nil && !NudgeLogic.isFresh(status, at: now) && !(sameBlock && NudgeLogic.missing(status).isEmpty)
        let n = snapshot.numbers
        let numbersToday = n.updatedAt != .distantPast && calendar.isDate(n.updatedAt, inSameDayAs: now)
        let prayers = PrayerCount.shown(numbersToday ? n.prayers : nil, n.updatedAt == .distantPast ? 0 : n.updatedAt.ms,
                                        prayerOpt, now.ms, calendar)
        return NeonView(
            status: status, block: slot?.block, done: done,
            doneCount: NeonConfig.rituals.filter { done.contains($0.tag) }.count,
            total: NeonConfig.rituals.count, stale: stale, ageMinutes: age,
            numbers: n, numbersToday: numbersToday,
            numbersAgeMinutes: n.updatedAt == .distantPast ? Int.max : max(0, Int(now.timeIntervalSince(n.updatedAt) / 60)),
            prayers: prayers, lastError: lastError)
    }

    /// "午 3/5", "午 ?/5 stale 34m", "—" outside blocks.
    public var neg1nShort: String {
        guard let block else { return "—" }
        return stale ? "\(block) ?/\(total)" : "\(block) \(doneCount)/\(total)"
    }

    public var staleNote: String? {
        guard stale else { return nil }
        if let a = ageMinutes { return "stale \(a)m" + (lastError.map { " · \($0)" } ?? "") }
        return "no status" + (lastError.map { " · \($0)" } ?? "")
    }

    /// Today's numbers older than freshWithin: shown with a trailing "?".
    public var numbersStale: Bool { !numbersToday || numbersAgeMinutes > Int(NeonConfig.freshWithin / 60) }

    public var pointsText: String {
        guard numbersToday, let p = numbers.points else { return "-" }
        return "\(p)"
    }

    /// Plain text; negative-safe (the score runs far below 0).
    public var hcbText: String {
        let cal = numbersToday ? numbers.calories.map { "\($0)kcal" } : nil
        let score = numbersToday ? numbers.hcbpHcbc.map { "\($0)/\(numbers.hcbGoal)" } : nil
        return "\(cal ?? "-") · \(score ?? "-")"
    }

    public var hcbScoreText: String {
        guard numbersToday, let s = numbers.hcbpHcbc else { return "-" }
        return "\(s)"
    }

    public var prayersText: String { prayers.map(String.init) ?? "-" }

    public var hcmpText: String {
        let m = numbersToday ? numbers.hcmpMinutes.map { "\($0)m" } : nil
        return "\(prayersText) صلاة · \(m ?? "-")"
    }
}

public extension NeonView {
    /// Complication picker / placeholder: 3 of 5 done, as on Wear.
    static var preview: NeonView {
        let now = Date()
        let slot = NudgeLogic.slotAt(now)
        let status = Neg1nStatus(block: slot?.block ?? "午", done: ["سمش", "-1g", "-1ibx"], notDone: ["-1t", "-1l"],
                                 updatedAt: now, ibxBadge: "e5:1")
        let numbers = DayNumbers(points: 940, calories: 1530, hcbpHcbc: 118, prayers: 3, hcmpMinutes: 57, updatedAt: now)
        return make(snapshot: WatchSnapshot(status: status, numbers: numbers), pending: PendingCompletions(),
                    prayerOpt: nil, lastError: nil, now: now)
    }
}
