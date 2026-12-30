import Foundation
import InkwellCore

/// janus: today's timeline (Toggl entries, gaps, calendar events, 地支
/// dividers). Leading swipe: entry → log 分, running → stop+log, event →
/// convert to a Toggl entry, gap → fill dialog. Trailing swipe on an entry →
/// edit/split · delete. Every action reloads the whole timeline, lite pass
/// first. No optimism on 分 (the server owns the ledger), but the row itself
/// changes the moment the gesture fires (OptimisticEdit, 2026-12-15) and is
/// put back if the write fails.
@MainActor
final class JanusStore: ObservableObject {
    @Published private(set) var rows: [TimelineRow] = []
    @Published private(set) var timeline: Timeline? = nil
    @Published private(set) var lastError: String? = nil
    @Published private(set) var loadedOnce = false
    @Published private(set) var loading = false
    @Published private(set) var busy = false   // a write is on the wire; others wait in `waiting`
    /// 0 = today, -1 = yesterday, … (≤0). The back/forward day view (the CLI's
    /// ctrl+/ / ctrl+=). Rows on a past day swipe too (2026-10-26): each write
    /// carries the viewed date (see `dated`); the bottom bar (timer + command
    /// bar) still hides there, since both act on today.
    @Published private(set) var dayOffset = 0
    /// Bumped whenever the list should snap back to its default position, the
    /// last completed entry (2026-10-26: on open / day switch / refresh, and
    /// after a time is set). The view scrolls on change; the passive poll
    /// never bumps it, so it can't yank the list out from under a scroll.
    @Published private(set) var scrollTick = 0
    private var wantsDefaultScroll = true

    private let api = Api()
    /// Idempotent: every queued write carries its UUID as client_id and the
    /// server does it once (2026-12-29), so a replay after a lost answer
    /// cannot double an entry and a transport error never drops one.
    private let outbox = Outbox("janus", idempotent: true)
    /// Writes queued while offline (⇡N in the header), replayed on reconnect.
    @Published private(set) var pending = 0
    /// Airplane mode (App/Airplane.swift): no usable internet, so time
    /// tracking runs from the phone's copy and syncs later. Mirrors
    /// Airplane.shared.offline so the header redraws.
    @Published private(set) var airplane = false
    private var flushTask: Task<Void, Never>? = nil
    /// Every network decision in this store asks this, not NetWatch: a path
    /// iOS calls satisfied may still lead nowhere.
    private var online: Bool { !Airplane.shared.offline }
    /// The server's needs_points answer (lib/janus_done.py, same rule as the
    /// CLI): neither a task with [N] nor a time-based habit/category, so the
    /// view asks for a total ("40") or a rate (".5/m") and re-sends.
    /// While it is up, waiting writes hold: a second ask would replace this
    /// one. Answering or cancelling (nil) lets them go.
    @Published var pointsAsk: PointsAsk? = nil { didSet { if pointsAsk == nil { drain() } } }
    /// The server's kid_warn (lib/janus_done.py, JM 2026-12-29): a 中文 was
    /// just logged with no kid tag. It exists either way; the view asks
    /// Theo / Ren / not now and the answer goes to /api/kid-tag.
    @Published var kidAsk: KidAsk? = nil
    /// A sheet / confirm / alert is up (the view sets it): the background
    /// poll waits, so rows don't shift under a half-finished edit or fill.
    @Published var interacting = false
    /// Scene is foreground-active (the view mirrors scenePhase into it).
    var sceneActive = true
    private var pollTask: Task<Void, Never>? = nil
    private var loadedAt: Date? = nil
    private var cachedAt: Date? = nil
    private var loadSeq = 0
    /// Edits shown ahead of the server (2026-12-15), oldest first. Applied
    /// over every payload until settled: `inFlight` while the POST is out
    /// (failure removes it = rollback), `queued` while the write sits in the
    /// offline outbox, `confirmed` once the server has it. A confirmed edit
    /// is retired by the first payload *requested after* confirmation, which
    /// must already contain the change.
    private struct PendingEdit {
        enum State { case inFlight, queued, confirmed }
        let token: Int
        let edit: OptimisticEdit
        var state: State
    }
    private var edits: [PendingEdit] = []
    private var editSeq = 0
    /// Writes asked for while another is in flight (one at a time: did-fast
    /// is not idempotent), sent in order. They used to be dropped by
    /// `guard !busy`, after the command bar had already cleared the typed
    /// text, and the rows were disabled for the whole POST.
    private var waiting: [() -> Void] = []
    private var reloadOwed = false
    /// Last full payload per ISO date, this launch only: stepping back to a
    /// day already seen paints at once, then refreshes. Server data only,
    /// never an optimistic row; a write forgets its day.
    private var dayCache: [String: Timeline] = [:]
    private var base: String { InkwellConfig.janusBase }
    private let toast = Toaster.shared

    /// How long a good load stays "fresh" before a foreground-return or the
    /// on-screen poll will refetch. Deliberately short (2026-10-22: a coarse
    /// gate let the timeline sit visibly stale — entries logged on desktop or
    /// another device didn't appear for ages). Writes still invalidate at once
    /// via `act` → `load`; this only bounds *passive* staleness.
    static let cacheTTL: TimeInterval = 60
    /// Period of the lite background poll while the app is up (2026-11-12).
    static let pollInterval: TimeInterval = 60

