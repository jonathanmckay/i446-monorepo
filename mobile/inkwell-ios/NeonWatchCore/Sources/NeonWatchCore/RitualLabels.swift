import Foundation

/// Row text for the ritual list. The 😈 -1ibx row carries dtd's inbox badge,
/// e.g. "e5:1 e个:0 s5:0" (RitualLabels.kt; built on Ix by
/// tools/ibx/inbox_counts.card_badge).
public enum RitualLabels {
    public static let ibxTag = "-1ibx"
    public static let goalTag = "-1g"
    /// -1l and -1t take a spoken description of the last two hours
    /// (VoiceInput, 2026-12-29; a placeholder until then, as on Wear).
    public static let describeTags: Set<String> = ["-1l", "-1t"]

    public static func rowLabel(tag: String, label: String, ibxBadge: String) -> String {
        let badge = ibxBadge.trimmingCharacters(in: .whitespacesAndNewlines)
        return tag == ibxTag && !badge.isEmpty ? "\(label)\n\(badge)" : label
    }

    /// The not-done rituals the list shows, in bar order.
    public static func rows(for status: Neg1nStatus) -> [RitualRow] {
        NeonConfig.rituals.filter { status.notDone.contains($0.tag) }
            .map { RitualRow(tag: $0.tag, text: rowLabel(tag: $0.tag, label: $0.label, ibxBadge: status.ibxBadge), rgb: $0.rgb) }
    }

    /// "3/5 · 😈 -1t, 😈 -1l left" (BarRenderer.summaryText).
    public static func summary(_ status: Neg1nStatus) -> String {
        let doneCount = NeonConfig.rituals.filter { status.doneSet.contains($0.tag) }.count
        let total = NeonConfig.rituals.count
        if status.notDone.isEmpty { return "\(doneCount)/\(total) · all done" }
        let left = status.notDone.compactMap { NeonConfig.label($0) }.joined(separator: ", ")
        return "\(doneCount)/\(total) · \(left) left"
    }
}

public struct RitualRow: Identifiable, Equatable {
    public let tag: String
    public let text: String
    public let rgb: UInt32
    public var id: String { tag }
}
