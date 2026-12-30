import SwiftUI
import InkwellCore

struct DtdView: View {
    @ObservedObject var store: DtdStore
    var onSettings: () -> Void

    @State private var valuePrompt: DtdTask? = nil
    @State private var valueText = ""
    @State private var delayTarget: DtdTask? = nil
    @State private var delayOptions = DelayOptions.empty
    @State private var addText = ""
    @State private var editing: (task: DtdTask, fields: DtdEditFields)? = nil
    @State private var splitTarget: DtdTask? = nil
    @State private var formOpen: (task: DtdTask, form: DtdForm)? = nil
    @FocusState private var addFocused: Bool
    @Environment(\.openURL) private var openURL

    var body: some View {
        VStack(spacing: 0) {
            HeaderView(title: store.title, status: store.status, onLongPress: onSettings,
                       onRetry: { store.reload() })
            filterBar
            taskList
        }
        .background(Theme.bg)
        .safeAreaInset(edge: .bottom) {
            // New task at the bottom right (2026-10-20); + with an empty field
            // just focuses it.
            EntryBar(placeholder: "task (N) [pts] @code", text: $addText, focus: $addFocused,
                     onSubmit: { store.add($0) }, onPlus: { addFocused = true })
        }
        .task {
            if !store.loadedOnce { await store.load(refresh: false) }
            // Follow terminal dtd's order while on screen (2026-12-05: "changing
            // the order in one triggers a change in the other"). .task cancels
            // this when the view goes away; iOS suspends it in the background.
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(15))
                if Task.isCancelled { break }
                await store.poll()
            }
        }
        .modifier(ValuePrompt(task: $valuePrompt, text: $valueText, store: store))
        .modifier(DelayDialog(task: $delayTarget, options: delayOptions, store: store))
        .sheet(isPresented: Binding(get: { editing != nil }, set: { if !$0 { editing = nil } })) {
            if let e = editing {
                DtdEditSheet(task: e.task, fields: e.fields) { f in store.applyEdit(e.task, f) }
            }
        }
        .sheet(item: $splitTarget) { t in
            DtdSplitSheet(task: t) { pts, mins, name, keep in store.split(t, pts: pts, minutes: mins, name: name, keep: keep) }
        }
        .sheet(isPresented: Binding(get: { formOpen != nil }, set: { if !$0 { formOpen = nil } })) {
            if let o = formOpen {
                DtdFormSheet(form: o.form) { values in store.submitForm(o.task, o.form, values: values) }
            }
        }
    }

    /// Fuzzy filter box (wave 2 #1, 2026-10-22), the native mirror of the dtd
    /// web filter. Typing narrows the list as a subsequence match; submitting a
    /// query that matches nothing "refills" — moves the text into the add bar
    /// and focuses it, so a failed search becomes a new task (one return to
    /// filter, another to add), like the terminal dtd's one dual-purpose box.
    private var filterBar: some View {
        HStack(spacing: 8) {
            contextChips
            TextField("filter", text: $store.filter)
                .font(Theme.mono).autocorrectionDisabled()
                #if os(iOS)
                .textInputAutocapitalization(.never)
                #endif
                .submitLabel(.search)
                .onSubmit {
                    if !store.filter.isEmpty && store.textMatched.isEmpty {
                        addText = store.filter; store.filter = ""; addFocused = true
                    }
                }
            if !store.filter.isEmpty {
                Button { store.filter = "" } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(Theme.dim)
                }.buttonStyle(.plain)
            }
            sortButton
        }
        .padding(.horizontal, 14).padding(.vertical, 6)
    }

    /// Context chips (2026-12-26): tap one of 💻 📱 🖐️ 🚶 to show only that
    /// kind of task, tap it again for everything. They take the place of the
    /// decorative filter glyph.
    private var contextChips: some View {
        HStack(spacing: 2) {
            ForEach(DtdTask.contextChips, id: \.self) { c in
                Button {
                    withAnimation(.snappy) { store.ctxFilter = (store.ctxFilter == c) ? "" : c }
                } label: {
                    Text(c).font(.system(size: 15))
                        .padding(.horizontal, 3).padding(.vertical, 2)
                        .background(store.ctxFilter == c ? Theme.dim.opacity(0.3) : Color.clear,
                                    in: RoundedRectangle(cornerRadius: 6))
                        .opacity(store.ctxFilter == c ? 1 : 0.4)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("show \(c) tasks")
            }
        }
    }

    /// The terminal's ctrl-t (2026-11-08): tap cycles default → project →
    /// time, long-press opens the named list. Rows slide to their new slots.
    /// A hardware keyboard's ctrl-t hits the same cycle.
    private var sortButton: some View {
        let pick = Binding(get: { store.sort },
                           set: { s in withAnimation(.snappy) { store.setSort(s) } })
        return Menu {
            Picker("sort", selection: pick) {
                ForEach(DtdSort.allCases, id: \.self) { s in Text("\(s.glyph)  \(s.label)").tag(s) }
            }
        } label: {
            Text(store.sort.glyph).font(Theme.mono)
                .foregroundStyle(store.sort == .standard ? Theme.dim : Theme.accent)
                .frame(minWidth: 28, minHeight: 28)
        } primaryAction: {
            withAnimation(.snappy) { store.cycleSort() }
        }
        .background {
            Button("") { withAnimation(.snappy) { store.cycleSort() } }
                .keyboardShortcut("t", modifiers: .control)
                .opacity(0).allowsHitTesting(false).accessibilityHidden(true)
        }
    }

    private var taskList: some View {
        // ScrollViewReader so a task becoming active (▶ start / 😈 claim) can
        // scroll the list back to the top where it was just reordered.
        ScrollViewReader { proxy in
            let rows = store.visibleTasks
            List {
                ForEach(rows) { t in
                    TaskRow(task: t, startedNow: store.startedId == t.id)
                        .id(t.id)
                        // Tap a 📦 outcome to show or hide its inputs (terminal ctrl-o, 2026-12-08).
                        .contentShape(Rectangle())
                        // Tap 😈 -1ibx to open the inbox holding the most unread (terminal ctrl-l, 2026-12-17).
                        .onTapGesture {
                            if t.groupParent && t.groupSize > 0 { withAnimation(.snappy) { store.toggleGroup(t) } }
                            else if !t.link.isEmpty { openLink(t) }
                        }
                        .listRowBackground(store.startedId == t.id ? Theme.done
                                           : store.revealId == t.id ? Theme.accent.opacity(0.25) : Theme.bg)
                        .listRowSeparatorTint(Color(white: 0.15))
                        .swipeActions(edge: .leading, allowsFullSwipe: true) { doneButton(t) }
                        .swipeActions(edge: .trailing, allowsFullSwipe: true) { trailingButtons(t) }
                        // Long-press: project focus (terminal ctrl-f, 2026-12-06).
                        .contextMenu {
                            if !t.link.isEmpty {
                                Button { openLink(t) } label: { Label("open \(t.linkName) inbox", systemImage: "envelope.open") }
                            }
                            if store.focus.on {
                                Button { store.toggleFocus("") } label: { Label("end focus on \(store.focus.domain)", systemImage: "scope") }
                            } else if !t.domain.isEmpty {
                                Button { store.toggleFocus(t.domain) } label: { Label("focus \(t.domain)", systemImage: "scope") }
                            }
                            Button(role: .destructive) { store.delete(t) } label: { Label("delete", systemImage: "trash") }
                        }
                        .disabled(store.inFlight.contains(t.id))
                }
                if rows.isEmpty && store.loadedOnce {
                    Text(!store.filter.isEmpty ? "no match · ↵ to add “\(store.filter)”"
                         : store.ctxFilter.isEmpty ? "nothing due · 🎉" : "no \(store.ctxFilter) tasks")
                        .font(Theme.mono).foregroundStyle(Theme.dim)
                        .frame(maxWidth: .infinity).listRowBackground(Theme.bg)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Theme.bg)
            #if os(iOS)
            // Drag the list to dismiss the entry keyboard (complements the
            // keyboard toolbar's "Done" in EntryBar).
            .scrollDismissesKeyboard(.interactively)
            #endif
            .refreshable { await store.load(refresh: true) }
            .onChange(of: store.scrollTick) {
                guard let top = store.visibleTasks.first?.id else { return }
                withAnimation { proxy.scrollTo(top, anchor: .top) }
            }
            .onChange(of: store.revealTick) {
                guard let id = store.revealId else { return }
                withAnimation { proxy.scrollTo(id, anchor: .center) }
            }
            .animation(.easeOut(duration: 0.4), value: store.revealId)
            .animation(.easeOut(duration: 0.4), value: store.startedId)
        }
    }

    /// Leading edge = Android's right-swipe = done. A full swipe commits
    /// (user request 2026-10-20: "can't swipe all the way to complete");
    /// /api/done is idempotent by id since 2026-10-19, so a double fire or a
    /// retry can never double-credit. A variable habit still asks its value.
    ///
    /// The destructive role is for its animation only (2026-12-29, "swipe
    /// animation should travel all the way across"): a plain button's row
    /// stopped about 60% of the way over, sprang back and vanished in place;
    /// a destructive one rides off the far edge on a full swipe. Only when the
    /// row leaves at once: a form or value-prompt card stays put until it is
    /// answered, so it keeps the plain button. The tint keeps it green.
    private func doneButton(_ t: DtdTask) -> some View {
        Button(role: t.form.isEmpty && !t.variablePrompt ? .destructive : nil) {
            if !t.form.isEmpty { openForm(t) }
            else if t.variablePrompt { valueText = t.prefillValue(); valuePrompt = t } else { store.complete(t, value: nil) }
        } label: {
            if !t.form.isEmpty { Label("form", systemImage: "list.bullet.clipboard") }
            else { Label(t.points.map { "done +\($0)分" } ?? "done", systemImage: "checkmark") }
        }
        .tint(Theme.done)
    }

    /// Trailing edge = left swipe. `start` is the primary action (declared
    /// first, so it sits at the edge) and a full left swipe fires it directly;
    /// +1d / delay remain as secondary buttons a partial swipe reveals.
    ///
    /// Green and worded "start now" (JM 2026-12-30: "so I know why it
    /// disappeared to the top"). iOS draws swipe actions as small pills and
    /// a full left swipe never fills the row, so the pill alone does not
    /// explain the jump: the started row itself then goes green and reads
    /// "start now" for 2 s at the top (TaskRow.startedNow, DtdStore.startedId).
    @ViewBuilder
    private func trailingButtons(_ t: DtdTask) -> some View {
        Button { store.start(t) } label: { Label("start now", systemImage: "play.fill") }.tint(Theme.done)
        Button { store.delayDay(t) } label: { Label("+1d", systemImage: "calendar") }.tint(.orange)
        Button { openDelay(t) } label: { Label("delay", systemImage: "alarm") }.tint(.gray)
        // Round 3 #5: edit (ctrl-g) and split / done-so-far (ctrl-p), as in the CLI.
        Button { openEdit(t) } label: { Label("edit", systemImage: "pencil") }.tint(Theme.edit)
        Button { splitTarget = t } label: { Label("split", systemImage: "scissors") }.tint(.teal)
        // Last, so it is never the full-swipe action. No confirm: the row goes
        // at once and an undo toast covers mistakes (DtdStore.delete).
        Button { store.delete(t) } label: { Label("delete", systemImage: "trash") }.tint(.red)
    }

    /// The 😈 -1ibx card's link: the inbox with the most unread. The server
    /// sends the desktop target (Gmail web, imessage://, slack://open); on the
    /// phone the Gmail and Messages apps are tried first, each falling back
    /// to the next when iOS has nothing to open it with.
    private func openLink(_ t: DtdTask) {
        guard let url = URL(string: t.link) else { return }
        var tries: [URL] = []
        if url.host == "mail.google.com" { tries += ["googlegmail://"].compactMap { URL(string: $0) } }
        if url.scheme == "imessage" { tries += ["messages://", "sms:"].compactMap { URL(string: $0) } }
        tries.append(url)
        openFirst(tries, name: t.linkName)
    }

    private func openFirst(_ urls: [URL], name: String) {
        guard let u = urls.first else {
            Toaster.shared.show("couldn't open the \(name) inbox")
            return
        }
        openURL(u) { ok in if !ok { openFirst(Array(urls.dropFirst()), name: name) } }
    }

    private func openEdit(_ t: DtdTask) {
        Task {
            switch await store.editFields(t) {
            case .success(let f): editing = (t, f)
            case .failure(let e):
                Toaster.shared.show("couldn't load \(t.title) for editing: \(e.message)",
                                    retry: { openEdit(t) })
                store.reload()   // the row may be gone (closed elsewhere): redraw the truth
            }
        }
    }

    /// Survey card (0s, 1s, xk887, …): fetch its form and open it, like
    /// Enter on the card in terminal dtd. No form on the server → complete.
    private func openForm(_ t: DtdTask) {
        Task {
            switch await store.form(t) {
            case .form(let f): formOpen = (t, f)
            case .none:
                if t.variablePrompt { valueText = t.prefillValue(); valuePrompt = t } else { store.complete(t, value: nil) }
            case .failed: break
            }
        }
    }

    private func openDelay(_ t: DtdTask) {
        Task {
            delayOptions = await store.delayOptions() ?? .empty
            delayTarget = t
        }
    }
}

/// Variable habit: ask for its value before completing (web's submitVal).
private struct ValuePrompt: ViewModifier {
    @Binding var task: DtdTask?
    @Binding var text: String
    let store: DtdStore

    func body(content: Content) -> some View {
        content.alert(task?.title ?? "", isPresented: isPresented($task), presenting: task) { t in
            TextField("value", text: $text)
                #if os(iOS)
                .keyboardType(.numberPad)
                #endif
            Button("done") { store.complete(t, value: text) }
            Button("skip") { store.complete(t, value: "") }
            Button("cancel", role: .cancel) {}
        } message: { t in
            // The server's own question ("CPAP quality (1-3)", "xk22 minutes (Ren)"), 2026-10-25.
            Text(t.variableLabel.isEmpty ? "value?" : t.variableLabel)
        }
    }
}

/// ⏰ picker: remaining 地支 blocks today plus the fixed minute trio, fetched
/// fresh each time it opens so the block list is never stale.
private struct DelayDialog: ViewModifier {
    @Binding var task: DtdTask?
    let options: DelayOptions
    let store: DtdStore
    /// "N days…" opens a number alert for this task (the CLI's typed-N row).
    @State private var customTask: DtdTask? = nil
    @State private var customText = ""

    func body(content: Content) -> some View {
        content.confirmationDialog("⏰ delay", isPresented: isPresented($task), titleVisibility: .visible,
                                   presenting: task) { t in
            // ↻ first (JM 2026-12-17: "delay next occurrence should be at top
            // not in middle"), then today's blocks and minutes, then the day rows.
            Button("↻ next occurrence / one day") { store.delayDays(t, days: 0) }
            ForEach(options.blocks, id: \.hour) { b in
                Button("\(b.glyph) " + String(format: "%02d:00", b.hour)) { store.delayHour(t, hour: b.hour) }
            }
            ForEach(options.minutes, id: \.self) { m in
                Button(m % 60 == 0 ? "+\(m / 60)h" : "+\(m)m") { store.delayMinutes(t, minutes: m) }
            }
            // Day rows, same set as the CLI schedule screen (📅 1天 / 2天 / 7天 / typed N).
            Button("📅 +1 day") { store.delayDays(t, days: 1) }
            Button("📅 +2 days") { store.delayDays(t, days: 2) }
            Button("📅 +7 days") { store.delayDays(t, days: 7) }
            Button("✎ N days…") {
                // Let the dialog finish dismissing before the alert presents.
                Task { try? await Task.sleep(for: .milliseconds(400)); customText = ""; customTask = t }
            }
            Button("cancel", role: .cancel) {}
        } message: { t in
            Text(t.title)
        }
        .alert("delay N days", isPresented: isPresented($customTask), presenting: customTask) { t in
            TextField("days", text: $customText)
                #if os(iOS)
                .keyboardType(.numberPad)
                #endif
            Button("delay") {
                if let n = Int(customText.trimmingCharacters(in: .whitespaces)), (0...366).contains(n) {
                    store.delayDays(t, days: n)
                }
            }
            Button("cancel", role: .cancel) {}
        } message: { t in
            Text(t.title + " · 0 = next occurrence")
        }
    }
}

/// Title in the domain color, right-justified (time)[value] like the terminal
/// and the web.
struct TaskRow: View {
    let task: DtdTask
    /// Just started by a swipe or tap: for 2 s the row is a green "start now"
    /// banner (its background is set by the list), then the usual ▶ row.
    var startedNow = false
    var body: some View {
        if startedNow {
            HStack(spacing: 10) {
                Text("▶ start now").font(Theme.mono).fontWeight(.bold).foregroundStyle(.white)
                    .fixedSize().accessibilityIdentifier("start-now-banner")
                Text(task.title).font(Theme.mono).foregroundStyle(.white.opacity(0.85)).lineLimit(1)
                Spacer(minLength: 8)
                Abacus()
            }
            .padding(.vertical, 4)
        } else { row }
    }

    @ViewBuilder private var row: some View {
        // Agent-claimed rows go grey with 😈 (web: .row.agent); the task whose
        // timer is live gets ▶ and a brighter bar (2026-10-20 phone request).
        // An input an agent owns (🤖) is dimmed too, as in terminal dtd.
        let agentRow = task.agent || task.owner == "agent"
        let color: Color = agentRow ? Theme.dim : Color(hex: task.color)
        // No left color bar (JM 2026-12-07: "don't need the color bar on the
        // left"; it was not a tap target). The title carries the domain color;
        // a grey agent row keeps it on its meta instead.
        // Name on one row (JM 2026-12-11: "fit task name on one row and put
        // time and points down if needed"): the title never wraps to make room
        // for (time)[pts]. If title + meta fit side by side, one line; else the
        // title takes the full first line and the meta drops right-aligned
        // under it. A title too long even alone shrinks a little, then truncates.
        // A working claim spins on its own row, not in a list-wide banner
        // (JM 2026-12-25: "the spinner should be on the task").
        let title = HStack(spacing: 4) {
            if task.agent { Spinner().foregroundStyle(Theme.dim) }
            Text(task.prefix + task.title + task.countSuffix)
                .font(Theme.mono).foregroundStyle(color).lineLimit(1)
        }
        // Time/value meta at the task-text size (wave 2 #2, 2026-10-22):
        // the (time)[pts] column was monoSmall against a mono title and
        // read as an afterthought; match it to the title.
        let meta = HStack(spacing: 10) {
            if task.running { Abacus().foregroundStyle(Theme.accent) }
            Text(task.meta).font(Theme.mono)
                .foregroundStyle(agentRow ? Color(hex: task.color) : Theme.dim)
        }
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) {
                title.fixedSize(horizontal: true, vertical: false)
                Spacer(minLength: 8)
                meta.fixedSize()
            }
            VStack(alignment: .leading, spacing: 2) {
                title.minimumScaleFactor(0.75).truncationMode(.tail)
                HStack { Spacer(minLength: 0); meta }
            }
        }
        // A group input sits under its 📦 outcome, indented with └ (web: 1.2em).
        .padding(.leading, task.groupChild ? 14 : 0)
        .padding(.vertical, 4)
    }
}