    init() {
        // Only today's cached timeline is worth painting (2026-10-20 "should be
        // today": yesterday's rows showed until the fetch landed).
        if let (j, at) = PayloadCache.load("janus") {
            let t = Parsers.timeline(j)
            if t.date == PayloadCache.todayISO() { show(t); cachedAt = at }
        }
        pending = outbox.count
        airplane = Airplane.shared.offline
        Airplane.shared.onChange = { [weak self] off in self?.airplaneChanged(off) }
        Airplane.shared.onOnlineTick = { [weak self] in self?.retryQueued() }
    }

    /// Online with writes still queued (a replay that got no answer): send
    /// them again. Safe to repeat, the server does each client_id once.
    private func retryQueued() {
        guard sceneActive, !busy, !loading, flushTask == nil,
              outbox.count > 0 || localTimers.contains(where: { $0.end == nil && !$0.queued }) else { return }
        Task { await load() }
    }

    /// Into airplane mode: nothing to fetch, keep what is on screen. Out of
    /// it: replay the queue, then reload (load does both, in that order).
    private func airplaneChanged(_ off: Bool) {
        airplane = off
        if off { lastError = nil; rows = visible(timeline?.rows ?? []) }
        else { Task { await load() } }
    }

    /// Put a parsed payload on screen, and remember its project → colour
    /// pairs so a row the client invents next (pending timer, offline timer)
    /// is coloured at once from the server's current palette (2026-11-12).
    private func show(_ t: Timeline) {
        timeline = t
        rows = visible(t.rows)
        ProjectColors.learn(from: t.rows)
        if let id = openAfterLoad, let r = rows.first(where: { $0.id == id && !$0.isEvent }) {
            openAfterLoad = nil
            openRow = r
        }
    }

    /// Server rows as drawn: offline overlay, then every unsettled edit.
    private func visible(_ server: [TimelineRow]) -> [TimelineRow] {
        edits.reduce(overlay(server)) { $1.edit.apply($0) }
    }

    // ── optimistic edits ─────────────────────────────────────────────────
    private func begin(_ edit: OptimisticEdit?) -> Int? {
        guard let edit else { return nil }
        editSeq += 1
        edits.append(PendingEdit(token: editSeq, edit: edit, state: .inFlight))
        rows = edit.apply(rows)
        return editSeq
    }
    private func mark(_ token: Int?, _ state: PendingEdit.State) {
        guard let token, let i = edits.firstIndex(where: { $0.token == token }) else { return }
        edits[i].state = state
    }
    /// The write failed: take the edit back off the screen.
    private func rollBack(_ token: Int?) {
        guard let token, edits.contains(where: { $0.token == token }) else { return }
        edits.removeAll { $0.token == token }
        rows = visible(timeline?.rows ?? [])
    }
    /// Tokens a fetch that starts now may retire when its payload lands.
    private var settleable: Set<Int> { Set(edits.filter { $0.state == .confirmed }.map(\.token)) }
    private func settle(_ tokens: Set<Int>, lite: Bool) {
        guard !tokens.isEmpty else { return }
        edits.removeAll { tokens.contains($0.token) && (!lite || $0.edit.settlesOnLite) }
    }
    private func startedEdit(desc: String, project: String, at: Date) -> OptimisticEdit {
        .started(pendingId: "pending-" + UUID().uuidString, desc: desc, project: project, at: Self.hhmm(at),
                 replacing: rows.first { $0.running }?.id ?? "")
    }

    /// Stable ForEach ids for `rows` (TimelineRow.listKeys): a 60 s refresh
    /// that inserts a row must not shift the rows below it under an open swipe.
    var rowKeys: [String] { TimelineRow.listKeys(rows) }

    /// The live Toggl entry, if any (the top card + what the command bar acts on).
    var running: TimelineRow? { rows.first { $0.running } }

    /// Today vs a past day (no bottom bar there). Keyed off dayOffset (authoritative on the
    /// client) so the view gates immediately on a tap, before the fetch lands.
    var viewingToday: Bool { dayOffset == 0 }

    /// "◀ Wed 10/21" while viewing a past day; "" on today.
    var dayLabel: String {
        guard dayOffset != 0, let d = timeline?.date else { return "" }
        let inF = DateFormatter(); inF.dateFormat = "yyyy-MM-dd"; inF.locale = Locale(identifier: "en_US_POSIX")
        guard let date = inF.date(from: d) else { return d }
        let outF = DateFormatter(); outF.dateFormat = "EEE M/d"
        return "◀ " + outF.string(from: date)
    }

    func prevDay() { switchDay(to: dayOffset - 1) }
    func nextDay() { guard dayOffset < 0 else { return }; switchDay(to: dayOffset + 1) }
    func goToday() { guard dayOffset != 0 else { return }; switchDay(to: 0) }

    /// A day already seen this launch paints from memory at once; the load
    /// then refreshes it. Bumping loadSeq here (not only inside load) makes
    /// the previous day's fetch stale the instant the tap lands, so a string
    /// of ‹ taps can't have an older day's payload paint over a newer one.
    /// Nothing is cancelled: a cancelled POST inside the outbox flush would
    /// read as a rejection and drop the queued write.
    private func switchDay(to offset: Int) {
        dayOffset = offset
        wantsDefaultScroll = true
        loadSeq += 1
        edits.removeAll()   // they describe the day being left
        if let c = dayCache[expectedDate(offset)] {
            show(c)
            publishScrollIfWanted(); wantsDefaultScroll = false
        }
        Task { await load() }
    }

    /// The default list position: the most recent completed entry (not the
    /// running timer, not a gap); else the last row. Index into `rows`.
    var defaultScrollIndex: Int? {
        rows.lastIndex { $0.isEntry && !$0.running && !$0.isPending } ?? (rows.isEmpty ? nil : rows.count - 1)
    }
    /// Snap to the default position on the next published rows.
    func requestDefaultScroll() { wantsDefaultScroll = true }
    private func publishScrollIfWanted() { if wantsDefaultScroll { scrollTick += 1 } }

