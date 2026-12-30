import Foundation

/// One row of dtd's /api/tasks.
public struct DtdTask: Identifiable, Equatable, Hashable {
    public let id: String
    public let raw: String            // full Todoist content incl. (N)/[N]/{N} — what /api/done and /api/start take
    public let title: String          // annotation-stripped display text
    public let est: Int?              // (N) minutes
    public let points: Int?           // [N] or {N}
    public let color: String          // "#rrggbb" per domain, resolved server-side
    public let domain: String
    public let recurring: Bool
    public let variablePrompt: Bool   // ask for a value before completing (variable habits)
    public let scheduledTime: Date?   // Todoist due datetime when the task carries a time-of-day → hidden until it arrives (later-today defer)
    public let agent: Bool            // a Claude session is mid-turn on it (/claim) → 😈, grey
    public let running: Bool          // its Toggl timer is the live one (dtd Enter / janus /d) → ▶
    public let agentDone: Bool        // the claiming agent thinks it's finished → ✅ on the left (2026-10-22)
    public let form: String           // survey card (0s, 1s, xk887, …): opens a form instead of a timer; "" = none
    public let variableLabel: String  // the server's prompt text ("CPAP quality (1-3)"), "" if none (2026-10-25)
    public let runningSince: Double   // start epoch of its live timer when the value prompt should open prefilled, else 0 (2026-11-22)
    public let prefillBaseSecs: Int   // seconds already on today's finished entries (hiit: the cell is the day's total)
    // Task groups ("bundling", lib/dtd_groups.py, 2026-11-23): the server lays a
    // group out as one block, the outcome (📦) then its due inputs (└) beneath it.
    public let groupParent: Bool      // this row is an outcome with inputs → 📦
    public let groupChild: Bool       // an input listed under its outcome → └, indented
    public let parentId: String       // the outcome's Todoist id for an input, else ""
    public let owner: String          // "agent" (🤖, an agent works this input) / "waiting" (🔔) / ""
    public let ctx: String            // task context glyph 📱/🖐️/🚶, "" for 💻 (lib/task_context.py, 2026-12-05)
    // Collapsed groups (2026-12-08): on an outcome, how many inputs it has and
    // the block's overall time and value (lib/dtd_groups.rollup). `points`
    // stays the outcome's own [N], what closing it pays.
    public let groupSize: Int
    public let groupPts: Int?
    public let groupMin: Int?
    // Inbox badge (2026-12-17): "✉3" on an inbox habit, "em:1 e个:0 sm:0 si:2"
    // on the 😈 -1ibx ritual card, whose `link` opens the busiest inbox
    // (`linkName` = that inbox's badge label). "" when there is none.
    public let badge: String
    public let link: String
    public let linkName: String
    /// Started today or claimed by an agent: terminal dtd lifts the row to a
    /// top tier, where it shows even under a collapsed 📦.
    public let lifted: Bool

    public init(id: String, raw: String, title: String, est: Int?, points: Int?, color: String,
                domain: String, recurring: Bool, variablePrompt: Bool, scheduledTime: Date? = nil,
                agent: Bool = false, running: Bool = false, form: String = "", agentDone: Bool = false,
                variableLabel: String = "", runningSince: Double = 0, prefillBaseSecs: Int = 0,
                groupParent: Bool = false, groupChild: Bool = false, parentId: String = "", owner: String = "", ctx: String = "",
                groupSize: Int = 0, groupPts: Int? = nil, groupMin: Int? = nil,
                badge: String = "", link: String = "", linkName: String = "", lifted: Bool = false) {
        self.id = id; self.raw = raw; self.title = title; self.est = est; self.points = points
        self.color = color; self.domain = domain; self.recurring = recurring; self.variablePrompt = variablePrompt
        self.scheduledTime = scheduledTime; self.agent = agent; self.running = running; self.form = form
        self.agentDone = agentDone; self.variableLabel = variableLabel
        self.runningSince = runningSince; self.prefillBaseSecs = prefillBaseSecs
        self.groupParent = groupParent; self.groupChild = groupChild; self.parentId = parentId; self.owner = owner; self.ctx = ctx
        self.groupSize = groupSize; self.groupPts = groupPts; self.groupMin = groupMin
        self.badge = badge; self.link = link; self.linkName = linkName; self.lifted = lifted
    }

    /// What the value prompt opens with: the running timer's minutes so far
    /// (plus today's earlier sessions for hiit), "" when the server sent no
    /// start time. Same arithmetic as web dtd's openVal.
    public func prefillValue(now: Date = Date()) -> String {
        guard running, runningSince > 0 else { return "" }
        let secs = Double(prefillBaseSecs) + max(0, now.timeIntervalSince1970 - runningSince)
        return String(max(1, Int((secs / 60).rounded())))
    }

    /// A task is "active" when it's the live timer (▶) or a Claude session has
    /// claimed it (😈). Active rows float to the top of dtd.
    public var isActive: Bool { running || agent }

    /// Added on the phone while offline; no Todoist id until its add syncs.
    public var isLocal: Bool { id.hasPrefix("local-") }

    /// Copy with a flipped `running` flag — fields are `let`, so optimistic
    /// "this is now the live timer" updates rebuild the row.
    public func withRunning(_ v: Bool) -> DtdTask { copy(running: v) }

    /// Copy with a new [N] (an outcome's points drop as its inputs are paid).
    public func withPoints(_ p: Int?) -> DtdTask { copy(points: .some(p)) }

