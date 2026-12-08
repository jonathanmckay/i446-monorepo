import AppIntents
import NeonWatchCore

/// +1 prayer without opening anything (JM 2026-12-07: "one press"). Bound to
/// the Ultra's Action Button (Settings → Action Button → Shortcut → "+1 صلاة"),
/// also Siri ("Add a prayer in Neon") and the Shortcuts app. Same path as the
/// in-app +1: tap nonce, 5 s debounce, optimistic count, haptic.
struct AddPrayerIntent: AppIntent {
    static var title: LocalizedStringResource = "Add a prayer"
    static var description = IntentDescription("Adds one prayer to today's صلاة count on Ix.")
    static var openAppWhenRun = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let line = await AppModel.shared.prayerPlusOne()
        return .result(dialog: IntentDialog(stringLiteral: line))
    }
}

struct NeonShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AddPrayerIntent(),
                    phrases: ["Add a prayer in \(.applicationName)", "\(.applicationName) prayer"],
                    shortTitle: "+1 صلاة",
                    systemImageName: "plus.circle.fill")
    }
}
