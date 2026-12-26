import Foundation

/// What the prayer count shows between a +1/set and the next settled fetch.
/// Port of PrayerCount.kt: a tap is applied on Ix at most once and the watch
/// cannot see whether it landed, so it shows its own count until a fetch
/// stamped SETTLE after the tap arrives (authoritative even when lower); a
/// fetch inside SETTLE may predate the write, so the higher of the two shows.
public enum PrayerCount {
    public static let settleMs: Int64 = 90_000
    /// A second +1 this soon is a double-touch, not a second prayer.
    public static let debounceMs: Int64 = 5_000
    /// Highest count the stepper offers; the server rejects above 50 too.
    public static let setMax = 50
    public static let tagPrefix = "ص:"

    /// `exact`: from the stepper (a set), shown as is.
    public struct Optimistic: Codable, Equatable {
        public let count: Int
        public let tapAtMs: Int64
        public let exact: Bool
        public init(count: Int, tapAtMs: Int64, exact: Bool = false) {
            self.count = count; self.tapAtMs = tapAtMs; self.exact = exact
        }
    }

    static func sameDay(_ a: Int64, _ b: Int64, _ cal: Calendar) -> Bool {
        cal.isDate(Date(ms: a), inSameDayAs: Date(ms: b))
    }

    /// The synced count if that sync is from today (the payload's count for
    /// a previous day is that day's; today's is then 0).
    public static func remoteToday(_ remote: Int?, _ remoteAt: Int64, _ now: Int64, _ cal: Calendar) -> Int? {
        remoteAt > 0 && sameDay(remoteAt, now, cal) ? remote : nil
    }

    public static func live(_ opt: Optimistic?, _ remoteAt: Int64, _ now: Int64, _ cal: Calendar) -> Optimistic? {
        guard let o = opt, sameDay(o.tapAtMs, now, cal), remoteAt <= o.tapAtMs + settleMs else { return nil }
        return o
    }

    public static func shown(_ remote: Int?, _ remoteAt: Int64, _ opt: Optimistic?, _ now: Int64, _ cal: Calendar) -> Int? {
        guard let o = live(opt, remoteAt, now, cal) else { return remote }
        if o.exact { return o.count }
        return max(remoteToday(remote, remoteAt, now, cal) ?? 0, o.count)
    }

    public static func afterTap(_ remote: Int?, _ remoteAt: Int64, _ opt: Optimistic?, _ now: Int64, _ cal: Calendar) -> Optimistic {
        let o = live(opt, remoteAt, now, cal)
        if let o, o.exact { return Optimistic(count: o.count + 1, tapAtMs: now, exact: true) }
        let base = max(remoteToday(remote, remoteAt, now, cal) ?? 0, o?.count ?? 0)
        return Optimistic(count: base + 1, tapAtMs: now)
    }

    public static func afterSet(_ n: Int, _ now: Int64) -> Optimistic {
        Optimistic(count: min(max(n, 0), setMax), tapAtMs: now, exact: true)
    }

    public static func step(_ current: Int, _ delta: Int) -> Int { min(max(current + delta, 0), setMax) }

    /// Numpad (2026-12-26: "only allows 1 digit numbers"): taps build a count
    /// of up to two digits. A second digit within `numpadCommitMs` joins the
    /// first ("1","2" → 12) and sends at once; a lone digit sends after the
    /// pause. A tap that would pass setMax, or a third digit, starts afresh.
    public static let numpadCommitMs: UInt64 = 1_200

    public static func numpad(_ typed: String, _ digit: Int) -> String {
        let d = min(max(digit, 0), 9)
        guard typed.count < 2, let n = Int(typed + "\(d)"), n <= setMax else { return "\(d)" }
        return String(n)
    }

    /// Two digits typed: nothing more can join, send now.
    public static func numpadFull(_ typed: String) -> Bool { typed.count >= 2 }

    /// What the big count shows while the numpad holds a digit not yet sent:
    /// the digit plus a cursor ("1_"), so a second digit is visibly awaited
    /// (2026-12-26: the pad looked unchanged, "still shows single digit").
    public static func numpadShown(_ typed: String, current: String) -> String {
        typed.isEmpty ? current : (numpadFull(typed) ? typed : typed + "_")
    }

    /// "+1" tag: the tap's own ms is its nonce (server applies each once).
    public static func tapTag(_ now: Int64) -> String { "\(tagPrefix)\(now)" }

    /// Set tag: the count rides AFTER the nonce (server: prayer_tag_parts).
    public static func setTag(_ n: Int, _ now: Int64) -> String { "\(tagPrefix)\(now)=\(min(max(n, 0), setMax))" }

    public static func debounced(lastTapAt: Int64, now: Int64) -> Bool {
        let d = now - lastTapAt
        return d >= 0 && d < debounceMs
    }
}

public extension Date {
    init(ms: Int64) { self.init(timeIntervalSince1970: TimeInterval(ms) / 1000) }
    var ms: Int64 { Int64((timeIntervalSince1970 * 1000).rounded()) }
}