    private func copy(running: Bool? = nil, points: Int?? = nil, groupPts: Int?? = nil) -> DtdTask {
        DtdTask(id: id, raw: raw, title: title, est: est, points: points ?? self.points, color: color,
                domain: domain, recurring: recurring, variablePrompt: variablePrompt,
                scheduledTime: scheduledTime, agent: agent, running: running ?? self.running, form: form,
                agentDone: agentDone, variableLabel: variableLabel, runningSince: runningSince,
                prefillBaseSecs: prefillBaseSecs, groupParent: groupParent, groupChild: groupChild,
                parentId: parentId, owner: owner, ctx: ctx,
                groupSize: groupSize, groupPts: groupPts ?? self.groupPts, groupMin: groupMin,
                badge: badge, link: link, linkName: linkName, lifted: lifted)
    }

    /// The rows that move with row `i`: an outcome (groupParent) takes the
    /// groupChild rows right after it, as terminal dtd's _follow does when an
    /// outcome leaves for the running/started tier (JM 2026-11-24: a group
    /// moves as one block); any other row moves alone.
    public static func blockRange(_ list: [DtdTask], at i: Int) -> Range<Int> {
        guard list.indices.contains(i) else { return i..<i }
        var j = i + 1
        if list[i].groupParent {
            while j < list.count, list[j].groupChild, !list[j].groupParent { j += 1 }
        }
        return i..<j
    }

    /// Collapsed groups (JM 2026-12-08): an outcome's inputs stay out of the
    /// list until its 📦 row is tapped open. An input still shows when it is
    /// running, an agent's or started today (`lifted`), when a filter is typed
    /// (so it can be found), or when its outcome is not in the list (nothing
    /// to tap).
    public static func collapsed(_ list: [DtdTask], expanded: Set<String>, filtering: Bool) -> [DtdTask] {
        if filtering { return list }
        let heads = Set(list.filter { $0.groupParent && $0.groupSize > 0 }.map(\.id))
        return list.filter { t in
            !(t.groupChild && heads.contains(t.parentId) && !expanded.contains(t.parentId)
              && !t.running && !t.agent && !t.lifted)
        }
    }

    /// Context chips (2026-12-26, "select an emoji and filter on that type of
    /// task"): the four glyphs of lib/task_context.py.
    public static let contextChips = ["💻", "📱", "🖐️", "🚶"]

    /// Does this row belong to the picked context? `ctx` holds the non-💻
    /// glyphs, so 💻 means none; "" picks everything. U+FE0F is stripped on
    /// both sides: only 🖐️ carries it, and "🖐️🚶".contains("🖐") is false.
    public func fitsContext(_ pick: String) -> Bool {
        let want = pick.replacingOccurrences(of: "\u{FE0F}", with: "")
        if want.isEmpty { return true }
        let have = ctx.replacingOccurrences(of: "\u{FE0F}", with: "")
        return want == "💻" ? have.isEmpty : have.contains(want)
    }

    /// The header's "N left": the rows on screen with no filter typed, which
    /// is what terminal dtd's "N tasks" counts (fzf's total: a collapsed 📦
    /// is one row, its hidden inputs none). JM 2026-12-17: "does 'number
    /// left' line up with dtd cli?" It was every row the server sent.
    public static func leftCount(_ list: [DtdTask], expanded: Set<String>) -> Int {
        collapsed(list, expanded: expanded, filtering: false).count
    }

    /// The subtask count shown right after an outcome's name, "" for none.
    public var countSuffix: String { groupSize > 0 ? " \(groupSize)" : "" }

    /// Ticking an input lowers its outcome's [N] at once (terminal dtd's
    /// apply_pending_pays, 2026-12-03: "it takes like 10s for the points to
    /// come off the main task"); the server's own decrement lands on the next
    /// load. `by` < 0 puts the points back (the done failed).
    public static func payParent(_ list: [DtdTask], child: DtdTask, by paid: Int) -> [DtdTask] {
        guard !child.parentId.isEmpty, paid != 0 else { return list }
        return list.map { t in
            guard t.id == child.parentId, let p = t.points else { return t }
            // The rollup max(P, sum of inputs) drops by the same amount.
            return t.copy(points: .some(max(0, p - paid)),
                          groupPts: .some(t.groupPts.map { max(0, $0 - paid) }))
        }
    }

    /// True when the task is deferred to later TODAY: it has a time-of-day and
    /// that time is still in the future on the current calendar day. dtd hides
    /// these until their time arrives (same contract as a block/minute snooze);
    /// a date-only due (scheduledTime == nil) is never hidden this way, and a
    /// time already past today stays visible. Bug 2026-10-22: later-today tasks
    /// were showing immediately because the client had no time field to test.
    public func deferredToLaterToday(_ now: Date, calendar: Calendar = .current) -> Bool {
        guard let t = scheduledTime else { return false }
        return t > now && calendar.isDate(t, inSameDayAs: now)
    }

    /// Drop tasks deferred to later today — what the dtd list should show now.
    public static func visible(_ list: [DtdTask], now: Date = Date(), calendar: Calendar = .current) -> [DtdTask] {
        list.filter { !$0.deferredToLaterToday(now, calendar: calendar) }
    }

