import SwiftUI
import InkwellCore

struct JanusView: View {
    @ObservedObject var store: JanusStore
    var onSettings: () -> Void

    @State private var fillTarget: FillTarget? = nil
    @State private var editTarget: TimelineRow? = nil
    @State private var deleteTarget: TimelineRow? = nil
    @State private var pointsText = ""

    /// A gap to fill, or "start now" from the header's +.
    struct FillTarget: Identifiable {
        let id = UUID()
        let gap: TimelineRow?
    }

    /// The Neon tabs (2026-12-12): nil selection = this timeline.
    @StateObject private var neon = NeonTabsStore()
    @FocusState private var cmdFocused: Bool
    @Environment(\.scenePhase) private var phase

    /// A sheet / confirm / alert is up → the store's background poll waits.
    private var interacting: Bool {
        fillTarget != nil || editTarget != nil || deleteTarget != nil || store.pointsAsk != nil
    }

    private var deleteTitle: String {
        deleteTarget?.isEvent == true ? "hide this calendar event?" : "delete this Toggl entry?"
    }
    /// Every event is hidden from janus only (2026-11-12, hide_only): Google
    /// Calendar is never touched from the phone.
    static func deleteMessage(_ r: TimelineRow) -> String {
        "\(r.start)–\(r.end) " + (r.isEvent ? r.title + " · hidden from janus only" : r.desc)
    }

    /// One text line per row with a hairline of air (2026-11-12 density request).
    static let rowInsets = EdgeInsets(top: 2, leading: 14, bottom: 2, trailing: 14)