    /// A write against a past-day row names that day (2026-10-26: "should be
    /// able to swipe on previous days tasks"); the server logs it with the
    /// day's M/D + --past-ok and looks the Toggl entry up around that date.
    /// Today's writes stay date-less (server default = today).
    func dated(_ b: [String: Any]) -> [String: Any] {
        guard let t = timeline, !t.isToday, !t.date.isEmpty else { return b }
        var out = b; out["date"] = t.date; return out
    }

    /// The ISO date a given offset should resolve to, computed client-side so
    /// load() can tell a cold/day-switched view (wants the fast lite paint)
    /// from a warm reload after an action (full fetch only, no flicker).
    private func expectedDate(_ offset: Int) -> String {
        let d = Calendar.current.date(byAdding: .day, value: offset, to: Date()) ?? Date()
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd"; f.locale = Locale(identifier: "en_US_POSIX")
        return f.string(from: d)
    }

    var title: String {
        let pts = timeline?.points.map { "\($0)分" } ?? "–分"
        let tracked = timeline.map { String(format: "%d:%02d", $0.trackedMin / 60, $0.trackedMin % 60) } ?? "0:00"
        return "\(pts) · janus · \(tracked) tracked" + (airplane ? " · " + Airplane.shared.badge : "")
            + (pending > 0 ? " · ⇡\(pending)" : "")
    }
    /// Second header line: the last error (tap retries) > "cached … refreshing"
    /// before the first good load > today's neon habit status (2026-11-12: JM
    /// "the second line of janus should show the status of neon habits"; the
    /// server's one-liner, carried across lite reloads) > nothing.
    var status: String {
        if airplane { return "offline · time tracking is kept here, syncs when back online" }
        if let e = lastError { return "⚠ " + e }
        if !loadedOnce, let at = cachedAt { return "cached \(PayloadCache.clock(at)) · refreshing…" }
        if viewingToday, let s = timeline?.habitSummary, !s.isEmpty { return s }
        return ""
    }

    func reload() { wantsDefaultScroll = true; Task { await load() } }
    /// On every foreground (2026-11-12: JM "any way to keep janus more up to
    /// date in the background?"): a failed or never-done load retries in full
    /// at once; otherwise a lite reload (Toggl only, ~0.3 s) always fires, and
    /// the full pass (calendar subprocesses + ~15 Excel reads server-side)
    /// follows only when the last full load is older than cacheTTL. Neither
    /// moves the list (no requestDefaultScroll).
    func refreshIfStale() {
        // A load already out (launch fires this beside the view's own first
        // load) covers it; a second full pass only slows both (two concurrent
        // full builds measured 3.9 s each against 1.9 s for one, 2026-12-15).
        guard !loading else { return }
        if lastError != nil || !loadedOnce { Task { await load() }; return }
        let stale = loadedAt.map { Date().timeIntervalSince($0) > Self.cacheTTL } ?? true
        // load() runs the lite pass itself, beside the full one.
        Task { if stale { await load() } else { await refreshLite() } }
    }

    /// Lite-only refresh: the Toggl rows, with everything the lite payload
    /// lacks (events, Σ分, divider 分, habit strip + summary) carried from the
    /// payload on screen. Never bumps scrollTick, loadedAt, loadedOnce or
    /// lastError — it is a passive repaint, not a load. A load() that starts
    /// meanwhile bumps loadSeq and this result is dropped.
    func refreshLite() async {
        guard !loading, online else { return }
        loadSeq += 1
        let seq = loadSeq
        let settling = settleable
        let q = ["lite=1", dayOffset != 0 ? "offset=\(dayOffset)" : ""].filter { !$0.isEmpty }.joined(separator: "&")
        if case .ok(let j) = await api.get(base + "/api/timeline?" + q), seq == loadSeq, !loading {
            settle(settling, lite: true)
            show(Parsers.timeline(j).carrying(from: timeline))
        }
    }

