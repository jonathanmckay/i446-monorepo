import SwiftUI
import NeonWatchCore
import UserNotifications
import WatchKit

struct HomeView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        List {
            NavigationLink(value: Route.rituals) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("-1n \(model.view.neg1nShort)").font(.headline)
                    RitualBars(done: model.view.done).frame(height: 18)
                    if let s = model.view.staleNote {
                        Text(s).font(.caption2).foregroundStyle(.red)
                    }
                }
            }
            NavigationLink(value: Route.prayer) {
                row("صلاة", model.view.prayersText)
            }
            row("分", model.view.pointsText)
            row("hcb", model.view.hcbText)
            row("hcmp", model.view.numbersToday ? (model.view.numbers.hcmpMinutes.map { "\($0)m" } ?? "-") : "-")
            NavigationLink(value: Route.reminders) {
                VStack(alignment: .leading) {
                    Label("Reminders", systemImage: "bell")
                    if let report = model.nudgeDiagnostics {
                        Text("Notifications \(report.permission)")
                            .font(.caption2)
                            .foregroundStyle(report.authorization == .authorized ? Color.secondary : Color.red)
                    }
                }
            }
            if model.view.numbersStale, let e = model.view.lastError {
                Text("numbers stale · \(e)").font(.caption2).foregroundStyle(.red)
            }
            Button {
                Task { await model.refresh() }
            } label: {
                Label(model.busy ? "refreshing…" : "refresh", systemImage: "arrow.clockwise")
            }
            .disabled(model.busy)
        }
        .navigationTitle("Neon")
    }

    private func row(_ k: String, _ v: String) -> some View {
        HStack {
            Text(k).foregroundStyle(.secondary)
            Spacer()
            Text(v).monospacedDigit().lineLimit(1).minimumScaleFactor(0.6)
        }
    }
}

struct RemindersView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        List {
            if let report = model.nudgeDiagnostics {
                Text("Permission: \(report.permission)")
                Text("Alerts: \(Nudges.Diagnostics.setting(report.alerts))")
                Text("Sound: \(Nudges.Diagnostics.setting(report.sounds))")
                Text("Time Sensitive: \(Nudges.Diagnostics.setting(report.timeSensitive))")
                Text("-1n scheduled: \(report.pending)")
                if let next = report.next {
                    LabeledContent("Next", value: next.formatted(date: .omitted, time: .shortened))
                }
                Text("-1n in Notification Center: \(report.delivered)")
                if report.testPending {
                    Text("Test: scheduled")
                } else if let deliveredAt = report.testDeliveredAt {
                    LabeledContent("Test delivered", value: deliveredAt.formatted(date: .omitted, time: .shortened))
                }
                if let error = report.lastError {
                    Text(error).font(.footnote).foregroundStyle(.red)
                }
                if report.authorization == .notDetermined {
                    Button("Allow notifications") { Task { await model.allowReminders() } }
                } else if report.authorization == .denied {
                    Text("Permission was declined. Reopening Neon cannot show the permission prompt again.")
                        .font(.footnote).foregroundStyle(.red)
                }
                Button("Test reminder in 15s") { Task { await model.testReminder() } }
                    .disabled(report.authorization != .authorized)
                Text("After starting the test, return to the watch face and lower your wrist. A scheduled notification is not proof of a felt haptic.")
                    .font(.footnote).foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
            Button("Check again") { Task { await model.checkReminders() } }
            Text("Build \(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?")")
                .font(.caption2).foregroundStyle(.secondary)
        }
        .navigationTitle("Reminders")
        .task { await model.checkReminders() }
    }
}

/// The current block's undone rituals (RitualListActivity.kt): swipe right
/// to complete; tap -1g to dictate or scribble the block's goal; tap -1t or
/// -1l to say what the last two hours were (VoiceLink, 2026-12-29). The
/// -1ibx row carries dtd's badge.
struct RitualListView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        let rows = RitualLabels.rows(for: model.view.status).filter { !model.inFlight.contains($0.tag) }
        List {
            if let s = model.view.staleNote {
                Text(s).font(.footnote).foregroundStyle(.red)
            }
            if let u = model.unsent {
                Button {
                    Task { await model.voice(u.kind, u.text, nonce: u.nonce) }
                } label: {
                    Label(u.label, systemImage: "arrow.clockwise").foregroundStyle(.red)
                }
            }
            if rows.isEmpty {
                Text(model.view.block == nil ? "outside block hours" : "all done")
                    .foregroundStyle(.secondary)
            }
            ForEach(rows) { row in
                // One swipe, no tap (2026-12-28). Until then this was
                // .swipeActions(edge: .leading, allowsFullSwipe: true), which
                // on watchOS only reveals the button.
                rowView(row)
                    .modifier(SwipeToComplete { Task { await model.complete(row.tag) } })
                    .listItemTint(Color(rgb: row.rgb))
            }
            // A done ritual's row is gone, and its mic with it: keep one here.
            ForEach(VoiceInput.footKinds(notDone: rows.map(\.tag)), id: \.self) { kind in
                VoiceLink(kind: kind) { micRow(VoiceInput.footLabel(kind)) }
            }
        }
        .navigationTitle("-1n \(model.view.block ?? "")")
        .task { await model.refresh() }
    }

    @ViewBuilder
    private func rowView(_ row: RitualRow) -> some View {
        if let kind = VoiceInput.kind(forRitual: row.tag) {
            VoiceLink(kind: kind) { micRow(row.text) }
        } else {
            Text(row.text)
        }
    }

    private func micRow(_ text: String) -> some View {
        HStack {
            Text(text)
            Spacer()
            Image(systemName: "mic").foregroundStyle(.secondary)
        }
    }
}

