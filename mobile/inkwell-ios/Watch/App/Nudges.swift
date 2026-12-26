import Foundation
import UserNotifications
import NeonWatchCore
import OSLog

/// The -1n nudge as local notifications scheduled BY THE WATCH APP (so they
/// buzz on the wrist, not mirrored from the iPhone). NudgeLogic.plan decides
/// which; this only syncs UNUserNotificationCenter to it. Time Sensitive so
/// they break through Do Not Disturb and Focus when JM allows it per Focus;
/// Haptic delivery still depends on the watch's notification and haptic settings.
///
/// Silent wrist, healthy report (2026-12-14): permission, alerts, sound and
/// time-sensitive all read "on" and watchOS counted every nudge delivered, yet
/// nothing buzzed for days. The cause was a Focus mirrored from the iPhone
/// that did not list Neon as an allowed app. Each Focus has its own list, and
/// none of the settings this app can read shows it: if the Reminders test is
/// delivered but not felt, check the active Focus first.
@MainActor
enum Nudges {
    static var center: UNUserNotificationCenter { .current() }
    private static let log = Logger(subsystem: "com.mckay.neonwatch.watchkitapp", category: "Nudges")
    private static let testID = "neon-test-reminder"
    private static var lastError: String?
    /// Bumped by every rebuild. A rebuild that finds a newer one started while
    /// it was suspended stops: with a delay in play two plans no longer share
    /// ids, so a late older plan would put the 20-minute nudges back.
    private static var generation = 0
    private static var permissionError: String?

    struct Diagnostics {
        let authorization: UNAuthorizationStatus
        let alerts: UNNotificationSetting
        let sounds: UNNotificationSetting
        let timeSensitive: UNNotificationSetting
        let pending: Int
        let next: Date?
        let delivered: Int
        let testPending: Bool
        let testDeliveredAt: Date?
        let lastError: String?

        var permission: String {
            switch authorization {
            case .notDetermined: return "not requested"
            case .denied: return "denied"
            case .authorized: return "allowed"
            case .provisional: return "quiet delivery only"
            @unknown default: return "unknown"
            }
        }

        /// What the watch sends to Ix after every re-plan.
        var report: [String: Any] {
            var r: [String: Any] = [
                "permission": permission, "alerts": Self.setting(alerts), "sound": Self.setting(sounds),
                "time_sensitive": Self.setting(timeSensitive), "pending": pending, "delivered": delivered,
                "build": Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?",
            ]
            if let next { r["next"] = ISO8601DateFormatter().string(from: next) }
            if let testDeliveredAt { r["test_delivered"] = ISO8601DateFormatter().string(from: testDeliveredAt) }
            if let lastError { r["error"] = lastError }
            return r
        }

        static func setting(_ setting: UNNotificationSetting) -> String {
            switch setting {
            case .enabled: return "on"
            case .disabled: return "off"
            case .notSupported: return "not supported"
            @unknown default: return "unknown"
            }
        }
    }

    static func requestAuthorization() async {
        do {
            let granted = try await center.requestAuthorization(options: [.alert, .sound, .badge])
            permissionError = nil
            if !granted { log.error("Notification authorization not granted") }
        } catch {
            permissionError = "Permission: \(error.localizedDescription)"
            log.error("Notification authorization failed: \(error.localizedDescription, privacy: .public)")
        }
    }

    static func diagnostics() async -> Diagnostics {
        let settings = await center.notificationSettings()
        let requests = await center.pendingNotificationRequests()
        let pending = requests.filter { $0.identifier.hasPrefix(NudgeLogic.idPrefix) }
        let next = pending.compactMap { ($0.trigger as? UNTimeIntervalNotificationTrigger)?.nextTriggerDate() }.min()
        let delivered = await center.deliveredNotifications()
        return Diagnostics(authorization: settings.authorizationStatus, alerts: settings.alertSetting,
                           sounds: settings.soundSetting, timeSensitive: settings.timeSensitiveSetting,
                           pending: pending.count, next: next,
                           delivered: delivered.filter { $0.request.identifier.hasPrefix(NudgeLogic.idPrefix) }.count,
                           testPending: requests.contains { $0.identifier == testID },
                           testDeliveredAt: delivered.first { $0.request.identifier == testID }?.date,
                           lastError: lastError ?? permissionError)
    }

    private static func unwantedPending(_ wanted: Set<String>) async -> [String] {
        await center.pendingNotificationRequests().map(\.identifier)
            .filter { $0.hasPrefix(NudgeLogic.idPrefix) && !wanted.contains($0) }
    }

    static func rebuild(status: Neg1nStatus, delay: NudgeLogic.Delay? = nil, now: Date = Date()) async {
        generation += 1
        let mine = generation
        lastError = nil
        let plan = NudgeLogic.plan(now: now, status: status, delay: delay)
        let wanted = Set(plan.map(\.id))
        let pending = await unwantedPending(wanted)
        guard mine == generation else { return }
        center.removePendingNotificationRequests(withIdentifiers: pending)
        let delivered = await center.deliveredNotifications().map(\.request.identifier)
        guard mine == generation else { return }
        center.removeDeliveredNotifications(withIdentifiers: NudgeLogic.deliveredToRemove(ids: delivered, now: now, status: status))
        for n in plan {
            guard mine == generation else { return }
            let c = UNMutableNotificationContent()
            c.title = n.title
            c.body = n.body
            c.sound = .default
            c.interruptionLevel = .timeSensitive
            c.threadIdentifier = "neg1n"
            let wait = n.fire.timeIntervalSince(now)
            guard wait > 1 else { continue }
            // Same id = replaced, so a re-plan rewords a nudge in place.
            do {
                try await center.add(UNNotificationRequest(
                    identifier: n.id, content: c,
                    trigger: UNTimeIntervalNotificationTrigger(timeInterval: wait, repeats: false)))
            } catch {
                lastError = "Schedule: \(error.localizedDescription)"
                log.error("Could not schedule \(n.id, privacy: .public): \(error.localizedDescription, privacy: .public)")
                break
            }
        }
        // An older rebuild's last add may have landed after the list above.
        let late = await unwantedPending(wanted)
        guard mine == generation else { return }
        center.removePendingNotificationRequests(withIdentifiers: late)
        let report = await diagnostics()
        log.info("Reminders permission=\(report.permission, privacy: .public) pending=\(report.pending) delivered=\(report.delivered)")
    }

    static func testReminder() async -> Bool {
        let settings = await center.notificationSettings()
        guard settings.authorizationStatus == .authorized else {
            lastError = "Test needs notification permission"
            return false
        }
        let content = UNMutableNotificationContent()
        content.title = "Neon test reminder"
        content.body = "If you felt this, notification delivery and haptics work."
        content.sound = .default
        content.interruptionLevel = .timeSensitive
        center.removeDeliveredNotifications(withIdentifiers: [testID])
        do {
            try await center.add(UNNotificationRequest(
                identifier: testID, content: content,
                trigger: UNTimeIntervalNotificationTrigger(timeInterval: 15, repeats: false)))
            lastError = nil
            return true
        } catch {
            lastError = "Test: \(error.localizedDescription)"
            log.error("Test reminder failed: \(error.localizedDescription, privacy: .public)")
            return false
        }
    }
}