    /// Periodic lite poll while the app is active (2026-11-12). Skips a tick
    /// when viewing a past day, before the first load, while an action or
    /// load is in flight, while a sheet / alert is up, or offline. Lite only:
    /// the full pass is too costly server-side to run every minute.
    func startPolling() {
        Airplane.shared.start()
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(Self.pollInterval))
                guard !Task.isCancelled, let self else { return }
                await self.pollTick()
            }
        }
    }
    func stopPolling() { pollTask?.cancel(); pollTask = nil; Airplane.shared.stop() }
    private func pollTick() async {
        guard sceneActive, viewingToday, loadedOnce, !busy, !loading, !interacting, pointsAsk == nil, kidAsk == nil,
              online else { return }
        await refreshLite()
    }

    /// Replay offline writes, then reload if any landed. Called on foreground,
    /// on network return (RootView's path monitor) and before every load.
    func flushOutbox() async {
        // One replay at a time, and a caller that arrives meanwhile waits for
        // it: load() must not fetch the timeline while writes are still going
        // out (it would paint the day without them).
        if let t = flushTask { await t.value; return }
        let t = Task { await self.flushOnce() }
        flushTask = t
        await t.value
        flushTask = nil
    }

    private func flushOnce() async {
        guard outbox.count > 0 || localTimers.contains(where: { $0.end == nil && !$0.queued }) else { return }
        // Ask before sending: a replay into a dead link costs a 45 s timeout
        // per try, and in airplane mode there is nothing to send to.
        if await Airplane.shared.check() { return }
        // The timer still running from offline goes last: a live Toggl timer
        // started at its real (offline) start time. Its ref is the local
        // timer's id, so a stop that comes before it lands can rewrite it
        // (closeRunning) instead of adding a second write.
        if let i = localTimers.firstIndex(where: { $0.end == nil && !$0.queued }) {
            let lt = localTimers[i]
            outbox.enqueue(url: base + "/api/fill", body: Bodies.fill(desc: lt.desc, start: Self.hhmm(lt.start), end: "",
                                                                     project: lt.project), label: "start \(lt.desc)", ref: lt.id)
            localTimers[i].queued = true
        }
        guard outbox.count > 0 else { return }
        let r = await outbox.flush(api)
        pending = outbox.count
        // Something is still queued: the link dropped mid-replay. Look again
        // now rather than at the next tick.
        if pending > 0 { Task { await Airplane.shared.check() } }
        if pending == 0 {
            localTimers = []; stoppedServer = [:]
            // The queued writes have landed (or been refused): their edits
            // now wait for the next payload like any confirmed one. Not
            // before, or a payload fetched while the write is still queued
            // would wipe the ✓.
            for i in edits.indices where edits[i].state == .queued { edits[i].state = .confirmed }
        }
        if !r.rejected.isEmpty { toast.show("sync refused: " + r.rejected.joined(separator: "; ")) }
        else if r.sent > 0 { toast.show("synced \(r.sent) offline change\(r.sent == 1 ? "" : "s") ✓") }
    }

    func load() async {
        loading = true
        loadSeq += 1
        let seq = loadSeq
        await flushOutbox()
        // Superseded during the flush (a day tap, a newer reload): that one
        // owns the screen and the `loading` flag.
        guard seq == loadSeq else { return }
        // First load of this launch: find out whether the server is there
        // before two GETs wait 45 s on a dead link.
        if !loadedOnce { await Airplane.shared.check() }
        guard seq == loadSeq else { return }
        guard online else { loading = false; rows = visible(timeline?.rows ?? []); return }
        let settling = settleable
        let offsetQ = dayOffset != 0 ? "offset=\(dayOffset)" : ""
        let liteURL = base + "/api/timeline?" + ["lite=1", offsetQ].filter { !$0.isEmpty }.joined(separator: "&")
        let fullURL = base + "/api/timeline" + (offsetQ.isEmpty ? "" : "?" + offsetQ)
        // Two passes on every load (2026-12-15; before, only on a cold load
        // or a day switch): lite (Toggl entries + gaps, ~0.25 s) and full
        // (calendar + Neon, 1.3-2.2 s today, ~6.5 s for a past day). The
        // reload after a write used to wait for the full pass alone, so a
        // new entry or a ✓ took POST + ~2 s to show. The lite payload keeps
        // the on-screen day's events, 分 and habit strip (Timeline.carrying),
        // so nothing flickers out and back. Today both go out together; a
        // past day waits for lite first, so a day that is tapped past never
        // costs the server a full build.
        let today = dayOffset == 0
        async let fullToday: ApiResult? = today ? api.get(fullURL) : nil
        if case .ok(let j) = await api.get(liteURL), seq == loadSeq {
            settle(settling, lite: true)
            show(Parsers.timeline(j).carrying(from: timeline))
            // Once per request: the full pass must not yank a list the user
            // has moved since the lite paint.
            publishScrollIfWanted(); wantsDefaultScroll = false
        }
        var full = await fullToday
        guard seq == loadSeq else { return }
        if full == nil { full = await api.get(fullURL) }
        guard seq == loadSeq, let full else { return }
        switch full {
        case .ok(let j):
            loadedOnce = true; lastError = nil; loadedAt = Date()
            var t = Parsers.timeline(j)
            // Σ分 null = the server's Excel reads failed (every divider's pts
            // and the habit strip go with it): keep the last good values
            // rather than blank the day (2026-11-12). A full pass that did
            // read Excel is taken as is — a nil there is a real 0-分 block.
            if t.points == nil { t = t.carrying(from: timeline) }
            settle(settling, lite: false)
            show(t)
            publishScrollIfWanted(); wantsDefaultScroll = false
            if !t.date.isEmpty { dayCache[t.date] = t }
            // Only today's payload is restored on next launch (see init); never
            // cache a past-day view under the "janus" key.
            if t.isToday { PayloadCache.save("janus", j) }
        case .error(let m):
            // A failed fetch may be the link, not the server: probe, and in
            // airplane mode show the kept copy instead of an error.
            lastError = await Airplane.shared.check() ? nil : m
        }
        loading = false
    }

    // ── leading-swipe commits ────────────────────────────────────────────
    func onRight(_ r: TimelineRow) {
        if r.isPending { toast.show("starting… one sec"); return }
        if r.isEvent {
            act("/api/convert-event", dated(Bodies.convertEvent(r))) { d in
                d.string("mode") == "logged"
                    ? Self.loggedToast(d, fallback: "+\(r.minutes)m → \(d.string("step", "neon"))")
                    : "tracking started ✓" }
        } else if r.running && (r.isLocal || !online) {
            stopOffline(r)
        } else if r.running {
            act("/api/done-current", Bodies.doneCurrent(r),
                edit: .stopped(id: r.id, at: Self.hhmm(Date()))) { d in
                d.bool("credited") ? "stopped · already crossed off ✓"
                    : "stopped + " + Self.loggedToast(d, fallback: "logged → \(d.string("step", "neon"))") }
        } else if r.isLocal {
            // Its Toggl entry doesn't exist yet; logging now and again after
            // sync would credit twice.
            toast.show("offline entry · log it once it syncs")
        } else if r.logged {
            // Swipe a logged row again = "these points were wrong" (desktop
            // janus ^G, JM 2026-10-28): ask for the right total, the server
            // appends the difference in the entry's own block.
            pointsAsk = PointsAsk(path: "/api/adjust-points",
                                  body: dated(["id": r.id, "desc": r.desc, "project": r.project]),
                                  desc: r.desc, minutes: r.minutes,
                                  current: r.loggedPoints ?? r.points) { d in
                d.bool("unchanged") ? "points unchanged"
                    : "points → \(d.int("points")) (\(d.int("delta") >= 0 ? "+" : "")\(d.int("delta"))) ✓" }
        } else {
            act("/api/log", dated(Bodies.log(r)), offline: "log \(r.desc)", edit: .logged(id: r.id)) { d in
                if d.bool("credited") { return "already crossed off — no extra 分" }
                if d.bool("already") { return "already logged" }
                let extra = d.strings("tag_steps").joined(separator: ", ")
                return Self.loggedToast(d, fallback: "+\(r.minutes)m → \(d.string("step", "neon"))"
                                        + (extra.isEmpty ? "" : " + \(extra)"))
            }
        }
    }

    /// Re-send the asked-for write with the typed answer ("40" or ".5/m").
    /// `kid` nil = "not now": the entry stays untagged and the server writes
    /// the warning to new-notes.
    func answerKid(_ a: KidAsk, _ kid: String?) {
        act("/api/kid-tag", Bodies.kidTag(id: a.id, kid: kid)) { d in d.string("msg", "ok ✓") }
    }

    func answerPoints(_ a: PointsAsk, _ text: String) {
        var body = a.body
        body["points"] = text.trimmingCharacters(in: .whitespaces)
        act(a.path, body, toastText: a.toastText)
    }

    /// "logged: +12 hcb · +5 0g ✓" from the server's per-column credits
    /// (2026-10-26: "a toast saying what points went where"); an older
    /// server without `credits` gets the step-based fallback.
    static func loggedToast(_ d: JSON, fallback: String) -> String {
        (Parsers.creditsSummary(d).map { "logged: " + $0 } ?? fallback) + " ✓"
    }

    /// One POST, then a reload (lite pass first). `needs_agent` is the server
    /// saying it has no route for this description — the web sends you to
    /// desktop /did. `offline`: a label → this write may be queued when the
    /// phone has no route to Ix (only replay-safe writes pass one).
    /// `edit`: what the write will do to the rows, drawn now, before the POST
    /// (2026-12-15: /api/log runs 3.5 s at the median, done-current 4.5 s,
    /// and the screen sat still for all of it); it is taken back if the
    /// server refuses or asks for points, kept if the write is queued.
    /// Haptics: a light tick when the swipe fires, a success buzz once the
    /// server has registered it (round 3 #2: "give haptic feedback when
    /// registered"). `onOk` runs on success before the reload.
    /// One write on the wire at a time (did-fast is not idempotent); one
    /// asked for meanwhile has its edit drawn at once and its POST sent when
    /// the line is free, so three rows can be swiped in a row without
    /// waiting ~4 s on each.
    func act(_ path: String, _ body: [String: Any], offline: String? = nil, queuedBody: [String: Any]? = nil,
             edit: OptimisticEdit? = nil, onOk: ((JSON) -> Void)? = nil,
             toastText: @escaping (JSON) -> String) {
        Platform.haptic(.commit)
        let token = begin(edit)
        if let d = timeline?.date { dayCache[d] = nil }
        let go = { [weak self] in
            guard let self else { return }
            self.send(path, body, offline: offline, queuedBody: queuedBody, token: token, onOk: onOk,
                      toastText: toastText)
        }
        if busy {
            waiting.append(go)
            // With an edit the row has already answered; without one, say so.
            if edit == nil { toast.show("queued · sends after the current write") }
        } else { go() }
    }

    private func drain() {
        guard !busy, pointsAsk == nil, !waiting.isEmpty else { return }
        waiting.removeFirst()()
    }

    private func send(_ path: String, _ body: [String: Any], offline: String?, queuedBody: [String: Any]?,
                      token: Int?, onOk: ((JSON) -> Void)?, toastText: @escaping (JSON) -> String) {
        busy = true
        Task {
            // One id for this write, on the direct attempt and on any queued
            // retry of it, so the server does it once whichever arrives.
            let cid = UUID()
            var wire = body; wire["client_id"] = cid.uuidString
            let r: Verdict = online
                ? await Platform.keepAlive { await api.postVerdict(base + path, wire) }
                : .unknown("offline", status: 0)   // known offline: queue now, don't wait on a timeout
            busy = false
            switch r {
            case .ok(let j) where j.bool("needs_points"):
                Platform.haptic(.commit)
                rollBack(token)
                pointsAsk = PointsAsk(path: path, body: body, desc: j.string("desc"),
                                      minutes: j.int("minutes"), current: nil, toastText: toastText)
            case .ok(let j):
                Platform.haptic(.success); toast.show(toastText(j))
                mark(token, .confirmed); onOk?(j); reloadOwed = true
                let kidId = j["kid_warn"].string("id")
                if !kidId.isEmpty { kidAsk = KidAsk(id: kidId) }
            // No verdict (no connection, timeout, connection lost, a gateway
            // page): the write may or may not have landed. Queue it under the
            // same id and let the replay settle it. A crash page (500) is
            // shown instead: the server was there and choked on it.
            case .unknown(let m, let status) where offline != nil && (status == 0 || (502...504).contains(status)):
                outbox.enqueue(url: base + path, body: queuedBody ?? body, label: offline!, id: cid)
                pending = outbox.count
                mark(token, .queued)
                Platform.haptic(.success)
                toast.show((m == "offline" ? "offline" : "no answer") + " · queued ⇡\(pending), syncs when back online")
                if online { await Airplane.shared.check() }
            case .refused(let m), .unknown(let m, _):
                Platform.haptic(.failure)
                rollBack(token)
                toast.show(m.contains("needs_agent") ? "no route — use /did on desktop" : m)
                if case .unknown = r, online { await Airplane.shared.check() }
            }
            // The next waiting write goes out now; the reload follows the
            // last of them (each one in between would only be superseded).
            drain()
            if !busy && reloadOwed { reloadOwed = false; await load() }
        }
    }

    /// The CLI's typed-command path (web command bar): "coffee @epcn",
    /// "1400 coffee", "0000-0550 睡觉", "+5", "/d <task>". Server routes each
    /// comma-separated part to tg-fast or did-fast.
    /// A typed command with no time of its own ("coffee @epcn") means "start
    /// now". Pin "now" into it ("1842 coffee @epcn", the CLI's own HHMM-start
    /// form) so a copy replayed from the offline queue later still starts at
    /// the moment it was typed. Ranges, HHMM starts, +N, /d and multi-part
    /// commands pass through untouched.
    static func pinStart(_ t: String, now: Date) -> String {
        let first = t.split(separator: " ").first.map(String.init) ?? ""
        if t.hasPrefix("/") || t.hasPrefix("+") || t.contains(",") || t.contains("，") { return t }
        if first.count == 4, Int(first) != nil { return t }
        if t.range(of: #"\b\d{4}-\d{4}\b"#, options: .regularExpression) != nil { return t }
        if trailingStart(t) != nil { return t }   // "desc 1626-" carries its own start
        let f = DateFormatter(); f.dateFormat = "HHmm"
        return f.string(from: now) + " " + t
    }

    func run(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty else { return }
        // Offline, a plain "start something" command becomes a local timer.
        if !online, let (desc, at) = Self.parseStart(t, now: Date()) {
            startOffline(desc: desc, project: "", at: at); return
        }
        // The timer card and its row switch as the command is sent, not when
        // tg-fast answers (2026-12-15); a refusal puts the old timer back.
        let started = Self.optimisticStart(t, now: Date()).map { startedEdit(desc: $0.0, project: $0.1, at: $0.2) }
        requestDefaultScroll()   // a new time resets the list (2026-10-26)
        // kid_ask: this build shows the 中文 "which kid?" alert. Not in the
        // queued copy: nobody is looking when the offline queue drains, so
        // the server notes an untagged 中文 itself.
        act("/api/run", ["text": t, "kid_ask": true], offline: t, queuedBody: ["text": Self.pinStart(t, now: Date())],
            edit: started) { d in d.string("msg", "ok ✓") }
    }

    func fill(desc: String, start: String, end: String, project: String = "") {
        if !online && end.isEmpty {
            startOffline(desc: desc, project: project, at: Self.todayAt(start) ?? Date()); return
        }
        // Both forms queue (2026-12-29): the start is fixed in the body and
        // the server does a client_id once, so a replay cannot start twice.
        requestDefaultScroll()
        // Start-now on today: the placeholder timer shows at once.
        let (bare, atCode) = Self.stripAt(desc)
        let started = end.isEmpty && viewingToday
            ? startedEdit(desc: bare, project: project.isEmpty ? atCode : project, at: Self.todayAt(start) ?? Date())
            : nil
        let body = dated(Bodies.fill(desc: desc, start: start, end: end, project: project))
        act("/api/fill", body.merging(["kid_ask": true]) { a, _ in a },
            offline: (end.isEmpty ? "start " : "fill ") + desc, queuedBody: body, edit: started) { d in
            d.bool("running") ? "▶ started" + (d.string("project").isEmpty ? "" : " → " + d.string("project")) + " ✓" : "saved ✓" }
    }
    /// `tags` nil = the sheet left them alone (the body carries no tags key
    /// and the server keeps them); a list is the full new set, drawn on the
    /// row at once (2026-12-29).
    func edit(_ r: TimelineRow, desc: String, start: String, end: String, project: String,
              tags: [String]? = nil) {
        if start != r.start || end != (r.running ? "" : r.end) { requestDefaultScroll() }
        let known = TagEdit.knownChips(rows)
        act("/api/edit", dated(Bodies.edit(id: r.id, desc: desc, start: start, end: end, project: project, tags: tags)),
            offline: "edit \(desc)",
            edit: .edited(id: r.id, desc: desc, start: start, end: end, project: project, tags: tags,
                          chips: (tags ?? []).map { TagEdit.chip($0, known: known) })) { _ in "edited ✓" }
    }
    /// Resume an entry (janus full left-swipe): start a fresh ongoing Toggl
    /// timer carrying the same description + project. There is no dedicated
    /// server route for resuming an *entry* — only calendar events resume via
    /// /api/convert-event — so this reuses /api/fill with a blank end, which
    /// is exactly what "start now" does and which the server returns as a
    /// running entry. Tags aren't carried (fill has no tags field), matching
    /// the existing fill / start-now behaviour.
    func resume(_ r: TimelineRow) {
        if !online { startOffline(desc: r.desc, project: r.project, at: Date()); return }
        let f = DateFormatter(); f.dateFormat = "HH:mm"
        let now = f.string(from: Date())
        requestDefaultScroll()
        // Resumed from a past day: the new timer runs today, so go there.
        act("/api/fill", Bodies.fill(desc: r.desc, start: now, end: "", project: r.project),
            offline: "start \(r.desc)",
            edit: viewingToday ? startedEdit(desc: r.desc, project: r.project, at: Date()) : nil,
            onOk: { [weak self] _ in
                guard let self, self.dayOffset != 0 else { return }
                self.dayOffset = 0
                if let c = self.dayCache[self.expectedDate(0)] { self.show(c) }
            }) { _ in
            "▶ resumed" + (r.project.isEmpty ? "" : " → " + r.project) + " ✓" }
    }
    /// The entry whose edit sheet the view should open next (it clears this).
    @Published var openRow: TimelineRow? = nil
    /// Set by a keep-top split: open this id's sheet once a payload has it.
    private var openAfterLoad: String? = nil
    /// Keep-top split (2026-12-25, JM "split keep top doesn't show me the new
    /// time entry details page"): the server answers with the later piece's
    /// id (new_id); its edit sheet opens once the reload brings the row in.
    func split(_ r: TimelineRow, mode: String) {
        requestDefaultScroll()
        act("/api/split", dated(Bodies.split(id: r.id, mode: mode)),
            onOk: { [weak self] d in
                let id = d.string("new_id")
                if mode == "top", !id.isEmpty { self?.openAfterLoad = id }
            }) { _ in mode == "top" ? "split ▲ ✓" : "split ▼ ✓" }
    }
    /// Delete a Toggl entry (2026-10-25, left-swipe 🗑 after a confirm). The
    /// server refuses running / already-logged / cross-midnight entries, as
    /// the terminal janus's ^X does for running ones. Online only: a queued
    /// delete replayed later could hit an entry edited in the meantime.
    func delete(_ r: TimelineRow) {
        if r.isEvent {
            // Calendar event (2026-10-25): Google-hosted ones are deleted from the
            // calendar, Outlook ones hidden from janus (read-only from here).
            act("/api/delete-event", dated(Bodies.deleteEvent(r)), edit: .removed(key: r.listKey)) { d in
                (d.string("mode") == "deleted" ? "deleted from calendar: " : "hidden: ") + r.title + " ✓" }
            return
        }
        act("/api/delete", dated(["id": r.id]), edit: .removed(key: r.listKey)) { _ in "deleted " + r.desc + " ✓" }
    }

    // ── optimistic start (2026-10-25: "when new time entry created, if it is
    // current it needs to immediately propagate to the current entry box") ──
    /// A typed command that plainly starts a timer → (desc, project, start).
    /// Same shape parseStart accepts, minus what tg-fast reads differently:
    /// "stop", and any 3-4 digit run (a trailing start time; mobile.py's
    /// _is_plain_switch uses the same test). /d and batches reconcile on reload.
    static func optimisticStart(_ t: String, now: Date) -> (String, String, Date)? {
        // Shown before the server answers now (2026-12-15), so only for what
        // run_command certainly routes to "start a timer named this".
        guard OptimisticEdit.isPlainStart(t), let (raw, at) = parseStart(t, now: now) else { return nil }
        let (desc, project) = stripAt(raw)
        if desc.isEmpty || desc.lowercased() == "stop" { return nil }
        return (desc, project, at)
    }
    /// "coffee @epcn" → ("coffee", "epcn"). The server resolves the code; this
    /// only feeds the placeholder row.
    static func stripAt(_ t: String) -> (String, String) {
        var project = ""
        let words = t.split(separator: " ").filter { w in
            if w.hasPrefix("@") && w.count > 1 { project = String(w.dropFirst()); return false }
            return true
        }
        return (words.joined(separator: " "), project)
    }
    func projectCodes() async -> [String] {
        if case .ok(let j) = await api.get(base + "/api/projects") { return Parsers.projectCodes(j) }
        return []
    }
}