    private func scrollToDefault(_ proxy: ScrollViewProxy, animated: Bool) {
        let keys = store.rowKeys
        guard let i = store.defaultScrollIndex, i < keys.count else { return }
        let key = keys[i]
        // Next runloop: the List must have laid out the just-published rows.
        DispatchQueue.main.async {
            if animated { withAnimation { proxy.scrollTo(key, anchor: .center) } }
            else { proxy.scrollTo(key, anchor: .center) }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HeaderView(title: store.title, status: store.status, onLongPress: onSettings,
                       onRetry: { store.reload() })
            // Neon tabs (2026-12-12): janus, then every Neon sheet, like the
            // terminal's ^T strip. A sheet replaces everything below with the
            // server's page for it; the bottom bar hides with the timeline.
            if !neon.tabs.isEmpty { NeonStripView(store: neon) }
            if let sheet = neon.selected, let url = neon.url(for: sheet) {
                NeonWebView(url: url).id(neon.reloads)
            } else {
            // Back/forward day navigation (2026-10-22): ‹ steps to earlier days
            // (the CLI's ctrl+/), › returns toward today (ctrl+=), disabled on
            // today. A past day shows its date + a "today" jump; its rows swipe
            // like today's (2026-10-26), only the bottom bar hides.
            // Each control is a ≥44×44 pt hit area (2026-10-26: "tap target to
            // previous days is too small"); the glyphs stay the same size, and
            // the bar's own padding shrinks to absorb the taller targets.
            HStack(spacing: 0) {
                Button { store.prevDay() } label: { Image(systemName: "chevron.left").dayNavTarget() }
                    .buttonStyle(.plain)
                if !store.viewingToday {
                    Text(store.dayLabel).foregroundStyle(Theme.accent)
                    Button { store.goToday() } label: { Text("today").dayNavTarget() }.buttonStyle(.plain)
                }
                Spacer()
                Button { store.nextDay() } label: { Image(systemName: "chevron.right").dayNavTarget() }
                    .buttonStyle(.plain)
                    .disabled(store.viewingToday)
                    .opacity(store.viewingToday ? 0.3 : 1)
            }
            .font(Theme.monoSmall).foregroundStyle(Theme.dim)
            .padding(.horizontal, 2)
            .background(Theme.bg)
            // Habit strip (2026-11-10, "for janus CLI and iOS ... only show the
            // -1n tasks that are not done ... calories ... on the hcb line"):
            // the terminal's two chip lines, as the server resolved them.
            if store.viewingToday, let t = store.timeline, !t.habits.isEmpty {
                HabitStripView(lines: t.habits)
            }
            ScrollViewReader { proxy in
            List {
                // Rows keyed by TimelineRow.listKeys (2026-11-12), not position:
                // the 60 s background refresh may insert a row above an open swipe.
                ForEach(Array(zip(store.rowKeys, store.rows)), id: \.0) { _, r in
                    if r.isDivider {
                        DividerRowView(row: r)
                            .listRowBackground(Theme.bg).listRowSeparator(.hidden)
                            .listRowInsets(JanusView.rowInsets)
                    } else {
                        TimelineRowView(row: r)
                            .listRowBackground(Theme.bg)
                            .listRowInsets(JanusView.rowInsets)
                            // No rule between rows (2026-11-12: JM "remove the
                            // lines between entries"); the dividers already hide theirs.
                            .listRowSeparator(.hidden)
                            // Swipe right all the way = did (2026-10-22 janus note #2 + round 3
                            // #2): log / stop+log / convert / fill fire on a full swipe, the
                            // label shows the 分 it will credit, and a success haptic lands
                            // once the server registers it. /api/log is idempotent by the
                            // server ledger; done-current/convert are guarded in-flight.
                            // Past days swipe too (2026-10-26): writes carry the viewed
                            // date; an event there only logs (is_past), never starts.
                            .swipeActions(edge: .leading, allowsFullSwipe: true) {
                                if r.canSwipeRight && (store.viewingToday || !r.isEvent || r.isPast) {
                                    Button {
                                        if r.isGap { fillTarget = FillTarget(gap: r) } else { store.onRight(r) }
                                    } label: { Label(r.rightLabel, systemImage: r.isGap ? "plus" : "checkmark") }
                                    .tint(r.isGap ? .blue : Theme.done)
                                }
                            }
                            // Swipe left all the way = resume (a fresh timer, same desc +
                            // project); half way reveals the options (2026-10-25: "add
                            // delete on swipe left, combine split and edit buttons"):
                            // edit (the sheet carries split ▲/▼) · delete (confirmed;
                            // not for a running or already-logged entry, which the
                            // server refuses anyway). Tint, not .destructive role: that
                            // role animates the row away before the confirm.
                            .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                if r.isEvent {
                                    // Calendar event: hide from janus only (2026-11-12: JM
                                    // "swipe left should hide from janis only"); the
                                    // calendar itself is never touched from here.
                                    Button { deleteTarget = r } label: { Label("hide", systemImage: "eye.slash") }
                                        .tint(.red)
                                } else if r.canSwipeLeft && !r.isLocal && !r.isPending {
                                    if !r.running {
                                        Button { store.resume(r) } label: { Label("resume", systemImage: "play.fill") }
                                            .tint(.blue)
                                    }
                                    Button { editTarget = r } label: { Label("edit · split", systemImage: "pencil") }
                                        .tint(Theme.edit)
                                    if !r.running && !r.logged {
                                        Button { deleteTarget = r } label: { Label("delete", systemImage: "trash") }
                                            .tint(.red)
                                    }
                                }
                            }
                            // Not disabled while a write is in flight
                            // (2026-12-15): the store queues the next one and
                            // the row answers at once (JanusStore.act).
                    }
                }
                if store.rows.isEmpty && store.loadedOnce {
                    Text("nothing tracked yet").font(Theme.mono).foregroundStyle(Theme.dim)
                        .frame(maxWidth: .infinity).listRowBackground(Theme.bg)
                }
            }
            .listStyle(.plain)
            // Dense rows (2026-11-12: JM "collapse the line of whitespace between
            // entries so it is more information dense"): the List's 44 pt minimum
            // row height, not the row's own padding, was the gap.
            .environment(\.defaultMinListRowHeight, 1)
            .scrollContentBackground(.hidden)
            .background(Theme.bg)
            .refreshable { store.requestDefaultScroll(); await store.load() }
            // Default position = the last completed entry (2026-10-26), on
            // open (cached paint included), day switch, refresh, and after a
            // new time is set; the store bumps scrollTick for each.
            .onAppear { scrollToDefault(proxy, animated: false) }
            .onChange(of: store.scrollTick) { _, _ in scrollToDefault(proxy, animated: true) }
            }
            }
        }
        .background(Theme.bg)
        .safeAreaInset(edge: .bottom) {
            // Live timer card sits just above the command bar (2026-10-21: moved
            // down from the header). Shown only while something is running. The
            // whole bottom bar (timer + command bar) hides on a past-day view —
            // both act on today, so there is nothing to do here.
            if store.viewingToday && neon.selected == nil {
                JanusBottomBar(store: store, focus: $cmdFocused,
                               onEdit: { t in editTarget = t },
                               onPlus: { fillTarget = FillTarget(gap: nil) })
            }
        }
        .task {
            // Not while one is already out: the launch foreground refresh
            // may have started it (JanusStore.refreshIfStale).
            if !store.loadedOnce && !store.loading { await store.load() }
            // Lite poll every 60 s while this screen is up (2026-11-12: JM "any
            // way to keep janus more up to date in the background?"); the
            // store gates each tick (today, idle, no sheet, online).
            store.startPolling()
            // "open with the text box" (2026-10-19): the command bar takes focus on launch.
            try? await Task.sleep(for: .milliseconds(350))
            if neon.selected == nil { cmdFocused = true }
        }
        .task { await neon.load() }
        // A sheet has no command bar: drop the keyboard with it.
        .onChange(of: neon.selected) { _, s in if s != nil { cmdFocused = false } }
        .onDisappear { store.stopPolling() }
        .onChange(of: phase) { _, p in store.sceneActive = (p == .active) }
        .onChange(of: interacting) { _, v in store.interacting = v }
        .sheet(item: $fillTarget) { t in
            FillSheet(gap: t.gap) { desc, start, end, project in
                store.fill(desc: desc, start: start, end: end, project: project) }
        }
        .confirmationDialog(deleteTitle, isPresented: isPresented($deleteTarget),
                            titleVisibility: .visible, presenting: deleteTarget) { r in
            Button(r.isEvent ? "hide" : "delete", role: .destructive) { store.delete(r) }
            Button("cancel", role: .cancel) {}
        } message: { r in
            Text(Self.deleteMessage(r))
        }
        // Keep-top split: the new (later) piece's sheet opens after reload.
        .modifier(OpenRowSheet(store: store, target: $editTarget))
        .sheet(item: $editTarget) { r in
            EditSheet(row: r, dayRows: store.rows, loadCodes: { await store.projectCodes() },
                      onSave: { d, s, e, p, t in store.edit(r, desc: d, start: s, end: e, project: p, tags: t) },
                      onSplit: { mode in store.split(r, mode: mode) })
        }
        // Same question the CLI asks (lib/janus_done.py): a total or a rate.
        .alert("points?", isPresented: isPresented($store.pointsAsk), presenting: store.pointsAsk) { a in
            TextField("40 or .5/m", text: $pointsText)
            Button("log") { store.answerPoints(a, pointsText); pointsText = "" }
            Button("cancel", role: .cancel) { pointsText = "" }
        } message: { a in
            Text("\(a.desc) · \(a.minutes)m" + (a.current.map { " · now \($0)" } ?? ""))
        }
        // 中文 logged with no kid tag (JM 2026-12-29): already saved, so this
        // only asks. "not now" leaves it and the server notes it in new-notes.
        .alert("中文 has no kid tag", isPresented: isPresented($store.kidAsk), presenting: store.kidAsk) { a in
            Button("Theo") { store.answerKid(a, "xk20") }
            Button("Ren") { store.answerKid(a, "xk22") }
            Button("not now", role: .cancel) { store.answerKid(a, nil) }
        } message: { _ in
            Text("It is logged. Whose lesson was it?")
        }
        .onChange(of: store.pointsAsk?.current) { _, cur in
            if let cur { pointsText = String(cur) }
        }
    }
}

