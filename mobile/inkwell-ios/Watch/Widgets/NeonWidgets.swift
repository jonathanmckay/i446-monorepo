import SwiftUI
import WidgetKit
import NeonWatchCore

/// The four complications of the Wear app: -1n, day points, hcb, hcmp. They
/// render from the App Group cache and refresh it with one shared fetch.
@main
struct NeonWidgets: WidgetBundle {
    var body: some Widget {
        Neg1nWidget()
        DayPointsWidget()
        HcbWidget()
        HcmpWidget()
    }
}

struct NeonEntry: TimelineEntry {
    let date: Date
    let view: NeonView
}

struct NeonProvider: TimelineProvider {
    func placeholder(in context: Context) -> NeonEntry { NeonEntry(date: Date(), view: .preview) }

    func getSnapshot(in context: Context, completion: @escaping (NeonEntry) -> Void) {
        completion(NeonEntry(date: Date(), view: context.isPreview ? .preview : SharedStore.shared.view()))
    }

    /// Entries where the picture changes without new data: when the status
    /// turns stale, at block starts/ends, at midnight. Re-asked in 15 min.
    func getTimeline(in context: Context, completion: @escaping (Timeline<NeonEntry>) -> Void) {
        Task {
            await NeonSync.fetchIfOlder(than: 60)
            let now = Date()
            let store = SharedStore.shared
            var dates: Set<Date> = [now]
            let staleAt = store.snapshot.status.updatedAt.addingTimeInterval(NeonConfig.freshWithin + 1)
            if staleAt > now { dates.insert(staleAt) }
            for s in NudgeLogic.slots(from: now) {
                if s.start > now { dates.insert(s.start) }
                if s.end > now { dates.insert(s.end) }
            }
            if let midnight = Calendar.current.nextDate(after: now, matching: DateComponents(hour: 0), matchingPolicy: .nextTime) {
                dates.insert(midnight)
            }
            let entries = dates.sorted().prefix(12).map { NeonEntry(date: $0, view: store.view(at: $0)) }
            completion(Timeline(entries: Array(entries), policy: .after(now.addingTimeInterval(15 * 60))))
        }
    }
}

private let families: [WidgetFamily] = [.accessoryCircular, .accessoryRectangular, .accessoryInline, .accessoryCorner]

// MARK: -1n

struct Neg1nWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "neg1n", provider: NeonProvider()) { e in
            Neg1nView(v: e.view)
                .widgetURL(NeonConfig.ritualsURL)
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("-1n")
        .description("This block's five rituals; tap to complete one.")
        .supportedFamilies(families)
    }
}

struct Neg1nView: View {
    let v: NeonView
    @Environment(\.widgetFamily) private var family
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var completionColor: Color { renderingMode == .fullColor ? .green : .primary }

    private var completionMark: some View {
        Image(systemName: "checkmark.circle.fill")
            .foregroundStyle(completionColor)
            .widgetAccentable()
    }

    var body: some View {
        switch family {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                VStack(spacing: 2) {
                    Text(v.stale ? "\(v.block ?? "—")?" : (v.block ?? "—"))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(v.stale ? .red : .primary)
                    if v.isComplete {
                        completionMark.font(.system(size: 27, weight: .bold))
                    } else {
                        RitualBars(done: v.done, spacing: 2).frame(width: 30, height: 16)
                    }
                }
            }
            .accessibilityLabel(v.isComplete ? "-1n \(v.block ?? "") complete" : "-1n \(v.neg1nShort)")
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    if v.isComplete {
                        completionMark
                        Text("-1n \(v.block ?? "") done").font(.headline)
                    } else {
                        Text("-1n \(v.neg1nShort)").font(.headline)
                    }
                    Spacer()
                }
                RitualBars(done: v.done).frame(height: 16)
                Text(v.isComplete ? "All \(v.total) rituals complete" : (v.staleNote ?? RitualLabels.summary(v.status)))
                    .font(.caption2)
                    .foregroundStyle(v.stale ? .red : .secondary)
                    .lineLimit(1)
            }
        case .accessoryCorner:
            if v.isComplete {
                completionMark
                    .font(.title2)
                    .widgetLabel { Text("\(v.block ?? "") done") }
            } else {
                Text(v.block ?? "—")
                    .font(.title3)
                    .widgetLabel {
                        Gauge(value: Double(v.doneCount), in: 0...Double(v.total)) {
                            Text("-1n")
                        } currentValueLabel: {
                            Text(v.stale ? "?" : "\(v.doneCount)")
                        }
                    }
            }
        default:
            if v.isComplete {
                Label("-1n \(v.block ?? "") done", systemImage: "checkmark.circle.fill")
            } else {
                Text("-1n \(v.neg1nShort)" + (v.stale ? " stale" : ""))
            }
        }
    }
}

