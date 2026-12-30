import Foundation
import Combine
import CoreLocation
import InkwellCore

/// janus airplane mode (2026-12-29, JM: "airplane mode triggered by >80mph
/// and no internet where everything is a cache but it behaves as if
/// connected ... really it's just time tracking, points can land when i do").
///
/// `offline` is the one flag JanusStore reads. It is on when iOS has no
/// network path, or when the janus server does not answer a short probe (a
/// captive portal, dead cabin Wi-Fi, tailnet down), or when forced. While it
/// is on, starts, stops and edits are kept on the phone (local timers + the
/// outbox) and replayed when a probe gets through; the server does each
/// queued write once (client_id), so a replay cannot double an entry.
///
/// Speed is a helper, not a requirement: with the When-In-Use location
/// permission, two fixes over 80 mph make the probe faster to give up and
/// slower to trust a link again (AirplaneGate). Denied or never asked, the
/// no-internet rule alone still takes the app offline.
///
/// Test hooks (launch arguments): `-janus_force_airplane YES` holds it
/// offline, `-janus_force_speed_mph 500` feeds a speed, `-janus_location_off
/// YES` never asks for the location permission.
@MainActor
final class Airplane: NSObject, ObservableObject {
    static let shared = Airplane()
    @Published private(set) var offline = false
    /// Called on the main actor when `offline` flips.
    var onChange: ((Bool) -> Void)?
    /// Called after each timed probe that found the server: the moment to
    /// retry writes a replay left queued.
    var onOnlineTick: (() -> Void)?

    private var gate: AirplaneGate
    private let api = Api()
    private var loop: Task<Void, Never>?
    private var probing: Task<Bool, Never>?
    private var manager: CLLocationManager?
    private var pathWatch: AnyCancellable?
    private static let kUnreachable = "janus.airplane.unreachable"

    override init() {
        let d = UserDefaults.standard
        // Kept across launches: reopened on the plane, the app starts offline
        // at once instead of waiting on a request that cannot finish.
        gate = AirplaneGate(unreachable: d.bool(forKey: Self.kUnreachable))
        gate.forced = d.bool(forKey: "janus_force_airplane")
        let mph = d.double(forKey: "janus_force_speed_mph")
        if mph > 0 { for _ in 0..<2 { gate.speed(mph * 1609.344 / 3600, at: Date()) } }
        super.init()
        offline = gate.offline
        pathWatch = NetWatch.shared.$online.sink { [weak self] up in
            Task { @MainActor in
                guard let self else { return }
                self.gate.pathUp = up
                self.publish()
                if up { await self.check() }   // a path is not yet a usable one
            }
        }
    }

    /// "✈" alone, or with what the gate knows, for the header.
    var badge: String { gate.fast(at: Date()) ? "✈ 80+" : "✈" }
    var fast: Bool { gate.fast(at: Date()) }

    /// The screen is up: probe on a timer and listen for speed.
    func start() {
        guard loop == nil else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if !(await self.check()) { self.onOnlineTick?() }
                try? await Task.sleep(for: .seconds(self.gate.probeInterval(at: Date())))
            }
        }
        startLocation()
    }

    func stop() {
        loop?.cancel(); loop = nil
        manager?.stopUpdatingLocation()
    }

    /// Probe now (one at a time; a second caller gets the same answer).
    /// Returns `offline` after it.
    @discardableResult
    func check() async -> Bool {
        if gate.forced || !gate.pathUp { publish(); return offline }
        if let p = probing { return await p.value }
        let timeout = gate.probeTimeout(at: Date())
        let url = InkwellConfig.janusBase + "/api/ping"
        let t = Task { [api] () -> Bool in
            await withTaskGroup(of: Bool.self) { group in
                group.addTask { Airplane.reached(await api.getVerdict(url, timeout: timeout)) }
                group.addTask { try? await Task.sleep(for: .seconds(timeout + 0.5)); return false }
                let first = await group.next() ?? false
                group.cancelAll()
                return first
            }
        }
        probing = t
        let ok = await t.value
        probing = nil
        gate.probe(reachable: ok, at: Date())
        UserDefaults.standard.set(gate.unreachable, forKey: Self.kUnreachable)
        publish()
        return offline
    }

    /// The server answered in its own voice. Its JSON, ok or not (a refusal
    /// is still the server); or a plain 404, which is a janus server from
    /// before /api/ping existed. A portal page, a gateway error, a timeout
    /// or no connection is not.
    nonisolated static func reached(_ v: Verdict) -> Bool {
        switch v {
        case .ok, .refused: return true
        case .unknown(_, let status): return status == 404
        }
    }

    private func publish() {
        guard offline != gate.offline else { return }
        offline = gate.offline
        onChange?(offline)
    }

    private func startLocation() {
        guard !UserDefaults.standard.bool(forKey: "janus_location_off"),
              Bundle.main.object(forInfoDictionaryKey: "NSLocationWhenInUseUsageDescription") != nil else { return }
        let m = manager ?? CLLocationManager()
        if manager == nil {
            m.delegate = self
            // Speed only: coarse position, few callbacks.
            m.desiredAccuracy = kCLLocationAccuracyHundredMeters
            m.distanceFilter = 200
            manager = m
        }
        switch m.authorizationStatus {
        case .notDetermined: m.requestWhenInUseAuthorization()
        case .authorizedWhenInUse, .authorizedAlways: m.startUpdatingLocation()
        default: break   // denied: the no-internet rule still works alone
        }
    }
}

extension Airplane: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let s = manager.authorizationStatus
        if s == .authorizedWhenInUse || s == .authorizedAlways { manager.startUpdatingLocation() }
    }
    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let fixes = locations.map { ($0.speed, $0.timestamp) }
        Task { @MainActor in for (v, at) in fixes { self.gate.speed(v, at: at) } }
    }
    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {}
}