/// Timer card + command bar. Its own view so the text being typed is this
/// view's state, not JanusView's (2026-12-15, "responsiveness of janus ios
/// too low"): with `cmd` on the parent, every keystroke re-evaluated the
/// whole screen, the timeline List included. The + is never disabled: a
/// command sent while another write is in flight waits its turn in the
/// store (JanusStore.run) instead of vanishing with the cleared field.
struct JanusBottomBar: View {
    @ObservedObject var store: JanusStore
    var focus: FocusState<Bool>.Binding
    var onEdit: (TimelineRow) -> Void
    var onPlus: () -> Void
    @State private var cmd = ""

    var body: some View {
        VStack(spacing: 0) {
            if let r = store.running {
                CurrentTimerCard(row: r, busy: r.isPending,
                                 onDone: { t in store.onRight(t) }, onEdit: onEdit)
            }
            // Command bar + "start now" at the bottom right (2026-10-20).
            EntryBar(placeholder: "coffee 1400-1415 @epcn · same as the CLI", text: $cmd,
                     focus: focus,
                     onSubmit: { store.run($0) },
                     onPlus: onPlus)
        }
    }
}

/// The live timer, pinned above the list: description in its project color,
/// project · since · elapsed (ticks every second), done / edit buttons.
struct CurrentTimerCard: View {
    let row: TimelineRow?
    let busy: Bool
    var onDone: (TimelineRow) -> Void
    var onEdit: (TimelineRow) -> Void