    /// The terminal's ctrl-t views (tools/did/dtd.sh, 2026-07-14) on the phone
    /// (2026-11-08): standard = server order; project groups by domain
    /// (untagged last); time puts the shortest (N) first (no estimate last).
    /// Active rows (▶/😈) stay pinned on top in every view — on a phone the
    /// live task must never sort below the fold. Ties keep the server order,
    /// via an explicit index rather than relying on sort stability.
    public static func ordered(_ list: [DtdTask], by sort: DtdSort) -> [DtdTask] {
        if sort == .standard { return list }
        func key(_ t: DtdTask) -> (Int, String, Int) {
            switch sort {
            case .project: return (t.domain.isEmpty ? 1 : 0, t.domain, 0)
            case .time: return (t.est == nil ? 1 : 0, "", t.est ?? 0)
            case .standard: return (0, "", 0)
            }
        }
        return list.enumerated().sorted { a, b in
            if a.element.isActive != b.element.isActive { return a.element.isActive }
            let ka = key(a.element), kb = key(b.element)
            if ka != kb { return ka < kb }
            return a.offset < b.offset
        }.map(\.element)
    }
}

/// dtd list order, cycled by the filter-bar button (tap) or ctrl-t; long-press
/// picks one directly. Not persisted: every launch starts in standard, like
/// the terminal's `echo default > "$DTD_VIEW"`.
public enum DtdSort: CaseIterable, Hashable {
    case standard, project, time

    public var next: DtdSort {
        let all = Self.allCases
        return all[(all.firstIndex(of: self)! + 1) % all.count]
    }
    public var glyph: String {
        switch self { case .standard: "≡"; case .project: "▦"; case .time: "⏱" }
    }
    public var label: String {
        switch self { case .standard: "default"; case .project: "project"; case .time: "time · short first" }
    }
}

extension DtdTask {

    /// Parse a server `scheduled` string into a Date, but only when it carries a
    /// time-of-day (an ISO datetime with a `T`). A bare `YYYY-MM-DD` means "due
    /// today, no specific time" → nil, so it is never treated as a later-today
    /// defer. Accepts Z / ±offset (absolute instant) and floating local
    /// datetimes (no zone → parsed in the current time zone).
    public static func parseScheduled(_ s: String) -> Date? {
        guard s.contains("T") else { return nil }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = iso.date(from: s) { return d }
        iso.formatOptions = [.withInternetDateTime]
        if let d = iso.date(from: s) { return d }
        // Floating datetime with no zone (e.g. "2026-10-22T15:00:00"): local.
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = .current
        for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
            f.dateFormat = fmt
            if let d = f.date(from: s) { return d }
        }
        return nil
    }

    /// Row prefix, same order as the web page: ✅ · ▶ running · 😈 agent ·
    /// └ input / 📦 outcome · 🤖 agent-owned · 🔔 waiting · ↻ recurring · 📱/🖐️/🚶 context.
    public var prefix: String {
        (agentDone ? "✅ " : "") + (running ? "▶ " : "") + (agent ? "😈 " : "")
            + (groupChild ? "└ " : (groupParent ? "📦 " : ""))
            + (owner == "agent" ? "🤖 " : "") + (owner == "waiting" ? "🔔 " : "")
            + (recurring ? "↻ " : "") + (ctx.isEmpty ? "" : ctx + " ")
    }

    /// Delete confirm text (2026-12-08). Todoist deletes a recurring task's
    /// whole series, not just today's occurrence, so say so before it goes.
    public var deleteWarning: String {
        recurring
            ? "↻ recurring: this deletes the whole series, not just today. Use delay ↻ next occurrence to skip one."
            : "Deletes the task from Todoist. No points."
    }

    /// Right-justified "(time) [value]" like the terminal and the web.
    /// A 📦 outcome shows its whole block's time and value (2026-12-08).
    public var meta: String {
        // The inbox badge leads, as on the web ("em:1 e个:0 sm:0 si:2 ↗ (5) [10]");
        // ↗ = tapping the row opens the busiest inbox.
        let lead: String? = badge.isEmpty && link.isEmpty ? nil : (badge.isEmpty ? "↗" : badge + (link.isEmpty ? "" : " ↗"))
        if groupSize > 0 {
            return [lead, (groupMin ?? est).map { "(\($0))" }, (groupPts ?? points).map { "[\($0)]" }]
                .compactMap { $0 }.joined(separator: " ")
        }
        return [lead, est.map { "(\($0))" }, points.map { "[\($0)]" }].compactMap { $0 }.joined(separator: " ")
    }

    /// Fallback (N) minutes for domains whose tasks routinely ship without an
    /// explicit time annotation. dtd/web leave these blank, so the phone shows
    /// no time estimate at all (bug 2026-10-22: hcmc/i444 rows had no `(N)`).
    /// These are variable/consumption domains — media (hcmc) and the i444
    /// count habit — where the user enters the real minutes on completion;
    /// the default just gives the row a sensible placeholder estimate.
    public static let domainDefaultEst: [String: Int] = [
        "hcmc": 30, "hcmc2": 30, "i444": 15,
    ]

    /// Resolve a task's display estimate: the server's `(N)`, else the `(N)`
    /// re-parsed from `raw` (in case the server dropped it), else the domain
    /// default. Keeps completion payloads untouched — this is display-only.
    public static func resolveEst(serverEst: Int?, raw: String, domain: String) -> Int? {
        if let e = serverEst { return e }
        if let r = minutesInRaw(raw) { return r }
        return domainDefaultEst[domain]
    }

    /// First `(N)` minutes literal in a raw Todoist content string, if any.
    static func minutesInRaw(_ raw: String) -> Int? {
        guard let m = raw.range(of: #"\(\d+\)"#, options: .regularExpression) else { return nil }
        return Int(raw[m].dropFirst().dropLast())
    }
}