/// A row that opens the system text input (dictation, scribble, keyboard)
/// and hands what was said to AppModel.voice. No audio is handled here.
struct VoiceLink<Label: View>: View {
    @EnvironmentObject var model: AppModel
    let kind: VoiceInput.Kind
    @ViewBuilder var label: () -> Label

    private func submit(_ text: String) { Task { await model.voice(kind, text) } }

    private var link: some View {
        TextFieldLink(prompt: Text(VoiceInput.prompt(kind))) { label() } onSubmit: { submit($0) }
    }

    var body: some View {
        #if DEBUG && targetEnvironment(simulator)
        // UI test hook (UITests/Watch): the simulator has no microphone, so
        // NEON_E2E_VOICE is "what was said" and a tap submits it through the
        // same handler. Compiled out of device and Release builds.
        if let said = ProcessInfo.processInfo.environment["NEON_E2E_VOICE"] {
            Button { submit(said) } label: { label() }
        } else {
            link
        }
        #else
        link
        #endif
    }
}

/// A rightward drag on a row completes it in one motion: the row slides with
/// the finger over a checkmark, clicks once it is far enough to let go, and
/// completes on release (or under the finger on a full swipe). The distances
/// are SwipeComplete's. The drag is simultaneous with the list's scroll and
/// lives in @GestureState, so a drag the system cancels snaps back.
struct SwipeToComplete: ViewModifier {
    let action: () -> Void
    @GestureState private var drag: CGSize = .zero
    @State private var fired = false

    private var dx: Double { SwipeComplete.offset(dx: drag.width, dy: drag.height) }
    private var armed: Bool { SwipeComplete.armed(dx: drag.width, dy: drag.height) }

    private func fire() {
        guard !fired else { return }
        fired = true
        action()
    }

    func body(content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .offset(x: dx)
            .background(alignment: .leading) {
                Image(systemName: armed ? "checkmark.circle.fill" : "checkmark.circle")
                    .foregroundStyle(.green)
                    .opacity(dx > 12 ? 1 : 0)
            }
            .animation(.easeOut(duration: 0.15), value: dx == 0)
            .simultaneousGesture(
                DragGesture(minimumDistance: 10)
                    .updating($drag) { value, state, _ in state = value.translation }
                    .onEnded { value in
                        if SwipeComplete.completes(dx: value.translation.width, dy: value.translation.height,
                                                   predictedDx: value.predictedEndTranslation.width) { fire() }
                    }
            )
            .onChange(of: drag) { old, new in
                if old == .zero { fired = false }   // a new drag
                if SwipeComplete.full(dx: new.width, dy: new.height) { fire() }
            }
            .onChange(of: armed) { _, on in
                if on { WKInterfaceDevice.current().play(.click) }
            }
            .accessibilityAction(named: "done") { action() }
    }
}

/// Where a tapped nudge lands (2026-12-26, JM: "a page that has three
/// buttons"): did prayer, start -1g, delay. Only what the wrist can finish; a
/// button whose ritual is done is gone, and with both done the block is quiet.
struct NudgeView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        let open = Set(model.view.status.notDone).subtracting(model.inFlight)
        let prayer = open.contains(NudgeLogic.wristTags[0])
        let goal = open.contains(RitualLabels.goalTag)
        List {
            if model.view.block == nil {
                Text("outside block hours").foregroundStyle(.secondary)
            } else {
                if let s = model.view.staleNote {
                    Text(s).font(.footnote).foregroundStyle(.red)
                }
                if prayer {
                    Button {
                        Task { await model.complete(NudgeLogic.wristTags[0]) }
                    } label: {
                        Label("did prayer", systemImage: "checkmark.circle.fill")
                    }
                    .listItemTint(Color(rgb: 0xAA00FF))
                }
                if goal {
                    TextFieldLink(prompt: Text("-1g goal")) {
                        Label("start -1g", systemImage: "target")
                    } onSubmit: { text in
                        Task { await model.goal(text) }
                    }
                    .listItemTint(Color(rgb: 0x00E676))
                }
                if prayer || goal {
                    NavigationLink(value: Route.delay) {
                        VStack(alignment: .leading) {
                            Label("delay", systemImage: "clock.arrow.circlepath")
                            if let d = model.delay {
                                Text(d.minutes >= NudgeLogic.restOfBlockMinutes ? "quiet this block" : "every \(d.minutes)m this block")
                                    .font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                    }
                } else {
                    Text("prayer and -1g done · quiet this block").foregroundStyle(.secondary)
                }
            }
        }
        .navigationTitle("-1n \(model.view.block ?? "")")
    }
}

