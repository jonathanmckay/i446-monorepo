import Foundation

/// When the -1n nudge fires and what it says. Port of NudgeLogic.kt with
/// JM's cadence: every `intervalMinutes` while the block's rituals are
/// undone, starting at the top of the block, i.e. +0, +20, … +100 into each
/// 2-hour block (+0 added 2026-12-11; the Wear app matches since then).
///
/// watchOS runs no exact alarms, so the nudges are local notifications laid
/// down ahead of time (`plan`) and rebuilt on every refresh. Silence is earned
/// only by a status that shows the block all done; with no current status a
/// nudge still fires, worded "status unknown" (fail loud, as on Wear).
public enum NudgeLogic {
    /// The one cadence knob.
    public static let intervalMinutes = 20
    /// How long before each nudge the app asks for a background refresh, so
    /// the nudge can be cancelled or reworded from fresh data.
    public static let presyncLeadMinutes = 5
    /// iOS/watchOS keep at most 64 pending requests per app.
    public static let maxPending = 60
    public static let idPrefix = "neg1n-"

    /// The rituals the wrist can finish (2026-12-26, JM: "I don't feel like
    /// it's possible from watch alone"): prayer and the block goal. The nudge
    /// counts only these and goes quiet once both are done; -1ibx, -1t and
    /// -1l stay on the ritual list and the complication, which still count
    /// all five.
    public static let wristTags: [String] = ["سمش", "-1g"]

    /// "Delay" on the nudge page: from `anchor`, the block starting at
    /// `blockStart` nudges every `minutes` instead of every `intervalMinutes`.
    /// It belongs to that one block; the next block is back on the grid.
    public struct Delay: Codable, Equatable {
        public let blockStart: Date
        public let anchor: Date
        public let minutes: Int
        public init(blockStart: Date, anchor: Date, minutes: Int) {
            self.blockStart = blockStart; self.anchor = anchor; self.minutes = minutes
        }
    }
    public static let delayMinutes = 5...120
    /// A whole block: no further nudge can fall inside it.
    public static let restOfBlockMinutes = NeonConfig.blockLengthHours * 60

    public static func clampDelay(_ minutes: Int) -> Int {
        min(max(minutes, delayMinutes.lowerBound), delayMinutes.upperBound)
    }

    /// `delay` when it belongs to `slot`, else nil.
    public static func delay(_ delay: Delay?, for slot: Slot) -> Delay? {
        guard let d = delay, d.minutes > 0, abs(d.blockStart.timeIntervalSince(slot.start)) < 1 else { return nil }
        return d
    }

    /// When `slot` nudges: the +0/+20/… grid, or anchor + N, + 2N, … under a
    /// delay. plan and nextRefresh both read this, so they cannot disagree.
    public static func fireTimes(_ slot: Slot, delay: Delay? = nil) -> [Date] {
        guard let d = self.delay(delay, for: slot) else { return slot.nudgeTimes }
        var out: [Date] = []
        var t = d.anchor.addingTimeInterval(TimeInterval(d.minutes * 60))
        while t < slot.end {
            out.append(t)
            t = t.addingTimeInterval(TimeInterval(d.minutes * 60))
        }
        return out
    }

    public struct Slot: Equatable {
        public let block: String
        public let start: Date
        public var end: Date { start.addingTimeInterval(TimeInterval(NeonConfig.blockLengthHours * 3600)) }
        /// +0, +20, … +100.
        public var nudgeTimes: [Date] { offsets.map { start.addingTimeInterval(TimeInterval($0 * 60)) } }
        public func contains(_ d: Date) -> Bool { d >= start && d < end }
    }

    public static var offsets: [Int] {
        Array(stride(from: 0, to: NeonConfig.blockLengthHours * 60, by: intervalMinutes))
    }

    /// The block containing `now`, or nil outside 04:00-22:00 (Ix's zone).
    public static func slotAt(_ now: Date, calendar: Calendar = NeonConfig.calendar) -> Slot? {
        let hour = calendar.component(.hour, from: now)
        guard let b = NeonConfig.blockHours.last(where: { $0.hour <= hour }),
              hour < b.hour + NeonConfig.blockLengthHours,
              let start = calendar.date(bySettingHour: b.hour, minute: 0, second: 0, of: now) else { return nil }
        return Slot(block: b.glyph, start: start)
    }

    /// All slots of `days` days starting with the day of `now`.
    public static func slots(from now: Date, days: Int = 2, calendar: Calendar = NeonConfig.calendar) -> [Slot] {
        let today = calendar.startOfDay(for: now)
        return (0..<days).flatMap { d -> [Slot] in
            guard let day = calendar.date(byAdding: .day, value: d, to: today) else { return [] }
            return NeonConfig.blockHours.compactMap { b in
                calendar.date(bySettingHour: b.hour, minute: 0, second: 0, of: day).map { Slot(block: b.glyph, start: $0) }
            }
        }
    }

    /// Rituals of the status's block not yet done, in bar order (all five:
    /// the ritual list, the complication and the stale flag).
    public static func missing(_ status: Neg1nStatus) -> [String] {
        NeonConfig.rituals.map(\.tag).filter { !status.doneSet.contains($0) }
    }

    /// The wrist rituals not yet done: what a nudge names.
    public static func wristMissing(_ status: Neg1nStatus) -> [String] {
        wristTags.filter { !status.doneSet.contains($0) }
    }

