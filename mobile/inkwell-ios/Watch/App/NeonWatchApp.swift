import SwiftUI
import WatchKit
import UserNotifications
import NeonWatchCore

enum Route: Hashable { case rituals, prayer, reminders, nudge, delay }

@main
struct NeonWatchApp: App {
    @WKApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var model = AppModel.shared
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            NavigationStack(path: $model.path) {
                HomeView()
                    .navigationDestination(for: Route.self) { r in
                        switch r {
                        case .rituals: RitualListView()
                        case .prayer: PrayerView()
                        case .reminders: RemindersView()
                        case .nudge: NudgeView()
                        case .delay: DelayView()
                        }
                    }
            }
            .environmentObject(model)
            .overlay(alignment: .bottom) {
                if let t = model.toast {
                    Text(t).font(.footnote).padding(6)
                        .background(.black.opacity(0.85), in: Capsule())
                        .transition(.opacity)
                }
            }
            // Complication taps (widgetURL): neonwatch://rituals | prayer | home.
            .onOpenURL { url in model.open(url) }
            .task { await model.start() }
            .onChange(of: phase) { _, p in if p == .active { Task { await model.refresh() } } }
        }
    }
}

/// Background refresh + notification routing. watchOS gives no exact alarms:
/// the nudges are pre-scheduled local notifications (Nudges), and these
/// refreshes, asked for 5 min before each nudge, re-plan them from fresh data.
final class AppDelegate: NSObject, WKApplicationDelegate, UNUserNotificationCenterDelegate {
    func applicationDidFinishLaunching() {
        UNUserNotificationCenter.current().delegate = self
        Background.schedule()
    }

    func handle(_ backgroundTasks: Set<WKRefreshBackgroundTask>) {
        for task in backgroundTasks {
            if let t = task as? WKApplicationRefreshBackgroundTask {
                Task { @MainActor in
                    await AppModel.shared.refresh()
                    t.setTaskCompletedWithSnapshot(false)
                }
            } else if let t = task as? WKSnapshotRefreshBackgroundTask {
                t.setTaskCompleted(restoredDefaultState: true, estimatedSnapshotExpiration: .distantFuture, userInfo: nil)
            } else {
                task.setTaskCompletedWithSnapshot(false)
            }
        }
    }

    // A nudge arriving while the app is open still shows and buzzes.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound, .list])
    }

    // Tapping a -1n nudge opens the nudge page: did prayer, start -1g, delay
    // (2026-12-26; it opened the ritual list before). Any other notification
    // of ours, i.e. the Reminders test, just opens the app.
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        if response.notification.request.identifier.hasPrefix(NudgeLogic.idPrefix) {
            Task { @MainActor in AppModel.shared.path = [.nudge] }
        }
        completionHandler()
    }
}

enum Background {
    static func schedule() {
        WKApplication.shared().scheduleBackgroundRefresh(
            withPreferredDate: NudgeLogic.nextRefresh(after: Date(), delay: SharedStore.shared.activeDelay()),
            userInfo: nil) { _ in }
    }
}
