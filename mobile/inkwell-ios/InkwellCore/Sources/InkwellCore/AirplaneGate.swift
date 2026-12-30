import Foundation

/// When janus behaves as offline (2026-12-29, JM: "airplane mode triggered by
/// >80mph and no internet where everything is a cache but it behaves as if
/// connected"). Pure state: the app feeds it probe results, speed fixes and
/// the iOS path, and reads `offline`.
///
/// No usable internet alone is enough: one failed probe of the janus server
/// (a short GET, so a captive portal or a dead cabin Wi-Fi counts, not only
/// "iOS has no path") turns it on. Speed is optional, since it needs the
/// location permission, and only changes the tempo. Over 80 mph:
///   · sooner: the server is probed twice as often and given half as long
///   · stickier: two good probes in a row are needed to leave, and while
///     offline the probe runs once a minute, so a link that works for ten
///     seconds at a time does not flap the app in and out of replay.
public struct AirplaneGate: Equatable {
    /// 80 mph in m/s (CLLocation.speed).
    public static let fastMps = 80.0 * 1609.344 / 3600.0
    /// Speed fixes stop arriving in a cabin; the last fast one stands this long.
    public static let fastHold: TimeInterval = 15 * 60

    /// Test hook / manual switch: offline whatever the probes say.
    public var forced = false
    /// iOS has a network path at all (NWPathMonitor).
    public var pathUp = true
    /// The last probe verdict that stuck: janus cannot be reached.
    public private(set) var unreachable = false
    private var fastRun = 0
    private var lastFast: Date? = nil
    private var okRun = 0

    public init(unreachable: Bool = false) { self.unreachable = unreachable }

    public var offline: Bool { forced || !pathUp || unreachable }

    /// Two fixes in a row over 80 mph, until a slower fix or `fastHold`.
    public func fast(at now: Date) -> Bool {
        guard fastRun >= 2, let t = lastFast else { return false }
        return now.timeIntervalSince(t) <= Self.fastHold
    }

    /// One speed fix in m/s. Negative = the fix has no speed (ignored).
    public mutating func speed(_ mps: Double, at now: Date) {
        guard mps >= 0 else { return }
        if mps > Self.fastMps { fastRun += 1; lastFast = now } else { fastRun = 0; lastFast = nil }
    }

    /// One probe of the janus server. Returns true when `offline` changed.
    @discardableResult
    public mutating func probe(reachable: Bool, at now: Date) -> Bool {
        let before = offline
        if reachable {
            okRun += 1
            if okRun >= (fast(at: now) ? 2 : 1) { unreachable = false }
        } else {
            okRun = 0
            unreachable = true
        }
        return offline != before
    }

    /// Seconds until the next probe.
    public func probeInterval(at now: Date) -> TimeInterval {
        let f = fast(at: now)
        if unreachable { return f ? 60 : 15 }
        return f ? 10 : 20
    }

    /// How long one probe may take.
    public func probeTimeout(at now: Date) -> TimeInterval { fast(at: now) ? 2 : 4 }
}