/// The 🧮 abacus glyph marking the one task whose Toggl timer is live. The
/// running row is a state (分 are being counted), not an indeterminate wait,
/// so it gets a steady abacus rather than the star spinner. SF Symbol `abacus`
/// is iOS 18+; the app targets iOS 17, so a Text glyph is the equivalent.
struct Abacus: View {
    var body: some View {
        Text("🧮").font(Theme.mono)
    }
}

/// Claude Code's shifting star, drawn at the head of a row a 😈 agent is
/// mid-turn on. Same frames and 10 fps cadence as terminal dtd
/// (`SPIN` in tools/did/dtd-ticker.py), replacing the web's rotating ◐
/// (JM 2026-12-26: "make the spinner for iOS match what it is for CLI").
struct Spinner: View {
    /// U+FE0E after each glyph forces text presentation: ✳ (U+2733) is
    /// emoji-capable and iOS would otherwise draw the green-box emoji, which
    /// also ignores foregroundStyle.
    private static let frames: [String] = "·✢✳✶✻✽✻✶✳✢".map { "\($0)\u{FE0E}" }
    private static let fps = 10.0

    var body: some View {
        TimelineView(.periodic(from: Date(timeIntervalSinceReferenceDate: 0), by: 1 / Self.fps)) { ctx in
            let tick = Int(ctx.date.timeIntervalSinceReferenceDate * Self.fps)
            // The glyphs come from a fallback font with uneven advances; the
            // widest frame reserves the slot so the title does not jitter.
            Text(Self.frames[5]).font(Theme.mono).hidden()
                .overlay { Text(Self.frames[tick % Self.frames.count]).font(Theme.mono) }
        }
    }
}

/// Optional-item presentation binding: non-nil → presented; dismiss → nil.
func isPresented<T>(_ item: Binding<T?>) -> Binding<Bool> {
    Binding(get: { item.wrappedValue != nil }, set: { if !$0 { item.wrappedValue = nil } })
}