public struct DtdSummary: Equatable {
    public var points: Int
    public var done: Int
    public init(points: Int, done: Int) { self.points = points; self.done = done }
}

/// Project focus (lib/task_focus.py, 2026-12-06): dtd shows one domain until
/// `until`; `hidden` rows were taken out by it. Empty domain = off.
public struct DtdFocus: Equatable {
    public var domain: String
    public var until: Date
    public var hidden: Int
    public init(domain: String = "", until: Date = .distantPast, hidden: Int = 0) {
        self.domain = domain; self.until = until; self.hidden = hidden
    }
    public var on: Bool { !domain.isEmpty }
}

public struct DelayOptions: Equatable {
    public struct Block: Equatable {
        public let glyph: String
        public let hour: Int
        public init(glyph: String, hour: Int) { self.glyph = glyph; self.hour = hour }
    }
    public let blocks: [Block]
    public let minutes: [Int]
    public init(blocks: [Block], minutes: [Int]) { self.blocks = blocks; self.minutes = minutes }
    public static let empty = DelayOptions(blocks: [], minutes: [])
    public var isEmpty: Bool { blocks.isEmpty && minutes.isEmpty }
}

/// One row of janus's /api/timeline. type ∈ divider | gap | entry | event.
public struct TimelineRow: Equatable, Hashable {
    public var type: String
    public var label: String = ""        // divider
    /// Divider 分 (2026-11-12: JM "blocks should show points for block and
    /// -1n points per block"): the block's Σ分 from 0分 (`pts`), the ledger
    /// view of the same (`lpts`), and the -1₦ ritual score (`n1`). All nil on
    /// the lite pass, a failed Excel read, or a 0-分 block (the server omits
    /// zero blocks); the view draws nothing for a nil.
    public var blockPts: Int? = nil
    public var blockLedgerPts: Int? = nil
    public var blockN1: Int? = nil
    public var start: String = ""        // HH:MM (entry/gap/event)
    public var end: String = ""          // HH:MM or "now" for the running entry
    public var minutes: Int = 0
    // entry
    public var id: String = ""
    public var desc: String = ""
    public var project: String = ""
    public var color: String = ""
    public var tags: [String] = []
    /// The tags as chips, each in the colour of what the tag stands for
    /// (server `tag_chips`, 2026-12-26); empty from an older server.
    public var tagChips: [TagChip] = []
    public var running: Bool = false
    public var logged: Bool = false
    public var points: Int? = nil
    /// What a log would credit (server `preview_points`, incl. the 25→30
    /// meeting rounding); parsed but no longer shown (2026-10-25).
    public var previewPoints: Int? = nil
    /// 分 actually credited once logged (server `logged_points`, 2026-10-26).
    public var loggedPoints: Int? = nil
    // event
    public var title: String = ""
    public var isPast: Bool = false
    public var started: Bool = false
    public var startIso: String = ""
    public var endIso: String = ""
    // event delete (2026-10-25): the calendar's own title + Google ids
    public var rawTitle: String = ""
    public var eventId: String = ""
    public var calendarId: String = ""

    public init(type: String) { self.type = type }

    public var isEntry: Bool { type == "entry" }
    /// A timer started on the phone while offline (id "local-…"), not in Toggl yet.
    public var isLocal: Bool { id.hasPrefix("local-") }
    /// The optimistic just-started timer (2026-10-25), shown until the reload
    /// brings the real Toggl entry; it has no id the server knows, so inert.
    public var isPending: Bool { id.hasPrefix("pending-") }
    public var isGap: Bool { type == "gap" }
    public var isEvent: Bool { type == "event" }
    public var isDivider: Bool { type == "divider" }

    /// The 分 a divider shows: Excel's block Σ, else the ledger view when the
    /// Excel read came back empty (the web page prefers `pts` the same way).
    public var displayBlockPts: Int? { blockPts ?? blockLedgerPts }

    /// The colour to draw this row in: the server's, else the local palette
    /// for its project (2026-11-12, ProjectColors) — a pending / offline /
    /// lite row never has to wait for the server to be coloured.
    public var resolvedColor: String { color.isEmpty ? ProjectColors.hex(for: project) : color }

    /// Right-swipe (commit) allowed? Mirrors the web: an already-logged entry
    /// is inert so a reload never invites a re-swipe; dividers do nothing.
    public var canSwipeRight: Bool {
        switch type {
        case "entry": return running || !logged
        case "gap", "event": return true
        default: return false
        }
    }
    /// Left-swipe (edit/split) is for Toggl entries only — a gap or calendar
    /// event isn't a Toggl entry yet.
    public var canSwipeLeft: Bool { isEntry || isEvent }

    /// What the right-swipe backing says it will do — the web's swipe label.
    public var rightLabel: String {
        if isEvent { return isPast ? "log 分 (\(minutes)m)" : (started ? "resume tracking" : "start tracking") }
        if isGap { return "fill" }
        // No 分 estimate on the label (2026-10-25: "should not have estimate
        // of fen"); the server still resolves the credit when it fires.
        return running ? "done (stop + log)" : "log 分"
    }