    var body: some View {
        Group {
            if let r = row {
                TimelineView(.periodic(from: .now, by: 1)) { ctx in
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(TagChips.line("▶ " + r.desc, color: Color(hex: r.resolvedColor), chips: r.chips))
                                .font(Theme.mono).lineLimit(2)
                            Text([r.project.isEmpty ? nil : "@" + r.project, "since " + r.start,
                                  CurrentTimerCard.elapsed(since: r.start, now: ctx.date),
                                  r.points.map { "[\($0)]" }].compactMap { $0 }.joined(separator: " · "))
                                .font(Theme.monoSmall).foregroundStyle(Theme.dim)
                        }
                        Spacer(minLength: 6)
                        Button { onEdit(r) } label: { Image(systemName: "pencil").font(.title3) }
                            .buttonStyle(.plain).foregroundStyle(Theme.edit)
                        Button { onDone(r) } label: { Image(systemName: "checkmark.circle.fill").font(.title) }
                            .buttonStyle(.plain).foregroundStyle(Theme.done)
                    }
                    .disabled(busy)
                }
            } else {
                Text("no timer running · type above to start one")
                    .font(Theme.monoSmall).foregroundStyle(Theme.dim)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 10)
        .background(Color(white: 0.07)).clipShape(RoundedRectangle(cornerRadius: 8))
        .padding(.horizontal, 14).padding(.bottom, 6)
    }

    /// "HH:MM" start today → "1h07m" / "42m". Past midnight the start was
    /// yesterday; janus splits at the day barrier, so treat it as today.
    static func elapsed(since hhmm: String, now: Date) -> String {
        let parts = hhmm.split(separator: ":").compactMap { Int($0) }
        guard parts.count == 2 else { return "" }
        var c = Calendar.current.dateComponents([.year, .month, .day], from: now)
        c.hour = parts[0]; c.minute = parts[1]; c.second = 0
        guard let start = Calendar.current.date(from: c) else { return "" }
        var secs = Int(now.timeIntervalSince(start))
        if secs < 0 { secs += 86400 }
        let h = secs / 3600, m = (secs % 3600) / 60, s = secs % 60
        return h > 0 ? String(format: "%dh%02dm", h, m) : String(format: "%dm%02ds", m, s)
    }
}

