import Foundation

/// Rituals swiped done on the watch, laid over every status read (list,
/// complications, nudge plan) until Ix confirms them. Port of
/// PendingCompletions.kt: pruned once the remote shows the tag done, when the
/// block changes, or after `ttl`. Only mark a swipe whose request was
/// delivered (2xx or a timeout that may have landed), never a refused one.
public struct PendingCompletions: Equatable {
    public struct Entry: Codable, Equatable {
        public let block: String?
        public let swipedAt: Date
    }

    public static let defaultTTL: TimeInterval = 20 * 60
    public private(set) var entries: [String: Entry]
    public let ttl: TimeInterval

    public init(entries: [String: Entry] = [:], ttl: TimeInterval = defaultTTL) {
        self.entries = entries; self.ttl = ttl
    }

    public mutating func markCompleted(_ tag: String, block: String?, at now: Date) {
        entries[tag] = Entry(block: block, swipedAt: now)
    }

    public mutating func prune(_ status: Neg1nStatus, now: Date) {
        entries = entries.filter { tag, e in
            !status.doneSet.contains(tag) && e.block == status.block && now.timeIntervalSince(e.swipedAt) <= ttl
        }
    }

    /// `status` with every pending tag of its block moved from notDone to done.
    public func apply(to status: Neg1nStatus, now: Date) -> Neg1nStatus {
        var p = self
        p.prune(status, now: now)
        let pending = status.notDone.filter { p.entries[$0] != nil }
        guard !pending.isEmpty else { return status }
        var s = status
        s.done += pending
        s.notDone.removeAll { pending.contains($0) }
        return s
    }
}
