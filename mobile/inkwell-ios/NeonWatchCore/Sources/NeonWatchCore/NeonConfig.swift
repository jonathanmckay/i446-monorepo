import Foundation

/// Mirrors the Wear app's Neg1nConfig.kt and BLOCK_HOURS in
/// tools/watch/neg1n_status.py. The zone is pinned to Ix's, so a trip cannot
/// make the watch's idea of the current block disagree with the server's.
public enum NeonConfig {
    public static let blockHours: [(hour: Int, glyph: String)] = [
        (4, "卯"), (6, "辰"), (8, "巳"), (10, "午"), (12, "未"),
        (14, "申"), (16, "酉"), (18, "戌"), (20, "亥"),
    ]
    public static let blockLengthHours = 2
    public static let zone = TimeZone(identifier: "America/Los_Angeles")!

    public struct Ritual: Equatable {
        public let tag: String
        public let label: String
        /// 0xRRGGBB, from the Neon/dtd domain colors (see Neg1nConfig.kt).
        public let rgb: UInt32
    }

    /// Fixed bar order: prayer, goal-set, inbox, time-log, task-pointing.
    public static let rituals: [Ritual] = [
        Ritual(tag: "سمش", label: "😈 سمش", rgb: 0xAA00FF),   // hcm
        Ritual(tag: "-1g", label: "😈 -1g", rgb: 0x00E676),    // g245
        Ritual(tag: "-1ibx", label: "😈 -1ibx", rgb: 0x2979FF), // i9
        Ritual(tag: "-1t", label: "😈 -1t", rgb: 0x1249B4),    // n156
        Ritual(tag: "-1l", label: "😈 -1l", rgb: 0x00E676),    // g245
    ]
    public static let notDoneRGB: UInt32 = 0x5F5F5F

    public static func label(_ tag: String) -> String? { rituals.first { $0.tag == tag }?.label }

    /// A status older than this says nothing about now (NudgeLogic.kt
    /// FRESH_WITHIN_MIN): the app and complications show it as stale.
    public static let freshWithin: TimeInterval = 20 * 60

    /// Fixed scale of the day-points gauge (not a ceiling; days exceed it).
    public static let dayPointsScale = 1440

    public static let funnelBase = URL(string: "https://ix.tail9c51d5.ts.net:8443/neg1n")!
    public static let appGroup = "group.com.mckay.neonwatch"

    /// Deep links from complications (widgetURL).
    public static let ritualsURL = URL(string: "neonwatch://rituals")!
    public static let prayerURL = URL(string: "neonwatch://prayer")!
    /// The صلاة complication (2026-12-07): one tap = +1, then the prayer screen.
    public static let prayerPlusURL = URL(string: "neonwatch://prayer-plus")!
    public static let homeURL = URL(string: "neonwatch://home")!

    public static var calendar: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = zone
        return c
    }
}