/// `.sheet(item:)` identity = the Toggl id (edit sheets open on entries only;
/// list rows themselves are keyed by position since gaps have no id).
extension TimelineRow: Identifiable {}

extension View {
    /// A day-nav control's hit area: at least 44×44 pt, all of it tappable.
    func dayNavTarget() -> some View {
        frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
    }
    @ViewBuilder func sheetMedium() -> some View {
        #if os(iOS)
        self.presentationDetents([.medium])
        #else
        self
        #endif
    }
    @ViewBuilder func sheetLarge() -> some View {
        #if os(iOS)
        self.presentationDetents([.large])
        #else
        self
        #endif
    }
}

/// A 地支 divider: block label left, same size as the rows (2026-11-12: JM
/// "block titles should be same size as regular text"), then right-aligned
/// the block's 分 and its -1₦ ritual score as a red chip, like the web page
/// (.div .bp / .n1) and the terminal (2026-11-12: JM "blocks should show
/// points for block and -1n points per block"). Nothing when both are nil.
struct DividerRowView: View {
    let row: TimelineRow
    var body: some View {
        HStack(spacing: 8) {
            Text(row.label).font(Theme.mono).foregroundStyle(Theme.dim)
            Spacer(minLength: 8)
            if let p = row.displayBlockPts {
                Text("\(p)分").font(Theme.mono).foregroundStyle(Theme.fg)
                    .fixedSize(horizontal: true, vertical: false)
            }
            if let n = row.blockN1 {
                Text("\(n)").font(Theme.monoSmall).fontWeight(.bold).foregroundStyle(.white)
                    .padding(.horizontal, 5).padding(.vertical, 1)
                    .background(Color(hex: "#b3261e"))
                    .clipShape(RoundedRectangle(cornerRadius: 4))
            }
        }
    }
}

/// A row's title followed by its tags as chips: each tag on its own fill, the
/// colour of what the tag stands for (never the entry's project colour), as
/// the terminal draws them. One attributed string, so the line still wraps
/// and truncates as text. A tag with no colour is dim "#tag".
enum TagChips {
    static func line(_ head: String, color: Color, chips: [TagChip]) -> AttributedString {
        var out = AttributedString(head)
        out.foregroundColor = color
        for c in chips {
            out += AttributedString(" ")
            var chip = AttributedString(c.bg.isEmpty ? c.text : " " + c.text + " ")
            if c.bg.isEmpty {
                chip.foregroundColor = Theme.dim
            } else {
                chip.backgroundColor = Color(hex: c.bg)
                chip.foregroundColor = Color(hex: c.ink, fallback: .white)
                chip.inlinePresentationIntent = .stronglyEmphasized
            }
            out += chip
        }
        return out
    }

    /// Black or white, whichever reads on a fill of this "#rrggbb" (project
    /// chips on the edit sheet: the palette runs from navy to yellow).
    static func ink(on hex: String) -> Color {
        var h = hex; if h.hasPrefix("#") { h.removeFirst() }
        guard h.count == 6, let v = UInt32(h, radix: 16) else { return .white }
        let r = Double((v >> 16) & 0xff), g = Double((v >> 8) & 0xff), b = Double(v & 0xff)
        return (0.299 * r + 0.587 * g + 0.114 * b) > 150 ? .black : .white
    }
}

/// The edit sheet's tag box: chips wrap like words and the last subview (the
/// add field) takes what is left of its line, or a line of its own when less
/// than `fieldMin` is left.
struct TagFlow: Layout {
    var spacing: CGFloat = 6
    var fieldMin: CGFloat = 120