// ── offline timers (2026-10-22 /bug: "when offline you should continue the
// time that was on, then allow me to create new timers as needed, then sync
// back up once online") ─────────────────────────────────────────────────────
// The running timer keeps ticking on screen (its row and the timer card read
// the start time, not the network). A timer started offline closes whatever
// was running at that moment: a server entry gets a queued /api/edit setting
// its end, a local one a queued closed /api/fill. The one still open when the
// network returns is sent last as an open /api/fill (a live Toggl timer from
// its real start). Everything persists, so a relaunch on the plane keeps it.
// Points: stopping offline only stops; swipe the synced entry to log 分.
extension JanusStore {
    struct LocalTimer: Codable {
        var id: String
        var desc: String
        var project: String
        var start: Date
        var end: Date? = nil
        var queued = false
    }
    private static let timersKey = "janus.localTimers"
    private static let stoppedKey = "janus.stoppedServer"

    var localTimers: [LocalTimer] {
        get { UserDefaults.standard.data(forKey: Self.timersKey).flatMap { try? JSONDecoder().decode([LocalTimer].self, from: $0) } ?? [] }
        set { UserDefaults.standard.set(try? JSONEncoder().encode(newValue), forKey: Self.timersKey) }
    }
    /// Server entries stopped offline: id → "HH:MM" end.
    var stoppedServer: [String: String] {
        get { UserDefaults.standard.dictionary(forKey: Self.stoppedKey) as? [String: String] ?? [:] }
        set { UserDefaults.standard.set(newValue, forKey: Self.stoppedKey) }
    }