    /// displayTitle without the tags: the views draw those as chips.
    public var displayHead: String {
        if isGap { return "· empty ·" }
        if isEvent { return "📅 " + title }
        return (running ? "▶ " : (logged ? "✓ " : "")) + desc
    }
    /// One chip per tag. The server's when it sent them, else every tag
    /// uncoloured ("#tag", drawn dim).
    public var chips: [TagChip] {
        tagChips.isEmpty ? tags.map { TagChip(text: "#" + $0, bg: "", ink: "") } : tagChips
    }

    /// Display line, as the Android adapter renders it.
    public var displayTitle: String {
        if isGap { return "· empty ·" }
        if isEvent { return "📅 " + title }
        let prefix = running ? "▶ " : (logged ? "✓ " : "")
        let t = tags.isEmpty ? "" : "  #" + tags.joined(separator: " #")
        return prefix + desc + t
    }
    /// Left column: start time only (2026-10-22, janus note: "time should
    /// just show start time only"); the end is the next row's start.
    public var displayMeta: String { start }

    /// Right-justified column, as the terminal janus renders a row
    /// (_entry_dur_display, JM 2026-11-07 "the log to work like it does in
    /// cli"): the duration, then " [N]" with the 分 credited once the entry
    /// is logged. An unlogged row shows its duration only: no would-be
    /// value, neither the resolved task [N] nor a "~N分" preview.
    public var rightMeta: String {
        if isEntry && logged, let p = loggedPoints { return "\(minutes)m [\(p)]" }
        return "\(minutes)m"
    }
}

/// One chip of the janus habit strip (2026-11-10): the server resolves the
/// text and fill, the phone just draws it. Line 1 = pending 0₦ habit names,
/// YTD standings owed, "ص N"; line 2 = Daily Dozen behind, "hcb ±N", "kcal N".
public struct HabitChip: Equatable, Hashable {
    public let text: String
    public let bg: String        // "#rrggbb"
    public init(text: String, bg: String) { self.text = text; self.bg = bg }
}

/// One tag of a time entry as the server resolved it (2026-12-26, JM: a tag
/// "should match the color of what that tag represent (i.e. it will be
/// different than project color)"). bg "" = no colour of its own: draw dim.
public struct TagChip: Equatable, Hashable {
    public let text: String
    public let bg: String        // "#rrggbb" or ""
    public let ink: String       // "#rrggbb" or ""
    public init(text: String, bg: String, ink: String) { self.text = text; self.bg = bg; self.ink = ink }
}

/// The edit sheet's tags section (2026-12-29, JM: "add a section in time
/// entries detail to add tags (and show current tags)"). The cleaning mirrors
/// tools/janus/mobile.py _parse_tags, which the server applies again.
public enum TagEdit {
    /// Value tags, then the kid tags: the quick picks offered before any
    /// tag seen on the day's other entries.
    public static let quickPicks = ["-1", "-2", "-3", "xk20", "xk22", "xk26"]
    /// mobile.py VALUE_TAG_COLORS / KID_TAG_COLORS, for a chip drawn before
    /// the server has resolved it. Anything else is dim "#tag" until reload.
    static let localColors: [String: (bg: String, ink: String)] = [
        "-1": ("#00bfa5", "#ffffff"), "-2": ("#2979ff", "#ffffff"), "-3": ("#0d3b66", "#ffffff"),
        "xk20": ("#ff9100", "#000000"), "xk22": ("#ffab40", "#000000"), "xk26": ("#ffcc80", "#000000"),
        "自然": ("#2e7d32", "#ffffff"), "其他人": ("#673ab7", "#ffffff"),   // DISPLAY_TAG_COLORS
    ]

    /// Free-typed text → tags: split on commas / whitespace, a leading "#"
    /// dropped ("#-1" is the value tag "-1"), order kept, duplicates dropped.
    public static func clean(_ raw: String) -> [String] {
        var out: [String] = []
        for part in raw.split(whereSeparator: { $0 == "," || $0 == "，" || $0.isWhitespace }) {
            var t = part.trimmingCharacters(in: .whitespaces)
            while t.hasPrefix("#") { t.removeFirst() }
            t = t.trimmingCharacters(in: .whitespaces)
            if !t.isEmpty && !out.contains(t) { out.append(t) }
        }
        return out
    }
    /// `tags` with whatever `raw` names appended (once each).
    public static func adding(_ raw: String, to tags: [String]) -> [String] {
        var out = tags
        for t in clean(raw) where !out.contains(t) { out.append(t) }
        return out
    }
    /// The chip for one tag: the server's (from any row that carries the
    /// tag), else the local value / kid colour, else its project's colour
    /// when the tag is a project code, else dim "#tag".
    public static func chip(_ tag: String, known: [String: TagChip] = [:]) -> TagChip {
        if let c = known[tag] { return c }
        if let c = localColors[tag.lowercased()] { return TagChip(text: tag, bg: c.bg, ink: c.ink) }
        // A tag that is itself a project code wears that project's colour
        // (mobile.py tag_chip: COLORS.get(tag), white ink), 2026-12-30.
        if let hex = ProjectColors.learned[tag] ?? ProjectColors.builtin[tag] {
            return TagChip(text: tag, bg: hex, ink: "#ffffff")
        }
        return TagChip(text: "#" + tag, bg: "", ink: "")
    }
    /// tag → server chip, read off every row whose chips line up with its tags.
    public static func knownChips(_ rows: [TimelineRow]) -> [String: TagChip] {
        var out: [String: TagChip] = [:]
        for r in rows where r.isEntry && r.tags.count == r.tagChips.count {
            for (t, c) in zip(r.tags, r.tagChips) where out[t] == nil { out[t] = c }
        }
        return out
    }
    /// Tags offered as one-tap adds: the quick picks, then the day's other
    /// tags in order of first appearance, minus what the entry already has.
    public static func suggestions(current: [String], rows: [TimelineRow]) -> [String] {
        var out = quickPicks
        for r in rows where r.isEntry { for t in r.tags where !out.contains(t) { out.append(t) } }
        return out.filter { !current.contains($0) }
    }
}