    private func arrange(_ subviews: Subviews, width: CGFloat) -> (frames: [CGRect], height: CGFloat) {
        var sizes: [CGSize] = [], lines: [Int] = [], xs: [CGFloat] = [], heights: [CGFloat] = [0]
        var x: CGFloat = 0
        for (i, v) in subviews.enumerated() {
            var s = v.sizeThatFits(.unspecified)
            let isField = i == subviews.count - 1
            let need = isField ? fieldMin : min(s.width, width)
            if x > 0 && x + need > width { x = 0; heights.append(0) }
            if isField {
                s = v.sizeThatFits(ProposedViewSize(width: width - x, height: nil))
                s.width = width - x
            } else { s.width = min(s.width, width) }
            sizes.append(s); lines.append(heights.count - 1); xs.append(x)
            heights[heights.count - 1] = max(heights[heights.count - 1], s.height)
            x += s.width + spacing
        }
        var tops: [CGFloat] = [], y: CGFloat = 0
        for h in heights { tops.append(y); y += h + spacing }
        let frames = sizes.indices.map { i in
            CGRect(x: xs[i], y: tops[lines[i]] + (heights[lines[i]] - sizes[i].height) / 2,
                   width: sizes[i].width, height: sizes[i].height)
        }
        return (frames, max(0, y - spacing))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let w = proposal.width ?? 320
        return CGSize(width: w, height: arrange(subviews, width: w).height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let frames = arrange(subviews, width: bounds.width).frames
        for (v, f) in zip(subviews, frames) {
            v.place(at: CGPoint(x: bounds.minX + f.minX, y: bounds.minY + f.minY),
                    proposal: ProposedViewSize(width: f.width, height: f.height))
        }
    }
}

struct TimelineRowView: View {
    let row: TimelineRow
    var body: some View {
        let color: Color = row.isGap ? Theme.dim : Color(hex: row.resolvedColor)
        // start · title … duration · 分 (2026-10-22 janus notes #3/#4: start
        // time only on the left, time and points right-justified).
        HStack(spacing: 10) {
            Text(row.displayMeta).font(Theme.mono).foregroundStyle(Theme.dim)
                .fixedSize(horizontal: true, vertical: false)
            Text(TagChips.line(row.displayHead, color: color, chips: row.chips)).font(Theme.mono).lineLimit(2)
                .opacity(row.logged && !row.running ? 0.55 : 1)
            Spacer(minLength: 8)
            Text(row.rightMeta).font(Theme.mono).foregroundStyle(Theme.dim)
                .fixedSize(horizontal: true, vertical: false)
        }
    }
}

/// Fill a gap (start/end prefilled) or start something "now" (ongoing).
struct FillSheet: View {
    let gap: TimelineRow?
    var onSave: (String, String, String, String) -> Void   // desc, start, end, project
    @Environment(\.dismiss) private var dismiss
    @State private var desc = ""
    @State private var start = ""
    @State private var end = ""
    @State private var project = ""
    @State private var ongoing = false
    @FocusState private var descFocused: Bool

    var body: some View {
        NavigationStack {
            Form {
                TextField("description", text: $desc).focused($descFocused)
                TextField("project code (or @code in the description)", text: $project)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                TextField("start HH:MM", text: $start)
                Toggle("ongoing (no end)", isOn: $ongoing)
                if !ongoing { TextField("end HH:MM", text: $end) }
            }
            .font(Theme.mono)
            .navigationTitle(gap.map { "fill \($0.start)–\($0.end)" } ?? "start now")
            // Shared KeyRow (2026-10-25) as a sheet keyboard toolbar: inside
            // this NavigationStack it is the keyboard accessory, so the Form
            // scrolls the focused field above it rather than under it.
            .keyRowToolbar()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("save") {
                        let d = desc.trimmingCharacters(in: .whitespaces)
                        guard !d.isEmpty else { Toaster.shared.show("description required"); return }
                        onSave(d, start.trimmingCharacters(in: .whitespaces),
                               ongoing ? "" : end.trimmingCharacters(in: .whitespaces),
                               project.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "@")))
                        dismiss()
                    }
                }
            }
        }
        .onAppear {
            if let g = gap { start = g.start; end = g.end }
            else {
                let f = DateFormatter(); f.dateFormat = "HH:mm"
                start = f.string(from: Date()); ongoing = true
            }
            descFocused = true
        }
        .sheetMedium()
    }
}

