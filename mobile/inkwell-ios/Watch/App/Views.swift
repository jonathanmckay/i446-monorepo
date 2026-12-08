import SwiftUI
import NeonWatchCore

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

/// The current block's undone rituals (RitualListActivity.kt): swipe right
/// to complete; tap -1g to dictate or scribble the block's goal; -1l/-1t
/// carry the voice-input placeholder. The -1ibx row carries dtd's badge.
struct RitualListView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        let rows = RitualLabels.rows(for: model.view.status).filter { !model.inFlight.contains($0.tag) }
        List {
            if let s = model.view.staleNote {
                Text(s).font(.footnote).foregroundStyle(.red)
            }
            if rows.isEmpty {
                Text(model.view.block == nil ? "outside block hours" : "all done")
                    .foregroundStyle(.secondary)
            }
            ForEach(rows) { row in
                rowView(row)
                    .listItemTint(Color(rgb: row.rgb))
                    .swipeActions(edge: .leading, allowsFullSwipe: true) {
                        Button {
                            Task { await model.complete(row.tag) }
                        } label: {
                            Label("done", systemImage: "checkmark")
                        }
                        .tint(.green)
                    }
            }
        }
        .navigationTitle("-1n \(model.view.block ?? "")")
        .task { await model.refresh() }
    }

    @ViewBuilder
    private func rowView(_ row: RitualRow) -> some View {
        if row.tag == RitualLabels.goalTag {
            TextFieldLink(prompt: Text("-1g goal")) {
                HStack {
                    Text(row.text)
                    Spacer()
                    Image(systemName: "pencil").foregroundStyle(.secondary)
                }
            } onSubmit: { text in
                Task { await model.goal(text) }
            }
        } else if RitualLabels.voicePlaceholderTags.contains(row.tag) {
            HStack {
                Text(row.text)
                Spacer()
                Image(systemName: "mic").foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
            .onTapGesture { model.say("\(row.tag) voice input: coming") }
        } else {
            Text(row.text)
        }
    }
}

/// صلاة: a big +1 (the old single tap) and a −/+ stepper with the crown to
/// set any count (PrayerSetActivity.kt).
struct PrayerView: View {
    @EnvironmentObject var model: AppModel
    @State private var setTo: Double = 0

    var body: some View {
        ScrollView {
            VStack(spacing: 8) {
                Text("صلاة today").font(.caption).foregroundStyle(.secondary)
                Text(model.view.prayersText)
                    .font(.system(size: 40, weight: .bold, design: .rounded))
                    .monospacedDigit()
                Button {
                    Task { await model.prayerPlusOne() }
                } label: {
                    Text("+1").font(.title2.bold()).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(rgb: 0xAA00FF))
                .modifier(DoubleTapPrimary())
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