public struct Timeline: Equatable {
    public let rows: [TimelineRow]
    public let trackedMin: Int
    public let points: Int?
    public let date: String
    /// Whether `date` is the live day. False on a back/forward (?offset=) view,
    /// which is read-only. Defaults true so an old cached payload (always
    /// today's) and any non-server construction read as today.
    public let isToday: Bool
    /// The habit strip's non-empty lines (server `habits.line1/line2`), only
    /// on today's full pass; empty on the lite pass, a past day, or a failed
    /// Excel read, and the view draws nothing then.
    public let habits: [[HabitChip]]
    /// One-line neon habit status (server `habits.summary`, 2026-11-12: JM
    /// "the second line of janus should show the status of neon habits"),
    /// e.g. "0₦ 12/17 · 0l 0t notes". "" when the server (older, lite pass,
    /// past day) didn't send one; the header then falls back to its old text.
    public let habitSummary: String
    /// Server `lite: true`: the Toggl-only pass (no calendar, no Neon).
    public let isLite: Bool
    public init(rows: [TimelineRow], trackedMin: Int, points: Int?, date: String, isToday: Bool = true,
                habits: [[HabitChip]] = [], habitSummary: String = "", isLite: Bool = false) {
        self.rows = rows; self.trackedMin = trackedMin; self.points = points
        self.date = date; self.isToday = isToday; self.habits = habits; self.habitSummary = habitSummary
        self.isLite = isLite
    }

    /// Fill what this payload lacks from the one already on screen for the
    /// same day (2026-11-12). The lite pass (and a full pass whose Excel
    /// reads failed) carries none of the Neon-derived fields — Σ分, habit
    /// strip, habit summary, per-divider pts/lpts/n1 — and rows are replaced
    /// wholesale, so without this every 60 s poll would blank them. Only nil
    /// / empty fields are filled; a value the new payload does carry always
    /// wins. Dividers pair by label (the block name, unique within a day).
    /// A different date never inherits anything (midnight rollover).
    public func carrying(from prior: Timeline?) -> Timeline {
        guard let p = prior, p.date == date else { return self }
        let priorDividers = Dictionary(p.rows.filter { $0.isDivider }.map { ($0.label, $0) },
                                       uniquingKeysWith: { a, _ in a })
        var rows = self.rows.map { r -> TimelineRow in
            guard r.isDivider, let q = priorDividers[r.label] else { return r }
            var y = r
            if y.blockPts == nil { y.blockPts = q.blockPts }
            if y.blockLedgerPts == nil { y.blockLedgerPts = q.blockLedgerPts }
            if y.blockN1 == nil { y.blockN1 = q.blockN1 }
            return y
        }
        // The lite pass skips the calendar subprocesses too (`events = []`), so
        // a lite poll would blank every 📅 row until the next full load. Keep
        // the prior payload's events, merged the way the server does (gaps
        // carved around each event's window, then time order). Only onto a
        // lite payload: a full pass with no events means they are gone
        // (hidden / converted), even when its Excel reads failed.
        if isLite, !rows.contains(where: { $0.isEvent }) {
            let events = p.rows.filter { $0.isEvent }
            if !events.isEmpty { rows = Timeline.merging(events: events, into: rows) }
        }
        return Timeline(rows: rows, trackedMin: trackedMin, points: points ?? p.points, date: date,
                        isToday: isToday, habits: habits.isEmpty ? p.habits : habits,
                        habitSummary: habitSummary.isEmpty ? p.habitSummary : habitSummary, isLite: isLite)
    }
    /// Pre-2026-11-12 name; the strip is one of the fields `carrying` fills.
    public func carryingHabits(from prior: Timeline?) -> Timeline { carrying(from: prior) }

    // ── event carry-over (2026-11-12), the client half of build_timeline's
    // steps 2–4 in tools/janus/mobile.py ──────────────────────────────────

    /// Gaps shorter than this are not shown (mobile.py MIN_GAP_MIN).
    public static let minGapMin = 5
    /// 地支 block → start hour (mobile.py BLOCKS). 子 has 22:00.
    public static let blockHours: [String: Int] = [
        "卯": 4, "辰": 6, "巳": 8, "午": 10, "未": 12, "申": 14, "酉": 16, "戌": 18, "亥": 20, "子": 22,
    ]

    /// "14:30" → 870; "now" / anything else → nil.
    public static func minutes(_ hhmm: String) -> Int? {
        let p = hhmm.split(separator: ":")
        guard p.count == 2, let h = Int(p[0]), let m = Int(p[1]), h < 24, m < 60 else { return nil }
        return h * 60 + m
    }
    static func hhmm(_ m: Int) -> String { String(format: "%02d:%02d", m / 60, m % 60) }

