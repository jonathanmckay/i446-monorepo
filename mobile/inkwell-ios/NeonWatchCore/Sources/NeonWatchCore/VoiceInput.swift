import Foundation

/// The two things said into the watch (2026-12-29, JM: "a way to describe
/// what I did for the last two hours or to use voice to input my goals for
/// the current block"). The text comes from the system input sheet
/// (dictation, scribble or keyboard); Ix decides what it becomes and answers
/// with one `line`, which is what the wrist shows (lib/voice_log.py,
/// tools/watch/neg1n_status.py).
public enum VoiceInput {
    public enum Kind: String, Equatable {
        /// The last two hours -> Toggl fills (POST /api/neg1n/describe).
        case describe
        /// The current block's goals (POST /api/neg1n/goal, the /-1g path).
        case goal
    }

    /// The -1t and -1l rows take the description; the -1g row takes goals.
    public static func kind(forRitual tag: String) -> Kind? {
        if tag == RitualLabels.goalTag { return .goal }
        return RitualLabels.describeTags.contains(tag) ? .describe : nil
    }

    /// A ritual that is done has left the list, and its mic with it: these
    /// are the kinds that then get a row of their own at the foot of the list.
    public static func footKinds(notDone: [String]) -> [Kind] {
        let shown = Set(notDone.compactMap(kind(forRitual:)))
        return [Kind.describe, .goal].filter { !shown.contains($0) }
    }

    public static func prompt(_ kind: Kind) -> String { kind == .describe ? "last 2 hours" : "-1g goal" }
    public static func footLabel(_ kind: Kind) -> String { kind == .describe ? "last 2h" : "goals" }

    /// What was said, trimmed; nil when there is nothing to send.
    public static func clean(_ text: String) -> String? {
        let t = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return t.isEmpty ? nil : t
    }

    /// One id per dictation, reused when the same text is sent again, so Ix
    /// applies it at most once (as the prayer tap's ms nonce does).
    public static func nonce(at now: Date) -> String { String(Int64(now.timeIntervalSince1970 * 1000)) }

    /// A dictation Ix did not confirm, kept so it can be sent again unchanged.
    public struct Unsent: Equatable {
        public let kind: Kind
        public let text: String
        public let nonce: String
        public init(kind: Kind, text: String, nonce: String) {
            self.kind = kind; self.text = text; self.nonce = nonce
        }
        /// "retry: worked on the reorg…"
        public var label: String { "retry: " + (text.count > 22 ? text.prefix(21) + "…" : text) }
    }

    /// The one line shown after a send. Ix's own line when it answered;
    /// otherwise the same words the app uses for its other failed writes.
    public static func toast(_ kind: Kind, text: String, reply: DirectApi.Reply) -> String {
        if let line = reply.line, !line.isEmpty { return line }
        switch reply.outcome {
        case .ok: return kind == .goal ? "goal: \(text)" : "sent"
        case .unknown: return kind == .goal ? "goal: no answer" : "no answer: check -1t"
        case .failed: return reply.status == nil ? "Ix unreachable" : "Ix refused (\(reply.status!))"
        }
    }

    /// Keep the text for a retry when the request may not have arrived, or
    /// arrived and was not handled (5xx). A 4xx is Ix's answer: sending the
    /// same words again would get the same one.
    public static func keepsForRetry(_ reply: DirectApi.Reply) -> Bool {
        switch reply.outcome {
        case .ok: return false
        case .unknown: return true
        case .failed: return reply.status.map { $0 >= 500 } ?? true
        }
    }
}
