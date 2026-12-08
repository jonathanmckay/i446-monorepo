import Foundation
import UserNotifications
import NeonWatchCore

/// The -1n nudge as local notifications scheduled BY THE WATCH APP (so they
/// buzz on the wrist, not mirrored from the iPhone). NudgeLogic.plan decides
/// which; this only syncs UNUserNotificationCenter to it. Time Sensitive so
/// they break through Do Not Disturb and Focus when JM allows it per Focus;
/// only Apple-granted Critical Alerts get past silent mode, out of reach here.
enum Nudges {
    static var center: UNUserNotificationCenter { .current() }

    static func requestAuthorization() async {
        _ = try? await center.requestAuthorization(options: [.alert, .sound, .badge])
    }

    static func rebuild(status: Neg1nStatus, now: Date = Date()) async {
        let plan = NudgeLogic.plan(now: now, status: status)
        let wanted = Set(plan.map(\.id))
        let pending = await center.pendingNotificationRequests().map(\.identifier)
            .filter { $0.hasPrefix(NudgeLogic.idPrefix) && !wanted.contains($0) }
        center.removePendingNotificationRequests(withIdentifiers: pending)
        let delivered = await center.deliveredNotifications().map(\.request.identifier)
        center.removeDeliveredNotifications(withIdentifiers: NudgeLogic.deliveredToRemove(ids: delivered, now: now, status: status))
        for n in plan {
            let c = UNMutableNotificationContent()
            c.title = n.title
            c.body = n.body
            c.sound = .default            // the sound is what fires the haptic
            c.interruptionLevel = .timeSensitive
            c.threadIdentifier = "neg1n"
            let wait = n.fire.timeIntervalSince(now)
            guard wait > 1 else { continue }
            // Same id = replaced, so a re-plan rewords a nudge in place.
            try? await center.add(UNNotificationRequest(
                identifier: n.id, content: c,
                trigger: UNTimeIntervalNotificationTrigger(timeInterval: wait, repeats: false)))
        }
    }
}