    static func hhmm(_ d: Date) -> String { let f = DateFormatter(); f.dateFormat = "HH:mm"; return f.string(from: d) }
    static func todayAt(_ hhmm: String) -> Date? {
        let p = hhmm.replacingOccurrences(of: ":", with: "")
        guard p.count == 4, let h = Int(p.prefix(2)), let m = Int(p.suffix(2)), h < 24, m < 60 else { return nil }
        return Calendar.current.date(bySettingHour: h, minute: m, second: 0, of: Date())
    }

    /// "coffee @epcn" → (desc, now); "1840 coffee" → (desc, 18:40). nil for
    /// anything else (ranges, +N, /d, batches): those queue as typed.
    static func parseStart(_ t: String, now: Date) -> (String, Date)? {
        if t.hasPrefix("/") || t.hasPrefix("+") || t.contains(",") || t.contains("，") { return nil }
        if t.range(of: #"\b\d{4}-\d{4}\b"#, options: .regularExpression) != nil { return nil }
        let parts = t.split(separator: " ", maxSplits: 1).map(String.init)
        if parts.count == 2, parts[0].count == 4, let at = todayAt(parts[0]) { return (parts[1], at) }
        if let (desc, at) = trailingStart(t) { return (desc, at) }
        return (t, now)
    }

    /// "biking lesson 1626-" / "… 1626" / "… 1626- @xk87" → ("biking lesson
    /// [@xk87]", 16:26): a trailing HHMM, optionally open-ended with "-",
    /// is the start of a still-running entry (2026-10-25; tg-fast parses
    /// the same forms server-side).
    static func trailingStart(_ t: String) -> (String, Date)? {
        guard let r = t.range(of: #"\s(\d{4})\s*-?(?=(\s+@\S+)?\s*$)"#, options: .regularExpression)
        else { return nil }
        let hhmm = t[r].filter(\.isNumber)
        guard let at = todayAt(String(hhmm)) else { return nil }
        let desc = (String(t[..<r.lowerBound]) + String(t[r.upperBound...]))
            .trimmingCharacters(in: .whitespaces)
        return desc.isEmpty ? nil : (desc, at)
    }

    func startOffline(desc: String, project: String, at start: Date) {
        closeRunning(at: start)
        var ts = localTimers
        ts.append(LocalTimer(id: "local-" + UUID().uuidString, desc: desc, project: project, start: start))
        localTimers = ts
        rowsChangedOffline("▶ \(desc) · offline, syncs when back online")
    }

    func stopOffline(_ r: TimelineRow) {
        closeRunning(at: Date())
        rowsChangedOffline("■ stopped offline · swipe to log 分 once synced")
    }

    /// End whatever is running at `t`: the open local timer (queue its closed
    /// fill) or the server's running entry (queue an edit with its end).
    private func closeRunning(at t: Date) {
        var ts = localTimers
        if let i = ts.lastIndex(where: { $0.end == nil }) {
            ts[i].end = t
            let lt = ts[i]
            let closed = Bodies.fill(desc: lt.desc, start: Self.hhmm(lt.start), end: Self.hhmm(t), project: lt.project)
            if lt.queued {
                // Its open start is already in the outbox (a replay that did
                // not get through). Rewrite that item in place, same id: if
                // the server never did the start it gets the closed entry;
                // if it did, it answers the repeat and the timer is still
                // running there to be stopped. Never two entries.
                if t.timeIntervalSince(lt.start) >= 60 {
                    if !outbox.update(ref: lt.id, url: base + "/api/fill", body: closed, label: "fill \(lt.desc)") {
                        enqueueOffline("/api/fill", closed, label: "fill \(lt.desc)")
                    }
                }
            } else if t.timeIntervalSince(lt.start) >= 60 {
                enqueueOffline("/api/fill", closed, label: "fill \(lt.desc)")
            }
            localTimers = ts
        } else if let r = rows.first(where: { $0.running && !$0.isLocal }) {
            enqueueOffline("/api/edit", Bodies.edit(id: r.id, desc: r.desc, start: r.start, end: Self.hhmm(t),
                                                    project: r.project), label: "stop \(r.desc)")
            var s = stoppedServer; s[r.id] = Self.hhmm(t); stoppedServer = s
        }
    }

    private func enqueueOffline(_ path: String, _ body: [String: Any], label: String) {
        outbox.enqueue(url: base + path, body: body, label: label)
        pending = outbox.count
    }

    private func rowsChangedOffline(_ msg: String) {
        rows = visible((timeline?.rows ?? rows).filter { !$0.isLocal })
        Platform.haptic(.success)
        toast.show(msg)
    }

    /// Server rows with offline edits applied, plus the local timers.
    func overlay(_ server: [TimelineRow]) -> [TimelineRow] {
        let stopped = stoppedServer
        let locals = localTimers
        guard !stopped.isEmpty || !locals.isEmpty else { return server }
        var out = server.map { r -> TimelineRow in
            guard let end = stopped[r.id], r.running else { return r }
            var y = r; y.running = false; y.end = end; return y
        }
        for lt in locals {
            var r = TimelineRow(type: "entry")
            r.id = lt.id; r.desc = "⇡ " + lt.desc; r.project = lt.project
            r.color = ProjectColors.hex(for: lt.project)   // offline row: local palette (2026-11-12)
            r.start = Self.hhmm(lt.start)
            r.end = lt.end.map(Self.hhmm) ?? "now"
            r.running = lt.end == nil
            r.minutes = Int(((lt.end ?? Date()).timeIntervalSince(lt.start)) / 60)
            out.append(r)
        }
        return out
    }
}

/// A 中文 entry the server just created with no kid tag (its Toggl id).
struct KidAsk {
    let id: String
}

/// A pending points question for a swipe the server couldn't price.
struct PointsAsk {
    let path: String
    let body: [String: Any]
    let desc: String
    let minutes: Int
    let current: Int?          // set when correcting an already-logged row
    let toastText: (JSON) -> String
}