/// Opens the edit sheet for whatever row the store asks for (a keep-top
/// split's new piece, JanusStore.openRow). Its own modifier so JanusView's
/// long body chain stays cheap for the type checker.
struct OpenRowSheet: ViewModifier {
    @ObservedObject var store: JanusStore
    @Binding var target: TimelineRow?
    func body(content: Content) -> some View {
        content.onChange(of: store.openRow) { _, r in
            guard let r else { return }
            store.openRow = nil
            target = r
        }
    }
}

/// Edit desc / times / project, or split the entry top / bottom.
struct EditSheet: View {
    let row: TimelineRow
    /// The day's rows: where the tag suggestions and server chip colours come from.
    var dayRows: [TimelineRow] = []
    var loadCodes: () async -> [String]
    /// desc, start, end, project, tags (nil = tags untouched, so the request
    /// leaves them out and the server keeps what the entry has).
    var onSave: (String, String, String, String, [String]?) -> Void
    var onSplit: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var desc = ""
    @State private var start = ""
    @State private var end = ""
    @State private var project = ""
    @State private var codes: [String] = []
    @State private var tags: [String] = []
    @State private var newTag = ""
    @FocusState private var tagFocused: Bool

    private func addTag(_ raw: String) {
        tags = TagEdit.adding(raw, to: tags)
        newTag = ""
    }

    /// One solid chip, the way the timeline draws a tag: the tag's own fill
    /// and ink, or grey for a tag that stands for nothing with a colour.
    private func chipLabel(_ text: String, _ c: TagChip) -> some View {
        Text(text).font(Theme.monoSmall).fontWeight(.bold)
            .foregroundStyle(c.bg.isEmpty ? Theme.fg : Color(hex: c.ink, fallback: .white))
            .padding(.horizontal, 7).padding(.vertical, 3)
            .background(c.bg.isEmpty ? Color(white: 0.27) : Color(hex: c.bg))
            .clipShape(RoundedRectangle(cornerRadius: 4))
    }