    /// Where a row sits on the day's clock, in minutes: a divider at its
    /// block's hour (label "申:00" or the older "申 14:00"), everything else
    /// at its start. nil for a row with no parsable time (sorts in place).
    static func clockMinutes(_ r: TimelineRow) -> Int? {
        if r.isDivider {
            if let h = r.label.first.flatMap({ blockHours[String($0)] }) { return h * 60 }
            return r.label.split(separator: " ").last.flatMap { minutes(String($0)) }
        }
        return minutes(r.start)
    }

    /// Carve each event's [start, end) out of every gap it overlaps (dropping
    /// pieces under `minGapMin`), then slot the events in by start time: an
    /// event goes before the first row that starts later than it, so a
    /// divider or entry at the same minute stays ahead of it, as the server's
    /// stable sort over gaps → entries → events does.
    public static func merging(events: [TimelineRow], into rows: [TimelineRow]) -> [TimelineRow] {
        let windows = events.compactMap { e -> (Int, Int)? in
            guard let s = minutes(e.start), let n = minutes(e.end), n > s else { return nil }
            return (s, n)
        }
        var out: [TimelineRow] = []
        for r in rows {
            guard r.isGap, let gs = minutes(r.start), let ge = minutes(r.end), ge > gs else { out.append(r); continue }
            var segments = [(gs, ge)]
            for (es, ee) in windows {
                var next: [(Int, Int)] = []
                for (s, e) in segments {
                    let cs = max(es, s), ce = min(ee, e)
                    if cs >= ce { next.append((s, e)); continue }
                    if cs > s { next.append((s, cs)) }
                    if ce < e { next.append((ce, e)) }
                }
                segments = next
            }
            for (s, e) in segments where e - s >= minGapMin {
                var g = r; g.start = hhmm(s); g.end = hhmm(e); g.minutes = e - s
                out.append(g)
            }
        }
        for ev in events.sorted(by: { (minutes($0.start) ?? 0) < (minutes($1.start) ?? 0) }) {
            let at = minutes(ev.start) ?? 0
            let i = out.firstIndex { r in (clockMinutes(r) ?? Int.min) > at } ?? out.count
            out.insert(ev, at: i)
        }
        return out
    }
}

extension TimelineRow {
    /// Stable List identity (2026-11-12): with a 60 s background refresh
    /// replacing the rows, positional ids (`\.offset`) would let an inserted
    /// row (a block boundary crossed, a timer stopped on the desktop) shift
    /// every row below it under an open swipe. Entries by Toggl id, gaps by
    /// start, dividers by label, events by Google id (else start + title).
    public var listKey: String {
        if isDivider { return "d:" + label }
        if isEntry { return "e:" + id }
        if isGap { return "g:" + start }
        return "v:" + (eventId.isEmpty ? startIso + "|" + title : eventId)
    }
    /// `listKey` per row, made unique in order (a repeat gets "#2", "#3", …)
    /// so ForEach never sees two rows with one id.
    public static func listKeys(_ rows: [TimelineRow]) -> [String] {
        var seen: [String: Int] = [:]
        return rows.map { r in
            let k = r.listKey
            let n = (seen[k] ?? 0) + 1
            seen[k] = n
            return n == 1 ? k : k + "#\(n)"
        }
    }
}

/// What a janus write will do to the visible rows, applied the moment the
/// gesture fires rather than after the POST and the reload (2026-12-15: JM
/// "responsiveness of janus ios too low"; /api/log takes 3.5 s at the median
/// and the screen used to sit still for all of it). The store keeps the edit
/// while the write is unsettled and re-applies it over every payload that
/// arrives in the meantime, so `apply` must be a no-op on rows that already
/// show the change: a poll landing mid-write can't duplicate or undo it.
/// Dropping the edit (the write failed) is the rollback.
public enum OptimisticEdit: Equatable {
    /// /api/log: the entry reads ✓.
    case logged(id: String)
    /// A timer started (typed command, start-now, resume): whatever was
    /// running stops at `at` ("HH:MM") and an inert "pending-…" row runs.
    /// `replacing` is the id of the entry that was running when the command
    /// was sent ("" = none): any other running Toggl entry in a later
    /// payload is the real one, whatever the server named it.
    case started(pendingId: String, desc: String, project: String, at: String, replacing: String)
    /// /api/done-current: the running entry stops at `at`, logged.
    case stopped(id: String, at: String)
    /// Delete / hide: the row with this `listKey` leaves.
    case removed(key: String)
    /// /api/edit with a new tag set: the entry's chips change at once.
    case retagged(id: String, tags: [String], chips: [TagChip])
    /// /api/edit: the entry shows what the sheet saved (2026-12-29, airplane
    /// mode: an edit queued offline has to be on screen, and a stop queued
    /// after it has to carry it). "" = that field was left alone; an `end`
    /// on the running entry stops it there. `tags` nil = untouched.
    case edited(id: String, desc: String, start: String, end: String, project: String,
                tags: [String]?, chips: [TagChip])

    /// A lite payload can prove an edit to a Toggl entry, never one to a
    /// calendar event (the lite pass has no events; the client carries the
    /// prior payload's): that one waits for the full pass.
    public var settlesOnLite: Bool {
        if case .removed(let key) = self { return !key.hasPrefix("v:") }
        return true
    }