// MARK: day points

struct DayPointsWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "daypoints", provider: NeonProvider()) { e in
            DayPointsView(v: e.view)
                .widgetURL(NeonConfig.homeURL)
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("分 today")
        .description("Today's points against 1440.")
        .supportedFamilies(families)
    }
}

struct DayPointsView: View {
    let v: NeonView
    @Environment(\.widgetFamily) private var family
    private var text: String { v.pointsText + (v.numbersStale && v.pointsText != "-" ? "?" : "") }
    private var value: Double { Double(min(max(v.numbersToday ? (v.numbers.points ?? 0) : 0, 0), v.numbers.pointsMax)) }
    private var gauge: some View {
        Gauge(value: value, in: 0...Double(v.numbers.pointsMax)) { Text("分") } currentValueLabel: { Text(text) }
    }

    var body: some View {
        switch family {
        case .accessoryCircular:
            gauge.gaugeStyle(.accessoryCircular)
        case .accessoryRectangular:
            VStack(alignment: .leading) {
                Text("分 today").font(.caption2).foregroundStyle(.secondary)
                Text(text).font(.title2).monospacedDigit()
                gauge.gaugeStyle(.accessoryLinearCapacity).labelsHidden()
            }
        case .accessoryCorner:
            Text(text).monospacedDigit().widgetLabel { gauge }
        default:
            Text("分 \(text)")
        }
    }
}

// MARK: hcb (plain text: the score runs far below 0, no gauge can show that)

struct HcbWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "hcb", provider: NeonProvider()) { e in
            HcbView(v: e.view)
                .widgetURL(NeonConfig.homeURL)
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("hcb")
        .description("Calories today and hcbp+hcbc against 131.")
        .supportedFamilies(families)
    }
}

struct HcbView: View {
    let v: NeonView
    @Environment(\.widgetFamily) private var family
    private var mark: String { v.numbersStale ? "?" : "" }

    var body: some View {
        switch family {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                VStack(spacing: 0) {
                    Text("hcb").font(.system(size: 10)).foregroundStyle(.secondary)
                    Text(v.hcbScoreText + mark).font(.system(size: 16, weight: .semibold)).monospacedDigit()
                        .minimumScaleFactor(0.5).lineLimit(1)
                }
                .padding(2)
            }
        case .accessoryRectangular:
            VStack(alignment: .leading) {
                Text("hcb" + mark).font(.caption2).foregroundStyle(.secondary)
                Text(v.hcbText).font(.headline).monospacedDigit().minimumScaleFactor(0.6).lineLimit(1)
            }
        case .accessoryCorner:
            Text(v.hcbScoreText).monospacedDigit().minimumScaleFactor(0.5)
                .widgetLabel { Text("hcb" + mark) }
        default:
            Text("hcb \(v.hcbText)\(mark)")
        }
    }
}

// MARK: hcmp (tap: +1 at once, landing on the prayer screen for the stepper)

struct HcmpWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "hcmp", provider: NeonProvider()) { e in
            HcmpView(v: e.view)
                .widgetURL(NeonConfig.prayerPlusURL)
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("صلاة")
        .description("Prayers today; one tap adds a prayer.")
        .supportedFamilies(families)
    }
}

struct HcmpView: View {
    let v: NeonView
    @Environment(\.widgetFamily) private var family
    private var mark: String { v.numbersStale ? "?" : "" }

    var body: some View {
        switch family {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                VStack(spacing: 0) {
                    Text("صلاة").font(.system(size: 10)).foregroundStyle(.secondary)
                    Text(v.prayersText + mark).font(.system(size: 20, weight: .semibold)).monospacedDigit()
                }
            }
        case .accessoryRectangular:
            VStack(alignment: .leading) {
                Text("hcmp" + mark).font(.caption2).foregroundStyle(.secondary)
                Text(v.hcmpText).font(.headline).lineLimit(1).minimumScaleFactor(0.6)
            }
        case .accessoryCorner:
            Text(v.prayersText).monospacedDigit()
                .widgetLabel { Text("صلاة" + mark) }
        default:
            Text(v.hcmpText + mark)
        }
    }
}