    /// One box (JM 2026-12-30: "have the add tag be the same textbox as
    /// no-tags"): the current tags as chips (tap one to remove it) with the
    /// add field after the last chip, on the same line while it fits. Empty,
    /// the field's placeholder is what says "no tags". Return, a space or a
    /// comma turns what was typed into a chip; save takes whatever is left.
    /// Below it the one-tap adds: the value and kid tags, then the day's
    /// other tags. Every chip wears the colour of what it stands for (value
    /// tier, kid, or the project whose code it is), as on the timeline.
    @ViewBuilder private var tagsSection: some View {
        let known = TagEdit.knownChips(dayRows)
        Section("tags") {
            TagFlow {
                ForEach(tags, id: \.self) { t in
                    Button { tags.removeAll { $0 == t } } label: {
                        chipLabel(TagEdit.chip(t, known: known).text + " ✕", TagEdit.chip(t, known: known))
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("tag-chip-" + t)
                    .accessibilityLabel("remove tag " + t)
                }
                TextField(tags.isEmpty ? "no tags · add tag (# optional)" : "add tag", text: $newTag)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                    .onSubmit { addTag(newTag) }
                    .onChange(of: newTag) { _, v in
                        if let last = v.last, last == " " || last == "," || last == "，" { addTag(v) }
                    }
                    .focused($tagFocused)
                    .accessibilityIdentifier("tag-add-field")
            }
            .id("tag-box")
            let picks = TagEdit.suggestions(current: tags, rows: dayRows)
            if !picks.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(picks, id: \.self) { t in
                            Button { addTag(t) } label: {
                                chipLabel("+ " + TagEdit.chip(t, known: known).text, TagEdit.chip(t, known: known))
                            }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("tag-pick-" + t)
                            .accessibilityLabel("add tag " + t)
                        }
                    }
                }
            }
        }
    }

    /// The project codes as chips in their project colours (2026-12-30: "right
    /// now everything on the edit page is black and white"); the entry's own
    /// code is ringed.
    private var codeChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(codes.filter { !$0.isEmpty }, id: \.self) { c in
                    let hex = ProjectColors.hex(for: c)
                    Button { project = c } label: {
                        Text(c).font(Theme.monoSmall).fontWeight(.bold)
                            .foregroundStyle(TagChips.ink(on: hex))
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Color(hex: hex))
                            .clipShape(RoundedRectangle(cornerRadius: 4))
                            .padding(2)
                            .overlay(RoundedRectangle(cornerRadius: 6)
                                .stroke(Theme.fg, lineWidth: c == project ? 2 : 0))
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("code-pick-" + c)
                    .accessibilityLabel("project " + c)
                }
            }
            .padding(.vertical, 1)
        }
    }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
            Form {
                TextField("description", text: $desc)
                TextField("start HH:MM", text: $start)
                TextField(row.running ? "end (blank = still running)" : "end HH:MM", text: $end)
                TextField("project code (free text)", text: $project)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                    // The code in its project colour, like its timeline row.
                    .foregroundStyle(Color(hex: ProjectColors.hex(for: project)))
                    .accessibilityIdentifier("project-field")
                if codes.count > 1 { codeChips }
                tagsSection
                Section {
                    Button("split ▲ (keep top)") { onSplit("top"); dismiss() }
                    Button("split ▼ (keep bottom)") { onSplit("bottom"); dismiss() }
                }
            }
            // The tag box sits low on the sheet: once the keyboard is up,
            // bring it (and the picks under it) above the key row.
            .onChange(of: tagFocused) { _, on in
                guard on else { return }
                Task {
                    try? await Task.sleep(for: .milliseconds(450))
                    withAnimation { proxy.scrollTo("tag-box", anchor: .center) }
                }
            }
            }
            .font(Theme.mono)
            .navigationTitle("edit \(row.start)–\(row.end)")
            .keyRowToolbar()   // same KeyRow as the fill sheet (2026-10-25)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("save") {
                        // A tag still sitting in the field counts as added.
                        let final = TagEdit.adding(newTag, to: tags)
                        onSave(desc.trimmingCharacters(in: .whitespaces), start.trimmingCharacters(in: .whitespaces),
                               end.trimmingCharacters(in: .whitespaces), project,
                               final == row.tags ? nil : final)
                        dismiss()
                    }
                }
            }
        }
        .onAppear {
            desc = row.desc; start = row.start; end = row.running ? "" : row.end; project = row.project
            codes = [row.project]; tags = row.tags
        }
        .task {
            var all = await loadCodes()
            if !all.contains(row.project) { all.insert(row.project, at: 0) }
            if !all.isEmpty { codes = all }
        }
        .sheetLarge()
    }
}


/// The janus habit strip: one horizontally scrolling line of solid chips per
/// server line (white mono text on the chip's own fill, like the terminal).
struct HabitStripView: View {
    let lines: [[HabitChip]]
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(Array(line.enumerated()), id: \.offset) { _, c in
                            Text(c.text)
                                .font(Theme.monoSmall).fontWeight(.bold)
                                .foregroundStyle(.white)
                                .padding(.horizontal, 6).padding(.vertical, 1)
                                .background(Color(hex: c.bg, fallback: Color(white: 0.27)))
                                .clipShape(RoundedRectangle(cornerRadius: 4))
                        }
                    }
                    .padding(.horizontal, 12)
                }
            }
        }
        .padding(.vertical, 4)
        .background(Theme.bg)
    }
}
