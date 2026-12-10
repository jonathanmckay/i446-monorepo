#if APP_JANUS
import Foundation
import HealthKit

/// Apple Watch sleep → Ix (JM 2026-12-09, migrating to Apple Watch).
///
/// Reads HealthKit sleepAnalysis and posts the last 72 h, whole, to
/// neg1n_status's /api/sleep on the Funnel (works with the VPN slot taken),
/// which writes fill-only 睡觉 / "fall asleep" entries (lib/sleep_sync.py).
/// Re-sending everything every time is deliberate: HKSampleQuery does not
/// report deletions, so the server treats each post as the full truth.
///
/// Registered at launch (JanusAppDelegate), never from a view: background
/// delivery wakes the app without UI, and only a launch-time observer sees it.
/// iOS wakes it after the watch syncs to the phone, usually once unlocked.
final class SleepSync {
    static let shared = SleepSync()
    private let store = HKHealthStore()
    private let type = HKCategoryType(.sleepAnalysis)
    private let url = URL(string: "https://ix.tail9c51d5.ts.net:8443/neg1n/api/sleep")!
    private var started = false

    func start() {
        guard HKHealthStore.isHealthDataAvailable(), !started else { return }
        started = true
        // One request for sleep + CardioSync's types (2026-12-10): two back-to-back
        // requests can drop a sheet. CardioSync registers from this completion.
        store.requestAuthorization(toShare: [], read: CardioSync.types.union([type])) { _, _ in
            CardioSync.shared.observe()
            let q = HKObserverQuery(sampleType: self.type, predicate: nil) { _, done, err in
                if err != nil { done(); return }
                self.upload(done)
            }
            self.store.execute(q)
            self.store.enableBackgroundDelivery(for: self.type, frequency: .hourly) { _, _ in }
            self.upload {}
        }
    }

    /// Foreground catch-up (the app was opened): same full re-send.
    func upload(_ done: @escaping () -> Void) {
        let since = Date().addingTimeInterval(-72 * 3600)
        let pred = HKQuery.predicateForSamples(withStart: since, end: nil, options: [])
        let q = HKSampleQuery(sampleType: type, predicate: pred, limit: HKObjectQueryNoLimit,
                              sortDescriptors: nil) { _, samples, _ in
            let iso = ISO8601DateFormatter()
            let rows: [[String: String]] = (samples as? [HKCategorySample] ?? []).map { s in
                ["start": iso.string(from: s.startDate), "end": iso.string(from: s.endDate),
                 "value": SleepSync.name(s.value),
                 // "Watch7,1" etc.: the server prefers Watch samples by device
                 // type, never by the user-editable source name.
                 "product": s.sourceRevision.productType ?? ""]
            }
            var req = URLRequest(url: self.url)
            req.httpMethod = "POST"
            req.timeoutInterval = 20
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue("Bearer \(Neg1nSecrets.token)", forHTTPHeaderField: "Authorization")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["samples": rows])
            URLSession.shared.dataTask(with: req) { _, _, _ in done() }.resume()
        }
        store.execute(q)
    }

    static func name(_ v: Int) -> String {
        switch HKCategoryValueSleepAnalysis(rawValue: v) {
        case .inBed: return "inBed"
        case .asleepCore: return "asleepCore"
        case .asleepDeep: return "asleepDeep"
        case .asleepREM: return "asleepREM"
        case .asleepUnspecified: return "asleepUnspecified"
        case .awake: return "awake"
        default: return "other"
        }
    }
}
#endif
