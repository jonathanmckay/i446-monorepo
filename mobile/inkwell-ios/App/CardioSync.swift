#if APP_JANUS
import Foundation
import HealthKit

/// Apple Watch VO2max (cardio fitness) + resting HR → Ix (2026-12-10, the
/// Apple Watch replacing the Pixel Watch). Port of the Android phone's
/// CardioSync.kt: same POST /api/cardio on neg1n_status, merged per day into
/// vault hcbi/hcbp/cardio-fitness.md (tools/watch/cardio_log.py) for the
/// quarterly hcbp check (g245/neon-habit-principles/fen-hiit.md).
///
/// Authorization is NOT requested here: SleepSync.start asks once for sleep
/// and these types together (two back-to-back requests can drop a sheet),
/// then calls observe() from its completion. Each observer fires once when
/// executed, so launch needs no explicit upload. Re-sends the last 35 days
/// every time; the server merges per day, so a lost post heals on the next.
final class CardioSync {
    static let shared = CardioSync()
    static let types: Set<HKObjectType> = [HKQuantityType(.vo2Max), HKQuantityType(.restingHeartRate)]

    private let store = HKHealthStore()
    private let url = URL(string: "https://ix.tail9c51d5.ts.net:8443/neg1n/api/cardio")!
    private let vo2Unit = HKUnit(from: "ml/kg*min")
    private let bpm = HKUnit.count().unitDivided(by: .minute())
    private var observing = false

    func observe() {
        guard HKHealthStore.isHealthDataAvailable(), !observing else { return }
        observing = true
        for t in [HKQuantityType(.vo2Max), HKQuantityType(.restingHeartRate)] {
            let q = HKObserverQuery(sampleType: t, predicate: nil) { _, done, err in
                if err != nil { done(); return }
                self.upload(done)
            }
            store.execute(q)
            store.enableBackgroundDelivery(for: t, frequency: .hourly) { _, _ in }
        }
    }

    func upload(_ done: @escaping () -> Void) {
        let pred = HKQuery.predicateForSamples(withStart: Date().addingTimeInterval(-35 * 86400), end: nil, options: [])
        var readings: [[String: Any]] = []
        let lock = NSLock()
        let group = DispatchGroup()
        for (kind, type, unit) in [("vo2max", HKQuantityType(.vo2Max), vo2Unit),
                                   ("rhr", HKQuantityType(.restingHeartRate), bpm)] {
            group.enter()
            let q = HKSampleQuery(sampleType: type, predicate: pred, limit: HKObjectQueryNoLimit,
                                  sortDescriptors: nil) { _, samples, _ in
                let rows: [[String: Any]] = (samples as? [HKQuantitySample] ?? []).map { s in
                    ["kind": kind, "time_ms": Int64(s.endDate.timeIntervalSince1970 * 1000),
                     "value": s.quantity.doubleValue(for: unit),
                     "source": s.sourceRevision.source.bundleIdentifier]
                }
                lock.lock(); readings += rows; lock.unlock()
                group.leave()
            }
            store.execute(q)
        }
        group.notify(queue: .global()) {
            // Nothing readable (permission denied, or no samples yet): don't post.
            guard !readings.isEmpty else { done(); return }
            var req = URLRequest(url: self.url)
            req.httpMethod = "POST"
            req.timeoutInterval = 20
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue("Bearer \(Neg1nSecrets.token)", forHTTPHeaderField: "Authorization")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["readings": readings])
            URLSession.shared.dataTask(with: req) { _, _, _ in done() }.resume()
        }
    }
}
#endif