    /// False for a typed command that tools/janus/mobile.py run_command
    /// routes away from "start a timer named this": a batch (, ; ， ；), a
    /// slash command, a points grant ("+15 @i9", "-10 0g", "read deck +10"),
    /// a Neon hand edit ("set 0n!X 5"), "stop", or anything carrying a 3-4
    /// digit run (a time or a range, which tg-fast reads its own way). Such
    /// a command gets no placeholder timer; the reload shows what it did.
    public static func isPlainStart(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespaces)
        if t.isEmpty || t.hasPrefix("/") || t.hasSuffix(" /d") || t.lowercased() == "stop" { return false }
        if t.contains(where: { ",;，；".contains($0) }) { return false }
        if t.range(of: #"\d{3,4}"#, options: .regularExpression) != nil { return false }
        if t.range(of: #"^[+-]\d+(\s|$)"#, options: .regularExpression) != nil { return false }
        if t.range(of: #"(^|\s)\+\d+\b"#, options: .regularExpression) != nil { return false }
        if t.range(of: #"^set\s+\S+!\S+\s"#, options: [.regularExpression, .caseInsensitive]) != nil { return false }
        return true
    }

    /// "1512" / "15:12" → "15:12"; nil for blank, "now" or anything else.
    static func clock(_ t: String) -> String? {
        let d = t.replacingOccurrences(of: ":", with: "")
        guard d.count == 4, let n = Int(d), n / 100 < 24, n % 100 < 60 else { return nil }
        return String(format: "%02d:%02d", n / 100, n % 100)
    }

    public func apply(_ rows: [TimelineRow]) -> [TimelineRow] {
        switch self {
        case .logged(let id):
            return rows.map { r in
                guard r.isEntry, r.id == id, !r.logged else { return r }
                var y = r; y.logged = true; return y
            }
        case .stopped(let id, let at):
            return rows.map { r in
                guard r.isEntry, r.id == id, r.running else { return r }
                var y = r; y.running = false; y.end = at; y.logged = true; return y
            }
        case .removed(let key):
            return rows.filter { $0.listKey != key }
        case .retagged(let id, let tags, let chips):
            // A row already carrying this set keeps the server's own chips.
            return rows.map { r in
                guard r.isEntry, r.id == id, r.tags != tags else { return r }
                var y = r; y.tags = tags; y.tagChips = chips; return y
            }
        case .edited(let id, let desc, let start, let end, let project, let tags, let chips):
            return rows.map { r in
                guard r.isEntry, r.id == id else { return r }
                var y = r
                if !desc.isEmpty { y.desc = desc }
                if let s = OptimisticEdit.clock(start) { y.start = s }
                if let e = OptimisticEdit.clock(end) { y.end = e; y.running = false }
                if !project.isEmpty, project != r.project { y.project = project; y.color = ProjectColors.hex(for: project) }
                if let tags, r.tags != tags { y.tags = tags; y.tagChips = chips }
                return y
            }
        case .started(let pendingId, let desc, let project, let at, let replacing):
            // Already there: the placeholder itself, or the real Toggl entry
            // (a running entry that is not the one this start replaced; no
            // guessing by name or minute, the server may rename).
            let present = rows.contains { r in
                guard r.isEntry, r.running else { return false }
                if r.isPending { return r.id == pendingId }
                if r.isLocal { return false }
                return r.id != replacing
            }
            if present { return rows }
            var out = rows.filter { !$0.isPending }.map { r -> TimelineRow in
                guard r.isEntry, r.running else { return r }
                var y = r; y.running = false; y.end = at; return y
            }
            var p = TimelineRow(type: "entry")
            p.id = pendingId; p.desc = desc; p.project = project
            p.color = ProjectColors.hex(for: project)
            p.start = at; p.end = "now"; p.running = true
            out.append(p)
            return out
        }
    }
}

/// A survey card's form (round 3 #1, 2026-10-22: "survey tasks doable in dtd
/// ios like they are in cli"), as served by dtd's GET /api/form. Rendered
/// generically on the phone; submitted as {key: string} to POST /api/form.
public struct DtdForm: Identifiable, Equatable {
    public struct Field: Equatable, Identifiable {
        public var id: String { key }
        public let key: String
        public let label: String
        public let type: String        // text | multiline | int | choice | scale
        public let options: [String]
        public let min: Int?
        public let max: Int?
        public let value: String
        public let help: String
        public init(key: String, label: String, type: String, options: [String] = [], min: Int? = nil,
                    max: Int? = nil, value: String = "", help: String = "") {
            self.key = key; self.label = label; self.type = type; self.options = options
            self.min = min; self.max = max; self.value = value; self.help = help
        }
    }
    public var id: String { name }
    public let name: String
    public let title: String
    public let fields: [Field]
    /// Server's close rule (2026-10-25): 1s / moralaudit keep their card;
    /// 0s closes 0l only when closesIf (points_checked = 1) holds.
    public let keepsCard: Bool
    public let closesIf: [String: String]
    public init(name: String, title: String, fields: [Field], keepsCard: Bool = false,
                closesIf: [String: String] = [:]) {
        self.name = name; self.title = title; self.fields = fields
        self.keepsCard = keepsCard; self.closesIf = closesIf
    }

    /// Saving with these answers closes the card → the row may leave at once.
    public func closesCard(_ values: [String: String]) -> Bool {
        !keepsCard && closesIf.allSatisfy { k, want in
            (values[k] ?? "").trimmingCharacters(in: .whitespaces) == want }
    }
}