    /// The status was read during this slot (same block AND same day).
    public static func isFor(_ status: Neg1nStatus, _ slot: Slot) -> Bool {
        status.block == slot.block && slot.contains(status.updatedAt)
    }

    /// Fresh enough to speak for `now`: read in the current slot and within
    /// NeonConfig.freshWithin.
    public static func isFresh(_ status: Neg1nStatus, at now: Date) -> Bool {
        guard let slot = slotAt(now) else { return false }
        return isFor(status, slot) && now.timeIntervalSince(status.updatedAt) <= NeonConfig.freshWithin
    }

    /// Done only grows within a block, so a status from this slot showing
    /// both wrist rituals done silences the rest of the block even once it is
    /// old.
    public static func allDone(_ status: Neg1nStatus, in slot: Slot) -> Bool {
        isFor(status, slot) && wristMissing(status).isEmpty
    }

    public enum Decision: Equatable {
        case notDue, stale, allDone
        case nudge(block: String, missing: [String])
    }

    /// What the watch would say at `now` (NudgeLogic.kt decide).
    public static func decide(_ now: Date, _ status: Neg1nStatus) -> Decision {
        guard let slot = slotAt(now), let first = slot.nudgeTimes.first, now >= first else { return .notDue }
        if allDone(status, in: slot) { return .allDone }
        guard isFresh(status, at: now) else { return .stale }
        return .nudge(block: slot.block, missing: wristMissing(status))
    }

    public struct Note: Equatable {
        public let id: String
        public let fire: Date
        public let title: String
        public let body: String
    }

    public static func noteID(_ slot: Slot, minute: Int) -> String {
        "\(idPrefix)\(Int(slot.start.timeIntervalSince1970))-\(minute)"
    }

    /// The slot start encoded in a note id, or nil for a foreign id.
    public static func slotStart(ofNoteID id: String) -> Date? {
        guard id.hasPrefix(idPrefix) else { return nil }
        let parts = id.dropFirst(idPrefix.count).split(separator: "-")
        guard parts.count == 2, let s = TimeInterval(parts[0]) else { return nil }
        return Date(timeIntervalSince1970: s)
    }

    /// Every nudge that should be pending after a refresh at `now`: each
    /// +0/+20/… still ahead (or the delay's own times in its block), today
    /// and tomorrow, minus blocks the status shows wrist-done. The +0 note
    /// names both wrist rituals (nothing can be done in a block a second
    /// old); the rest fire with the missing list when the
    /// status will still be fresh at their fire time, else "status unknown".
    public static func plan(now: Date, status: Neg1nStatus, delay: Delay? = nil, limit: Int = maxPending,
                            calendar: Calendar = NeonConfig.calendar) -> [Note] {
        let labelTime = DateFormatter()
        labelTime.calendar = calendar; labelTime.timeZone = calendar.timeZone; labelTime.dateFormat = "HH:mm"
        var notes: [Note] = []
        for slot in slots(from: now, days: 2, calendar: calendar) where slot.end > now {
            if allDone(status, in: slot) { continue }
            for fire in fireTimes(slot, delay: delay) {
                guard fire > now else { continue }
                let minute = Int((fire.timeIntervalSince(slot.start) / 60).rounded())
                let known = isFor(status, slot) && fire.timeIntervalSince(status.updatedAt) <= NeonConfig.freshWithin
                let title: String
                let body: String
                if minute == 0 {
                    title = "-1n \(slot.block) · \(wristTags.count) left at 0m"
                    body = wristTags.map { NeonConfig.label($0) ?? $0 }.joined(separator: " · ")
                } else if known {
                    let left = wristMissing(status)
                    title = "-1n \(slot.block) · \(left.count) left at \(minute)m"
                    body = left.map { NeonConfig.label($0) ?? $0 }.joined(separator: " · ")
                        + " (as of \(labelTime.string(from: status.updatedAt)))"
                } else {
                    title = "-1n \(slot.block) · status unknown at \(minute)m"
                    body = "no fresh status from Ix · check rituals"
                }
                notes.append(Note(id: noteID(slot, minute: minute), fire: fire, title: title, body: body))
            }
        }
        return Array(notes.sorted { $0.fire < $1.fire }.prefix(limit))
    }

    /// Delivered nudges to clear after a refresh: any from a block that has
    /// ended, and all of the current block's once it is all done.
    public static func deliveredToRemove(ids: [String], now: Date, status: Neg1nStatus) -> [String] {
        let current = slotAt(now)
        return ids.filter { id in
            guard let start = slotStart(ofNoteID: id) else { return false }
            guard let slot = current, slot.start == start else { return true }
            return allDone(status, in: slot)
        }
    }

    /// When to ask watchOS for the next background refresh: presyncLead
    /// minutes before the next nudge time after `now` (or the next block's
    /// start when there is none today), never sooner than `minimumGap`.
    public static func nextRefresh(after now: Date, delay: Delay? = nil, minimumGap: TimeInterval = 5 * 60,
                                   calendar: Calendar = NeonConfig.calendar) -> Date {
        let lead = TimeInterval(presyncLeadMinutes * 60)
        let candidates = slots(from: now, days: 2, calendar: calendar).flatMap { s in
            [s.start] + fireTimes(s, delay: delay).map { $0.addingTimeInterval(-lead) }
        }
        let floor = now.addingTimeInterval(minimumGap)
        return candidates.filter { $0 >= floor }.min() ?? now.addingTimeInterval(3600)
    }
}
