import Foundation

/// The -1n status for one block. `updatedAt` is the watch's clock at receipt
/// (the server sends no timestamp); everything only asks "how old is this".
public struct Neg1nStatus: Codable, Equatable {
    public var block: String?
    public var done: [String]
    public var notDone: [String]
    public var updatedAt: Date
    /// dtd's -1ibx inbox badge, "" when none (see RitualLabels).
    public var ibxBadge: String

    public init(block: String?, done: [String], notDone: [String], updatedAt: Date, ibxBadge: String = "") {
        self.block = block; self.done = done; self.notDone = notDone
        self.updatedAt = updatedAt; self.ibxBadge = ibxBadge
    }

    public static let empty = Neg1nStatus(block: nil, done: [], notDone: [], updatedAt: .distantPast)

    public var doneSet: Set<String> { Set(done) }
}

/// Today's numbers: day points (0分 Σ), hcb (kcal + hcbp+hcbc vs goal, can be
/// deeply negative), hcmp (prayers + minutes). nil = no value yet.
public struct DayNumbers: Codable, Equatable {
    public var date: String?
    public var points: Int?
    public var pointsMax: Int
    public var calories: Int?
    public var hcbpHcbc: Int?
    public var hcbGoal: Int
    public var prayers: Int?
    public var hcmpMinutes: Int?
    public var updatedAt: Date

    public init(date: String? = nil, points: Int? = nil, pointsMax: Int = NeonConfig.dayPointsScale,
                calories: Int? = nil, hcbpHcbc: Int? = nil, hcbGoal: Int = 131,
                prayers: Int? = nil, hcmpMinutes: Int? = nil, updatedAt: Date = .distantPast) {
        self.date = date; self.points = points; self.pointsMax = pointsMax
        self.calories = calories; self.hcbpHcbc = hcbpHcbc; self.hcbGoal = hcbGoal
        self.prayers = prayers; self.hcmpMinutes = hcmpMinutes; self.updatedAt = updatedAt
    }

    public static let empty = DayNumbers()
}

public struct WatchSnapshot: Codable, Equatable {
    public var status: Neg1nStatus
    public var numbers: DayNumbers
    public init(status: Neg1nStatus, numbers: DayNumbers) { self.status = status; self.numbers = numbers }
    public static let empty = WatchSnapshot(status: .empty, numbers: .empty)
}

public enum StatusParseError: Error, Equatable {
    case notJSON
    case server(String)
}

/// Bodies of GET /api/neg1n and GET /api/watch (tools/watch/neg1n_status.py).
public enum StatusParser {
    public static func status(from data: Data, at now: Date) throws -> Neg1nStatus {
        guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw StatusParseError.notJSON }
        return try status(json: j, at: now)
    }

    public static func status(json j: [String: Any], at now: Date) throws -> Neg1nStatus {
        if let e = j["error"] as? String { throw StatusParseError.server(e) }
        let block = (j["block"] as? String).flatMap { $0.isEmpty || $0 == "null" ? nil : $0 }
        return Neg1nStatus(
            block: block,
            done: j["done"] as? [String] ?? [],
            notDone: j["not_done"] as? [String] ?? [],
            updatedAt: now,
            ibxBadge: j["ibx_badge"] as? String ?? "")
    }

    /// GET /api/watch: {"neg1n": {...}, "day_points": {...}, "hcb": {...}, "hcmp": {...}}.
    public static func snapshot(from data: Data, at now: Date) throws -> WatchSnapshot {
        guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let s = j["neg1n"] as? [String: Any] else { throw StatusParseError.notJSON }
        let dp = j["day_points"] as? [String: Any] ?? [:]
        let hcb = j["hcb"] as? [String: Any] ?? [:]
        let hcmp = j["hcmp"] as? [String: Any] ?? [:]
        let numbers = DayNumbers(
            date: (dp["date"] ?? hcb["date"] ?? hcmp["date"]) as? String,
            points: int(dp["points"]), pointsMax: int(dp["max"]) ?? NeonConfig.dayPointsScale,
            calories: int(hcb["calories"]), hcbpHcbc: int(hcb["hcbp_hcbc"]), hcbGoal: int(hcb["goal"]) ?? 131,
            prayers: int(hcmp["prayers"]), hcmpMinutes: int(hcmp["hcmp_minutes"]),
            updatedAt: now)
        return WatchSnapshot(status: try status(json: s, at: now), numbers: numbers)
    }

    /// JSON numbers arrive as NSNumber; null and junk are nil.
    static func int(_ v: Any?) -> Int? {
        if let n = v as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() {
            let d = n.doubleValue
            return d.isFinite ? Int(d.rounded()) : nil
        }
        return nil
    }
}