/// Pick the block's nudge interval: a preset, or any 5…120 with the crown.
struct DelayView: View {
    @EnvironmentObject var model: AppModel
    @State private var minutes: Double = 40

    private func pick(_ m: Int) { Task { await model.delayNudges(minutes: m) } }

    var body: some View {
        ScrollView {
            VStack(spacing: 8) {
                Text("\(Int(minutes)) m")
                    .font(.system(size: 36, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .focusable()
                    .digitalCrownRotation($minutes, from: Double(NudgeLogic.delayMinutes.lowerBound),
                                          through: Double(NudgeLogic.delayMinutes.upperBound), by: 5,
                                          sensitivity: .low, isContinuous: false, isHapticFeedbackEnabled: true)
                Button("every \(Int(minutes)) m") { pick(Int(minutes)) }
                    .buttonStyle(.borderedProminent)
                Divider()
                LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 2), spacing: 4) {
                    ForEach([30, 45, 60, 90], id: \.self) { m in
                        Button("\(m)") { pick(m) }
                            .buttonStyle(.bordered)
                            .buttonBorderShape(.roundedRectangle(radius: 8))
                    }
                }
                Button("rest of block") { pick(NudgeLogic.restOfBlockMinutes) }
            }
        }
        .navigationTitle("delay")
    }
}

/// صلاة: a big +1 (the old single tap) and a −/+ stepper with the crown to
/// set any count (PrayerSetActivity.kt).
struct PrayerView: View {
    @EnvironmentObject var model: AppModel
    @State private var setTo: Double = 0
    @State private var typed = ""                 // numpad digits not yet sent
    @State private var pending: Task<Void, Never>?

    private func commitTyped() {
        guard let n = Int(typed) else { return }
        typed = ""
        pending = nil
        Task { await model.prayerSet(n) }
    }

    var body: some View {
        ScrollView {
            VStack(spacing: 8) {
                Text("صلاة today").font(.caption).foregroundStyle(.secondary)
                // While the numpad waits for a second digit the count shows
                // what was typed, with a cursor, in the pad's purple.
                Text(PrayerCount.numpadShown(typed, current: model.view.prayersText))
                    .font(.system(size: 40, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .foregroundStyle(typed.isEmpty ? Color.primary : Color(rgb: 0xAA00FF))
                Button {
                    Task { await model.prayerPlusOne() }
                } label: {
                    Text("+1").font(.title2.bold()).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(rgb: 0xAA00FF))
                .modifier(DoubleTapPrimary())
                Divider()
                // Numpad sets the count (2026-12-25: "select a number with
                // numpad"). Two digits since 2026-12-26: "1" then "2" sends 12
                // at once; a lone digit sends after a short pause
                // (PrayerCount.numpad).
                LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 5), spacing: 4) {
                    ForEach(0..<10, id: \.self) { n in
                        Button {
                            typed = PrayerCount.numpad(typed, n)
                            setTo = Double(Int(typed) ?? n)
                            pending?.cancel()
                            if PrayerCount.numpadFull(typed) {
                                commitTyped()
                            } else {
                                pending = Task {
                                    try? await Task.sleep(nanoseconds: PrayerCount.numpadCommitMs * 1_000_000)
                                    if !Task.isCancelled { commitTyped() }
                                }
                            }
                        } label: {
                            Text("\(n)").font(.body.bold()).monospacedDigit().frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .buttonBorderShape(.roundedRectangle(radius: 8))
                        .tint(model.view.prayers == n ? Color(rgb: 0xAA00FF) : nil)
                    }
                }
                Divider()
                HStack {
                    Button("−") { setTo = Double(PrayerCount.step(Int(setTo), -1)) }
                    Text("\(Int(setTo))").font(.title3).monospacedDigit().frame(minWidth: 36)
                        .focusable()
                        .digitalCrownRotation($setTo, from: 0, through: Double(PrayerCount.setMax), by: 1,
                                              sensitivity: .low, isContinuous: false, isHapticFeedbackEnabled: true)
                    Button("+") { setTo = Double(PrayerCount.step(Int(setTo), 1)) }
                }
                Button("set \(Int(setTo))") {
                    Task { await model.prayerSet(Int(setTo)) }
                }
            }
        }
        .navigationTitle("صلاة")
        .onAppear { setTo = Double(model.view.prayers ?? 0) }
    }
}

/// Double tap (finger pinch, Series 9+/Ultra 2+) presses +1 while the prayer
/// screen is up. watchOS 11+; a no-op on 10.
struct DoubleTapPrimary: ViewModifier {
    func body(content: Content) -> some View {
        if #available(watchOS 11.0, *) { content.handGestureShortcut(.primaryAction) } else { content }
    }
}
