import Foundation
import InkwellCore

// Parsers and request bodies against literal payloads captured from the
// Flask services (tools/dtd/dtd.py, tools/janus/mobile.py). Same fixtures as
// the Android client's ModelsTest.kt. If a server field is renamed these
// fail before anything ships to the phone.

var failures = 0
func check(_ cond: @autoclosure () -> Bool, _ msg: String, file: String = #file, line: Int = #line) {
    if !cond() { failures += 1; print("FAIL \(line): \(msg)") }
}
func eq<T: Equatable>(_ a: T, _ b: T, _ msg: String = "", line: Int = #line) {
    if a != b { failures += 1; print("FAIL \(line): \(msg) — got \(a), expected \(b)") }
}

let tasksJson = """
{"ok": true, "tasks": [
  {"id": "6hcW1", "raw": "1 cal (15) [15]", "title": "1 cal", "est": 15, "points": 15,
   "color": "#7dd3fc", "domain": "hcb", "recurring": true, "variablePrompt": false},
  {"id": "6hcW2", "raw": "xk20 (30)", "title": "xk20", "est": 30, "points": null,
   "color": "#f9a8d4", "domain": "xk87", "recurring": false, "variablePrompt": true},
  {"id": "6hcW3", "raw": "ship inkwell (60) [40]", "title": "ship inkwell", "est": 60, "points": 40,
   "color": "#60a5fa", "domain": "i9", "recurring": false, "variablePrompt": false, "agent": true, "running": true}
], "summary": {"points": 497, "done": 12}}
"""

// parses_tasks_with_nullable_points
do {
    let j = JSON.parse(tasksJson)!
    let tasks = Parsers.tasks(j)
    eq(tasks.count, 3, "task count")
    check(!tasks[0].agent && !tasks[0].running, "flags default false when absent")
    check(tasks[2].agent && tasks[2].running, "agent + running parsed")
    eq(tasks[2].prefix, "▶ 😈 ", "prefix order: running, agent")
    eq(tasks[0].prefix, "↻ ", "recurring prefix")
    eq(tasks[0].points, 15, "points")
    check(tasks[1].points == nil, "null points → nil")
    check(tasks[1].variablePrompt, "variablePrompt")
    eq(tasks[0].color, "#7dd3fc", "color")
    eq(tasks[0].meta, "(15) [15]", "meta")
    eq(tasks[1].meta, "(30)", "meta without points")
    eq(Parsers.summary(j), DtdSummary(points: 497, done: 12), "summary")
}

// est_falls_back_to_raw_then_domain_default (bug 2026-10-22: hcmc/i444 blank)
do {
    let estJson = """
    {"ok": true, "tasks": [
      {"id": "a", "raw": "night hcmc", "title": "night hcmc", "est": null, "points": null,
       "color": "#0d3b66", "domain": "hcmc", "recurring": true, "variablePrompt": true},
      {"id": "b", "raw": "i444", "title": "i444", "est": null, "points": null,
       "color": "#616161", "domain": "i444", "recurring": true, "variablePrompt": true},
      {"id": "c", "raw": "read paper (45)", "title": "read paper", "est": null, "points": null,
       "color": "#0d3b66", "domain": "hcmc", "recurring": false, "variablePrompt": false},
      {"id": "d", "raw": "random (12)", "title": "random", "est": null, "points": null,
       "color": "#bdbdbd", "domain": "", "recurring": false, "variablePrompt": false}
    ]}
    """
    let ts = Parsers.tasks(JSON.parse(estJson)!)
    eq(ts[0].est, 30, "hcmc default est")
    eq(ts[0].meta, "(30)", "hcmc shows default time")
    eq(ts[1].est, 15, "i444 default est")
    eq(ts[2].est, 45, "raw (N) wins over domain default")
    eq(ts[3].est, 12, "raw (N) recovers est for domains without a default")
}

// variable_prompt_is_the_server_label (2026-10-25: cpap never asked). dtd.py
// sends the prompt TEXT or null, not a Bool; ritual cards now carry 分.
do {
    let vj = """
    {"ok": true, "tasks": [
      {"id": "c", "raw": "cpap (1) [3]", "title": "cpap", "est": "(1) [3]", "points": 3,
       "domain": "hcb", "variablePrompt": "CPAP quality (1-3)"},
      {"id": "x", "raw": "xk22 (20)", "title": "xk22", "points": 0, "variablePrompt": "xk22 minutes (Ren)"},
      {"id": "p", "raw": "plain [5]", "title": "plain", "points": 5, "variablePrompt": null},
      {"id": "r", "raw": "😈 -1ibx", "title": "😈 -1ibx", "est": "[3]", "points": 3, "variablePrompt": null}
    ]}
    """
    let ts = Parsers.tasks(JSON.parse(vj)!)
    check(ts[0].variablePrompt && ts[1].variablePrompt, "label string → prompts")
    eq(ts[0].variableLabel, "CPAP quality (1-3)", "label kept for the alert")
    check(!ts[2].variablePrompt && ts[2].variableLabel.isEmpty, "null → no prompt")
    eq(ts[3].meta, "[3]", "ritual card shows its points")
    // 2026-11-22: a running variable habit opens its value prompt with the timer's minutes
    let pj = """
    {"ok": true, "tasks": [
      {"id": "h", "raw": "hiit (10) [23]", "title": "hiit", "variablePrompt": "hiit minutes", "running": true,
       "runningSince": 1700000000, "prefillBaseSecs": 720},
      {"id": "n", "raw": "hiit 11.21", "title": "hiit 11.21", "variablePrompt": "hiit minutes", "running": false}
    ]}
    """
    let ps = Parsers.tasks(JSON.parse(pj)!)
    eq(ps[0].prefillValue(now: Date(timeIntervalSince1970: 1700000000 + 6 * 60 + 20)), "18", "12m earlier + 6m running")
    eq(ps[0].prefillValue(now: Date(timeIntervalSince1970: 1700000000)), "12", "base alone at the start")
    eq(ps[1].prefillValue(), "", "not running → empty prompt")
    eq(ts[1].prefillValue(), "", "no start time from the server → empty prompt")
    let f = Parsers.form(JSON.parse(#"{"ok":true,"form":"0s","title":"0s","fields":[],"keepsCard":false,"closesIf":{"points_checked":"1"}}"#.data(using: .utf8)!)!)!
    check(f.closesCard(["points_checked": "1"]) && !f.closesCard(["points_checked": "0"]), "0s closes only when checked")
    let k = Parsers.form(JSON.parse(#"{"ok":true,"form":"1s","title":"1s","fields":[],"keepsCard":true,"closesIf":{}}"#.data(using: .utf8)!)!)!
    check(!k.closesCard([:]), "1s keeps its card")
    let old = Parsers.form(JSON.parse(#"{"ok":true,"form":"1hcb","title":"1 hcb","fields":[]}"#.data(using: .utf8)!)!)!
    check(old.closesCard([:]), "no hint (older server) → closes")
}

// hides_tasks_deferred_to_later_today (bug 2026-10-22: later-today rows showed now)
do {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = .current
    f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
    let now = f.date(from: "2026-10-22T12:00:00")!
    let schedJson = """
    {"ok": true, "tasks": [
      {"id": "late", "raw": "call bob (15)", "title": "call bob", "domain": "i9", "scheduled": "2026-10-22T15:00:00"},
      {"id": "early", "raw": "standup (10)", "title": "standup", "domain": "i9", "scheduled": "2026-10-22T09:00:00"},
      {"id": "dateonly", "raw": "pay rent", "title": "pay rent", "domain": "qz12", "scheduled": "2026-10-22"},
      {"id": "none", "raw": "inbox", "title": "inbox", "domain": "i447"},
      {"id": "tomorrow", "raw": "flight (30)", "title": "flight", "domain": "家", "scheduled": "2026-10-23T08:00:00"}
    ]}
    """
    let ts = Parsers.tasks(JSON.parse(schedJson)!)
    eq(ts.count, 5, "parsed all rows")
    check(ts[0].scheduledTime != nil, "later-today datetime parsed")
    check(ts[2].scheduledTime == nil, "date-only scheduled → nil (no time-of-day)")
    check(ts[3].scheduledTime == nil, "absent scheduled → nil")
    check(ts[0].deferredToLaterToday(now), "15:00 is later today → deferred")
    check(!ts[1].deferredToLaterToday(now), "09:00 already passed → visible")
    check(!ts[2].deferredToLaterToday(now), "date-only → never later-today")
    check(!ts[4].deferredToLaterToday(now), "tomorrow is a different day → not later-TODAY")
    eq(DtdTask.visible(ts, now: now).map(\.id), ["early", "dateonly", "none", "tomorrow"],
       "only the later-today row is hidden")
}

// done_body_carries_typed_value_like_the_web
do {
    let t = Parsers.tasks(JSON.parse(tasksJson)!)[1]
    eq(Bodies.done(t, value: "45m")["content"] as? String, "xk20 45", "typed value rides in content")
    eq(Bodies.done(t, value: "")["content"] as? String, "xk20 (30)", "blank = skip → raw")
    eq(Bodies.done(t, value: nil)["content"] as? String, "xk20 (30)", "nil → raw")
    eq(Bodies.done(t)["id"] as? String, "6hcW2", "id")
}

// delete_body_and_recurring_warning (2026-12-08)
do {
    let ts = Parsers.tasks(JSON.parse(tasksJson)!)
    eq(Bodies.deleteTask(ts[1])["id"] as? String, "6hcW2", "delete body = id")
    eq(Bodies.deleteTask(ts[1]).count, 1, "delete body carries only the id")
    check(ts[0].deleteWarning.contains("whole series"), "recurring delete warns about the series")
    check(!ts[1].deleteWarning.contains("series"), "one-off delete has no series warning")
}

// delay_options_shape
do {
    let d = Parsers.delayOptions(JSON.parse(#"{"ok":true,"blocks":[{"glyph":"酉","hour":16},{"glyph":"戌","hour":18}],"minutes":[10,30,60]}"#)!)
    eq(d.blocks.map(\.glyph), ["酉", "戌"], "block glyphs")
    eq(d.blocks.map(\.hour), [16, 18], "block hours")
    eq(d.minutes, [10, 30, 60], "minutes")
    eq(Bodies.delayHour(Parsers.tasks(JSON.parse(tasksJson)!)[0], hour: 16)["hour"] as? Int, 16, "delayHour body")
}

let timelineJson = """
{"ok": true, "date": "2026-09-24", "tracked_min": 512, "points": 497, "rows": [
  {"type": "divider", "label": "巳 08:00", "block": "巳", "pts": 42, "lpts": 40, "n1": 3},
  {"type": "gap", "start": "08:00", "end": "08:20", "minutes": 20},
  {"type": "entry", "id": 4565255703, "desc": "0g", "project": "g245", "color": "#c3fc0d",
   "tags": [], "start": "14:48", "end": "14:50", "minutes": 2, "running": false, "logged": true, "points": null},
  {"type": "entry", "id": 4565255999, "desc": "vibing", "project": "i9", "color": "#60a5fa",
   "tags": ["-2"], "tag_chips": [{"text": "-2", "bg": "#2979ff", "ink": "#ffffff"}], "start": "14:52", "end": "now", "minutes": 40, "running": true, "logged": false, "points": 20},
  {"type": "event", "title": "LX/JM", "project": "m5x2", "color": "#fbbf24", "start": "12:30", "end": "13:00",
   "minutes": 30, "is_past": true, "started": false,
   "start_iso": "2026-09-24T12:30:00-07:00", "end_iso": "2026-09-24T13:00:00-07:00"}
]}
"""

// parses_timeline_rows_and_numeric_ids
do {
    let tl = Parsers.timeline(JSON.parse(timelineJson)!)
    eq(tl.rows.count, 5, "row count")
    eq(tl.trackedMin, 512, "tracked")
    eq(tl.points, 497, "points")
    let entry = tl.rows[2]
    eq(entry.id, "4565255703", "Toggl ids arrive as JSON numbers → same digits")
    check(entry.logged, "logged")
    check(!entry.canSwipeRight, "already logged → inert on the right")
    check(entry.canSwipeLeft, "entry can edit")
    eq(entry.displayTitle, "✓ 0g", "logged prefix")
    let running = tl.rows[3]
    check(running.canSwipeRight, "running can swipe right")
    eq(running.rightLabel, "done (stop + log)", "running label: no 分 estimate")
    eq(running.tags, ["-2"], "tags")
    eq(running.displayTitle, "▶ vibing  #-2", "running title")
    eq(running.displayHead, "▶ vibing", "head carries no tags: the view draws them as chips")
    eq(running.chips, [TagChip(text: "-2", bg: "#2979ff", ink: "#ffffff")], "tag chip: the tag's own colour, from the server")
    var oldServer = running; oldServer.tagChips = []
    eq(oldServer.chips, [TagChip(text: "#-2", bg: "", ink: "")], "no tag_chips (older server) → dim #tag")
    eq(running.displayMeta, "14:52", "running meta: start only")
    eq(running.rightMeta, "40m", "running right meta: duration only, as the CLI")
    check(!tl.rows[0].canSwipeRight, "divider inert")
    // Divider 分 / -1₦ (2026-11-12: "blocks should show points for block and -1n points per block")
    eq(tl.rows[0].label, "巳:00", "divider label from block")
    eq(tl.rows[0].blockPts, 42, "divider pts")
    eq(tl.rows[0].blockLedgerPts, 40, "divider lpts")
    eq(tl.rows[0].blockN1, 3, "divider n1")
    eq(tl.rows[0].displayBlockPts, 42, "pts preferred over lpts")
    check(tl.rows[1].blockPts == nil && tl.rows[1].blockN1 == nil, "non-divider rows carry no block 分")
    check(!tl.rows[1].canSwipeLeft, "gaps: right-swipe only")
    eq(tl.rows[1].rightLabel, "fill", "gap label")
    eq(tl.rows[4].rightLabel, "log 分 (30m)", "past event label")
}

// timeline_points_null_when_neon_unreadable
do {
    let tl = Parsers.timeline(JSON.parse(#"{"ok":true,"rows":[],"tracked_min":0,"points":null,"date":"2026-09-24"}"#)!)
    check(tl.points == nil, "points null → nil")
}

// dtd_fuzzy_word: subsequence match, contiguous short-circuit, AND-per-word
do {
    func fuzzy(_ w: String, _ hay: String) -> Bool {   // mirror of DtdStore.fuzzyWord
        if hay.contains(w) { return true }
        var it = hay.makeIterator()
        for ch in w { var hit = false; while let h = it.next() { if h == ch { hit = true; break } }; if !hit { return false } }
        return true
    }
    check(fuzzy("biks", "fix bikes (delegate?) xk87"), "dropped letter still matches (subsequence)")
    check(fuzzy("xk87", "kids nature xk87"), "bare domain code matches contiguously")
    check(!fuzzy("prius", "kids nature lands end"), "no 'prius' chars in order → no match")
}

// timeline_is_today: present → honoured; absent → defaults true (old cache)
do {
    let past = Parsers.timeline(JSON.parse(#"{"ok":true,"rows":[],"tracked_min":0,"points":null,"date":"2026-10-21","is_today":false}"#)!)
    check(!past.isToday, "is_today:false → read-only past view")
    let today = Parsers.timeline(JSON.parse(#"{"ok":true,"rows":[],"tracked_min":0,"points":null,"date":"2026-10-22","is_today":true}"#)!)
    check(today.isToday, "is_today:true → live")
    check(Parsers.timeline(JSON.parse(timelineJson)!).isToday, "is_today absent → defaults true")
}

// janus_bodies_match_web_payloads
do {
    let tl = Parsers.timeline(JSON.parse(timelineJson)!)
    let log = Bodies.log(tl.rows[3])
    eq(log["id"] as? String, "4565255999", "log id")
    eq(log["minutes"] as? Int, 40, "log minutes")
    eq((log["tags"] as? [String])?.first, "-2", "log tags")
    let ev = Bodies.convertEvent(tl.rows[4])
    eq(ev["code"] as? String, "m5x2", "event code")
    eq(ev["is_past"] as? Bool, true, "event is_past")
    eq(ev["start_iso"] as? String, "2026-09-24T12:30:00-07:00", "event start_iso")
    eq(ev["title"] as? String, "LX/JM", "convert-event falls back to title when raw_title absent")
    // Haiku short titles (2026-11-12): convert must send the raw title the server keys on.
    var shortRow = tl.rows[4]; shortRow.title = "LX/JM short"; shortRow.rawTitle = "LX / JM weekly real-estate sync [in-person]"
    eq(Bodies.convertEvent(shortRow)["title"] as? String, "LX / JM weekly real-estate sync [in-person]", "convert-event sends raw_title over the displayed short")
    eq(Bodies.split(id: "1", mode: "bottom")["mode"] as? String, "bottom", "split mode")
    // Edit tags (2026-12-29): no tags argument = no key, so the server keeps
    // the entry's tags; a list is the full new set and [] clears them.
    check(Bodies.edit(id: "1", desc: "a", start: "", end: "", project: "i9")["tags"] == nil, "edit omits tags when untouched")
    eq(Bodies.edit(id: "1", desc: "a", start: "", end: "", project: "i9", tags: ["-2", "deep"])["tags"] as? [String], ["-2", "deep"], "edit carries the new tag set")
    eq(Bodies.edit(id: "1", desc: "a", start: "", end: "", project: "i9", tags: [])["tags"] as? [String], [], "edit sends [] to clear the last tag")
    eq(TagEdit.clean(" #-1, deep  #deep，xk20 "), ["-1", "deep", "xk20"], "typed tags: # dropped, split, deduped")
    eq(TagEdit.clean("  # "), [], "a bare # is no tag")
    eq(TagEdit.adding("#-2 deep", to: ["-2"]), ["-2", "deep"], "adding keeps order and skips what is there")
    eq(TagEdit.chip("-2"), TagChip(text: "-2", bg: "#2979ff", ink: "#ffffff"), "value tag chip before the server resolves it")
    eq(TagEdit.chip("deep"), TagChip(text: "#deep", bg: "", ink: ""), "unknown tag is dim #tag")
    eq(TagEdit.chip("m5x2"), TagChip(text: "m5x2", bg: "#d50032", ink: "#ffffff"), "a project-code tag wears its project's colour")
    eq(TagEdit.chip("自然").bg, "#2e7d32", "display tag colour before the server resolves it")
    eq(TagEdit.chip("auto", known: ["auto": TagChip(text: "😈", bg: "", ink: "")]).text, "😈", "a server chip wins")
    eq(TagEdit.knownChips(tl.rows)["-2"], TagChip(text: "-2", bg: "#2979ff", ink: "#ffffff"), "known chips read off the rows")
    eq(Array(TagEdit.suggestions(current: ["-2"], rows: tl.rows).prefix(3)), ["-1", "-3", "xk20"], "suggestions drop the entry's own tags")
    eq(Bodies.fill(desc: "nap", start: "13:00", end: "")["end"] as? String, "", "fill open end")
    check(Bodies.fill(desc: "nap", start: "13:00", end: "")["project"] == nil, "fill omits empty project")
    eq(Bodies.fill(desc: "nap", start: "13:00", end: "", project: "hcb")["project"] as? String, "hcb", "fill carries project")
    eq(Bodies.kidTag(id: "9", kid: "xk20")["kid"] as? String, "xk20", "kid-tag carries the kid")
    check(Bodies.kidTag(id: "9", kid: "xk20")["dismiss"] == nil, "kid-tag with a kid is not a dismissal")
    eq(Bodies.kidTag(id: "9", kid: nil)["dismiss"] as? Bool, true, "kid-tag nil = dismissed")
    eq(Bodies.kidTag(id: "9", kid: nil)["id"] as? String, "9", "kid-tag dismissal names the entry")
    // Event delete hides from janus only (2026-11-12: "swipe left should hide from janis only").
    let del = Bodies.deleteEvent(tl.rows[4])
    eq(del["hide_only"] as? Bool, true, "delete-event body carries hide_only")
    eq(del["title"] as? String, "LX/JM", "delete-event falls back to title when raw_title absent")
    eq(del["start_iso"] as? String, "2026-09-24T12:30:00-07:00", "delete-event start_iso")
    for b in [log, ev, del, Bodies.done(Parsers.tasks(JSON.parse(tasksJson)!)[0])] {
        check(JSONSerialization.isValidJSONObject(b), "body serializes")
    }
}

// classify trusts the body's verdict over the HTTP status
do {
    if case .error(let m) = Api.classify(data: Data(#"{"ok":false,"error":"needs_agent"}"#.utf8), status: 200) {
        eq(m, "needs_agent", "ok:false with 200")
    } else { check(false, "expected error for ok:false") }
    if case .error(let m) = Api.classify(data: Data(#"{"detail":"boom"}"#.utf8), status: 500) {
        eq(m, "HTTP 500", "500 without ok")
    } else { check(false, "expected error for 500") }
    if case .error(let m) = Api.classify(data: Data("<html>bad gateway</html>".utf8), status: 502) {
        eq(m, "HTTP 502: not JSON", "non-JSON")
    } else { check(false, "expected error for html") }
    if case .ok(let j) = Api.classify(data: Data(#"{"ok":true,"closed":true,"already":false}"#.utf8), status: 200) {
        check(j.bool("closed"), "closed parsed")
        check(!j.bool("already"), "already false")
    } else { check(false, "expected ok") }
}

// config trims trailing slash and falls back to defaults
do {
    InkwellConfig.resetToDefaults()
    eq(InkwellConfig.dtdBase, InkwellConfig.defaultDtd, "default dtd")
    InkwellConfig.dtdBase = "https://ix.tail9c51d5.ts.net:8560/"
    eq(InkwellConfig.dtdBase, "https://ix.tail9c51d5.ts.net:8560", "trailing slash trimmed")
    InkwellConfig.dtdBase = "   "
    eq(InkwellConfig.dtdBase, InkwellConfig.defaultDtd, "blank → default")
    eq(InkwellConfig.dashboardURL, InkwellConfig.defaultDashboard, "dashboard keeps its trailing slash")
    InkwellConfig.resetToDefaults()
}

// dtd over the Funnel (2026-11-19): token only to Ix's Funnel listener, the old
// default is retired, and writes queued against it follow the new base
do {
    InkwellConfig.resetToDefaults()
    InkwellConfig.bearer = "tok"
    let u = { (s: String) in URL(string: s)! }
    eq(InkwellConfig.bearer(for: u(InkwellConfig.defaultDtd + "/api/tasks")), "tok", "bearer goes to the Funnel route")
    check(InkwellConfig.bearer(for: u("https://ix.tail9c51d5.ts.net:8560/api/tasks")) == nil, "not to the tailnet serve port")
    check(InkwellConfig.bearer(for: u("https://evil.tail0000.ts.net:8443/dtd/api/tasks")) == nil, "not to another tailnet's host")
    check(InkwellConfig.bearer(for: u("http://ix.tail9c51d5.ts.net:8443/dtd/api/tasks")) == nil, "never over plain http")
    check(InkwellConfig.bearer(for: u("http://100.114.46.109:5560/api/tasks")) == nil, "not to the direct IP")
    InkwellConfig.bearer = ""
    check(InkwellConfig.bearer(for: u(InkwellConfig.defaultDtd + "/api/tasks")) == nil, "no token, no header")
    InkwellConfig.dtdBase = InkwellConfig.legacyDtd + "/"
    eq(InkwellConfig.dtdBase, InkwellConfig.defaultDtd, "a stored copy of the old default counts as unset")
    eq(InkwellConfig.migrated(InkwellConfig.legacyDtd + "/api/done"), InkwellConfig.defaultDtd + "/api/done", "queued write follows the new base")
    eq(InkwellConfig.migrated("http://100.114.46.109:5561/api/log"), "http://100.114.46.109:5561/api/log", "janus URLs untouched")
    InkwellConfig.dtdBase = "https://ix.tail9c51d5.ts.net:8560"
    eq(InkwellConfig.migrated(InkwellConfig.legacyDtd + "/api/done"), "https://ix.tail9c51d5.ts.net:8560/api/done", "…or a hand-set base")
    check(Outbox.isGateRefusal("unauthorized") && Outbox.isGateRefusal("rate limited") && !Outbox.isGateRefusal("HTTP 500"), "gate refusals hold the queue")
    InkwellConfig.resetToDefaults()
}

// markdown list autofill continues / breaks out like Obsidian
do {
    // Insert at caret (end of line): continue the marker on the next line.
    func cont(_ s: String) -> MarkdownList.Edit? {
        MarkdownList.onNewline(text: s as NSString, selection: NSRange(location: (s as NSString).length, length: 0))
    }
    eq(cont("- milk")?.replacement, "\n- ", "unordered continues")
    eq(cont("* milk")?.replacement, "\n* ", "asterisk bullet preserved")
    eq(cont("+ milk")?.replacement, "\n+ ", "plus bullet preserved")
    eq(cont("1. first")?.replacement, "\n2. ", "ordered increments")
    eq(cont("9. nine")?.replacement, "\n10. ", "ordered rolls into two digits")
    eq(cont("3) third")?.replacement, "\n4) ", "paren delimiter preserved")
    eq(cont("- [ ] todo")?.replacement, "\n- [ ] ", "checkbox continues unchecked")
    eq(cont("- [x] done")?.replacement, "\n- [ ] ", "checked box continues unchecked")
    eq(cont("  - nested")?.replacement, "\n  - ", "indent preserved")
    eq(cont("\t1. tabbed")?.replacement, "\n\t2. ", "tab indent preserved")
    check(cont("plain prose") == nil, "non-list line → plain newline")
    check(cont("") == nil, "empty buffer → plain newline")

    // Empty item: break out — strip the marker, no new line.
    let e1 = cont("- ")
    eq(e1?.replacement, "", "empty bullet strips marker")
    eq(e1?.range, NSRange(location: 0, length: 2), "clears the whole '- ' marker")
    eq(e1?.cursor, 0, "caret returns to line start")
    eq(cont("  - ")?.range, NSRange(location: 0, length: 4), "empty nested bullet clears indent+marker")
    eq(cont("1. ")?.replacement, "", "empty ordered breaks out")
    eq(cont("- [ ] ")?.replacement, "", "empty checkbox breaks out")

    // Caret position carries through on a continuation.
    let mid = "- a\n- b"
    let e2 = MarkdownList.onNewline(text: mid as NSString, selection: NSRange(location: 3, length: 0))
    eq(e2?.replacement, "\n- ", "continuation mid-buffer")
    eq(e2?.cursor, 6, "caret sits after the inserted marker")

    // A non-empty selection never triggers autofill.
    check(MarkdownList.onNewline(text: "- a" as NSString, selection: NSRange(location: 0, length: 3)) == nil,
          "selection replace → plain newline")
}

// headings and pipe tables (Inkwell renderer + live editor styling)
do {
    eq(MarkdownLine.headingLevel("# We are XBOX"), 1, "h1")
    eq(MarkdownLine.headingLevel("### Further details"), 3, "h3")
    eq(MarkdownLine.headingLevel("  ## indented"), 2, "leading spaces allowed")
    eq(MarkdownLine.headingLevel("##"), 2, "empty heading still a heading")
    check(MarkdownLine.headingLevel("#tag in prose") == nil, "#tag is not a heading")
    check(MarkdownLine.headingLevel("####### seven") == nil, "seven hashes is not a heading")
    check(MarkdownLine.headingLevel("plain") == nil, "plain line")

    check(MarkdownLine.isTableRow("| a | b |"), "piped row")
    check(MarkdownLine.isTableRow("|a|b"), "no trailing pipe still a row")
    check(!MarkdownLine.isTableRow("a | b"), "prose with a pipe is not a table")
    check(!MarkdownLine.isTableRow("|"), "lone pipe is not a row")
    check(MarkdownLine.isTableSeparator("|---|:--:| --: |"), "separator row")
    check(!MarkdownLine.isTableSeparator("| a | --- |"), "content row is not a separator")
    eq(MarkdownLine.tableCells("| a | **b** |  |"), ["a", "**b**", ""], "cells trimmed, empty cell kept")
    eq(MarkdownLine.tableCells(#"| x \| y | z |"#), ["x | y", "z"], "escaped pipe stays in the cell")
    eq(MarkdownLine.alignments("|:--|:-:|--:|---|"), [.leading, .center, .trailing, .leading], "alignments")
}

// Round 3 (2026-10-22): survey forms, janus preview points, offline outbox.
do {
    let f = Parsers.form(JSON.parse(#"{"ok":true,"form":"0s","title":"daily review","fields":[{"key":"title","label":"title","type":"text"},{"key":"mood","label":"mood","type":"scale","min":1,"max":7,"value":"5"}]}"#.data(using: .utf8)!)!)
    eq(f?.name, "0s", "form name")
    eq(f?.fields.count, 2, "form fields")
    eq(f?.fields[1].max, 7, "scale max")
    eq(f?.fields[1].value, "5", "prefill value")
    check(Parsers.form(JSON.parse(#"{"ok":false,"form":null}"#.data(using: .utf8)!)!) == nil, "no form → nil")

    let tl = Parsers.timeline(JSON.parse(#"{"date":"2026-10-22","rows":[{"type":"entry","id":"1","start":"15:05","end":"15:30","minutes":25,"desc":"XTECH Huddle","logged":false,"points":null,"preview_points":30}]}"#.data(using: .utf8)!)!)
    let r = tl.rows[0]
    eq(r.previewPoints, 30, "preview points parsed")
    eq(r.rightLabel, "log 分", "swipe label carries no 分 estimate (2026-10-25)")
    eq(r.displayMeta, "15:05", "start time only")
    eq(r.rightMeta, "25m", "no ~preview 分 in the right column (2026-10-25)")
    var pend = TimelineRow(type: "entry"); pend.id = "pending-x"
    check(pend.isPending && !pend.isLocal && !r.isPending, "optimistic start row is pending, not local")

    check(Outbox.isOffline("offline") && Outbox.isOffline("unreachable (tailnet down?)"), "offline errors queue")
    check(!Outbox.isOffline("timed out") && !Outbox.isOffline("HTTP 500"), "timeouts/server errors are not \"offline\"")
    let ob = Outbox("corecheck"); ob.clear()
    ob.enqueue(url: "http://x/api/done", body: ["id": "1"], label: "done a")
    ob.enqueue(url: "http://x/api/done", body: ["id": "2"], label: "done b")
    eq(ob.items.map(\.label), ["done a", "done b"], "outbox keeps order")
    ob.clear()
}

// Offline → online sync (2026-10-22 /bug): a stubbed network that first
// refuses every request (no connection), then accepts and records them.
final class StubNet: URLProtocol {
    static var online = false
    static var seen: [(path: String, body: [String: Any])] = []
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard StubNet.online else {
            client?.urlProtocol(self, didFailWithError: NSError(domain: NSURLErrorDomain, code: NSURLErrorNotConnectedToInternet))
            return
        }
        var data = request.httpBody
        if data == nil, let s = request.httpBodyStream {
            s.open(); var d = Data(); var buf = [UInt8](repeating: 0, count: 4096)
            while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; d.append(buf, count: n) }
            s.close(); data = d
        }
        let body = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        StubNet.seen.append((request.url?.path ?? "", body))
        let resp = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        let reply = request.url?.path == "/api/add" ? #"{"ok":true,"id":"NEW9"}"# : #"{"ok":true}"#
        client?.urlProtocol(self, didLoad: reply.data(using: .utf8)!)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

do {
    let cfg = URLSessionConfiguration.ephemeral
    cfg.protocolClasses = [StubNet.self]
    let api = Api(configuration: cfg)
    let ob = Outbox("corecheck-sync"); ob.clear()
    // What the dtd app queues offline: an add, a done on an existing task,
    // and a done on the task just added (content-only, no Todoist id yet).
    ob.enqueue(url: "http://ix/api/add", body: ["content": "buy milk (5) [2]"], label: "add", ref: "add:local-1")
    ob.enqueue(url: "http://ix/api/done", body: ["id": "T1", "content": "hiit (20) [10]"], label: "done T1", ref: "hide:T1")
    ob.enqueue(url: "http://ix/api/done", body: ["id": "$ref:add:local-1", "content": "buy milk (5) [2]"],
               label: "done local", ref: "hide:local-1")

    let sema = DispatchSemaphore(value: 0)
    var offlineRun: (sent: Int, rejected: [String], refs: [String]) = (0, [], [])
    var onlineRun: (sent: Int, rejected: [String], refs: [String]) = (0, [], [])
    var seenOffline = -1
    var queuedOffline = -1
    Task {
        StubNet.online = false
        offlineRun = await ob.flush(api)
        seenOffline = StubNet.seen.count; queuedOffline = ob.count
        StubNet.online = true
        onlineRun = await ob.flush(api)
        sema.signal()
    }
    sema.wait()
    eq(offlineRun.sent, 0, "offline flush sends nothing")
    eq(seenOffline, 0, "offline: no request reached the server")
    eq(queuedOffline, 3, "offline: all three stay queued")
    eq(onlineRun.sent, 3, "online flush sends all three")
    eq(ob.count, 0, "queue empty after sync")
    eq(StubNet.seen.map(\.path), ["/api/add", "/api/done", "/api/done"], "replayed in order")
    eq(StubNet.seen[1].body["id"] as? String, "T1", "offline done keeps its task id")
    eq(StubNet.seen[2].body["id"] as? String, "NEW9", "local task's done gets the id its add returned")
    eq(onlineRun.refs, ["add:local-1", "hide:T1", "hide:local-1"], "refs returned so the UI retires local rows")
    ob.clear()
}

// janus logged rows show 分 credited; log toast lists where it went (2026-10-26)
do {
    let tl = Parsers.timeline(JSON.parse(#"{"date":"2026-10-26","rows":[{"type":"entry","id":"1","start":"09:00","end":"09:40","minutes":40,"desc":"gym","logged":true,"points":null,"logged_points":17},{"type":"entry","id":"2","start":"09:40","end":"10:00","minutes":20,"desc":"x","logged":true,"points":null},{"type":"entry","id":"3","start":"10:00","end":"10:30","minutes":30,"desc":"y","logged":false,"points":25}]}"#)!)
    eq(tl.rows[0].loggedPoints, 17, "logged_points parsed")
    eq(tl.rows[0].rightMeta, "40m [17]", "logged row: duration then [分], the CLI's _entry_dur_display")
    eq(tl.rows[1].rightMeta, "20m", "logged without a number keeps duration")
    eq(tl.rows[2].rightMeta, "30m", "unlogged row: duration only, no would-be [N]")
    eq(Parsers.creditsSummary(JSON.parse(#"{"ok":true,"credits":[{"col":"hcb","points":12},{"col":"0g","points":5}]}"#)!),
       "+12 hcb · +5 0g", "credits toast text")
    check(Parsers.creditsSummary(JSON.parse(#"{"ok":true,"credits":[]}"#)!) == nil, "no credits → nil")
    check(Parsers.creditsSummary(JSON.parse(#"{"ok":true}"#)!) == nil, "old server → nil")
}

// dtd context chips (2026-12-26): 💻 is a row with no glyph, a two-glyph row
// fits either, and 🖐 matches with or without U+FE0F.
do {
    func t(_ id: String, _ ctx: String) -> DtdTask {
        DtdTask(id: id, raw: id, title: id, est: nil, points: nil, color: "#fff", domain: "",
                recurring: false, variablePrompt: false, ctx: ctx)
    }
    let list = [t("a", ""), t("b", "📱"), t("c", "🖐️"), t("d", "🖐️🚶")]
    let ids = { (p: String) in list.filter { $0.fitsContext(p) }.map(\.id).joined() }
    eq(ids(""), "abcd", "no chip: everything")
    eq(ids("💻"), "a", "💻: rows with no glyph")
    eq(ids("📱"), "b", "📱")
    eq(ids("🚶"), "d", "🚶: a two-context row")
    eq(ids("🖐️"), "cd", "🖐️ with the variation selector")
    eq(ids("🖐"), "cd", "🖐 without it")
    eq(DtdTask.contextChips.count, 4, "four chips")
}

// dtd ctrl-t views on the phone (2026-11-08): project groups by domain,
// time is shortest first, active rows pinned, ties keep server order.
do {
    func t(_ id: String, _ dom: String, _ est: Int?, running: Bool = false) -> DtdTask {
        DtdTask(id: id, raw: id, title: id, est: est, points: nil, color: "#fff", domain: dom,
                recurring: false, variablePrompt: false, running: running)
    }
    let list = [t("a", "xk87", 30), t("b", "", 5), t("c", "i9", nil), t("d", "i9", 10),
                t("e", "hcb", 10), t("f", "xk87", 2, running: true)]
    let ids = { (s: DtdSort) in DtdTask.ordered(list, by: s).map(\.id).joined() }
    eq(ids(.standard), "abcdef", "standard keeps server order")
    eq(ids(.project), "fecdab", "project: active first, then domain, untagged last, ties in server order")
    eq(ids(.time), "fbdeac", "time: active first, then shortest (N), no estimate last")
    eq(DtdSort.standard.next, .project, "cycle 1")
    eq(DtdSort.project.next, .time, "cycle 2")
    eq(DtdSort.time.next, .standard, "cycle wraps")
}

// dtd bundling on the phone (2026-12-05): group fields parse, draw 📦/└/🤖/🔔,
// an outcome moves with its inputs, ticking an input lowers the outcome's [N].
do {
    let j = JSON.parse(#"{"tasks":[{"id":"P","raw":"purchase l912 (240) [1360]","title":"purchase l912","points":1360,"groupParent":true,"groupChild":false,"parentId":"","owner":""},{"id":"A","raw":"agree funding (10) [30]","title":"agree funding","points":30,"groupChild":true,"parentId":"P","owner":"agent"},{"id":"B","raw":"ping Ticor (5) [40]","title":"ping Ticor","points":40,"groupChild":true,"parentId":"P","owner":"waiting"},{"id":"X","raw":"plain [5]","title":"plain","points":5}]}"#)!
    let ts = Parsers.tasks(j)
    eq(ts.map(\.groupParent), [true, false, false, false], "groupParent parsed")
    eq(ts.map(\.groupChild), [false, true, true, false], "groupChild parsed")
    eq(ts[1].parentId, "P", "parentId parsed")
    eq(ts.map(\.prefix), ["📦 ", "└ 🤖 ", "└ 🔔 ", ""], "group/owner glyphs as on the web")
    eq(DtdTask.blockRange(ts, at: 0), 0..<3, "an outcome moves with its inputs")
    eq(DtdTask.blockRange(ts, at: 1), 1..<2, "an input moves alone")
    eq(DtdTask.blockRange(ts, at: 3), 3..<4, "a plain row moves alone")
    let paid = DtdTask.payParent(ts, child: ts[1], by: 30)
    eq(paid[0].points, 1330, "ticking an input lowers its outcome at once")
    eq(DtdTask.payParent(paid, child: ts[1], by: -30)[0].points, 1360, "a failed done puts it back")
    eq(DtdTask.payParent(ts, child: ts[3], by: 5).map(\.points), ts.map(\.points), "no parent, no change")
    let r = ts[1].withRunning(true)
    check(r.running && r.groupChild && r.parentId == "P" && r.owner == "agent", "withRunning keeps the group fields")
    eq(Bodies.start(ts[3])["id"] as? String, "X", "start carries the id for the shared started tier")
}

// Collapsed groups (2026-12-08): an outcome hides its inputs until tapped,
// shows its count after the name and the block's overall (time) [value].
do {
    let j = JSON.parse(#"{"tasks":[{"id":"P","raw":"Spokane prep (15) [294]","title":"Spokane prep","points":294,"groupParent":true,"groupSize":2,"groupPts":294,"groupMin":55},{"id":"A","raw":"childcare (20) [40]","title":"childcare","points":40,"groupChild":true,"parentId":"P"},{"id":"B","raw":"tickets (35) [25]","title":"tickets","points":25,"groupChild":true,"parentId":"P","running":true},{"id":"X","raw":"plain (5) [5]","title":"plain","points":5}]}"#)!
    let ts = Parsers.tasks(j)
    eq(ts[0].countSuffix, " 2", "count after the outcome's name")
    eq(ts[3].countSuffix, "", "no count on a plain row")
    eq(ts[0].meta, "(55) [294]", "outcome shows the block's overall time and value")
    eq(ts[0].points, 294, "points stay the outcome's own payout")
    eq(DtdTask.collapsed(ts, expanded: [], filtering: false).map(\.id), ["P", "B", "X"], "collapsed: only a running input shows")
    eq(DtdTask.collapsed(ts, expanded: ["P"], filtering: false).map(\.id), ["P", "A", "B", "X"], "tapped open")
    eq(DtdTask.collapsed(ts, expanded: [], filtering: true).map(\.id), ["P", "A", "B", "X"], "a filter reaches inputs")
    eq(DtdTask.payParent(ts, child: ts[1], by: 40)[0].meta, "(55) [254]", "ticking an input lowers the rollup too")
    // "N left" = terminal dtd's "N tasks": rows on screen, collapsed inputs not counted (2026-12-17).
    eq(DtdTask.leftCount(ts, expanded: []), 3, "left: a collapsed outcome is one row")
    eq(DtdTask.leftCount(ts, expanded: ["P"]), 4, "left: an opened outcome counts its inputs")
    let lj = JSON.parse(#"{"tasks":[{"id":"P","raw":"p [9]","title":"p","groupParent":true,"groupSize":2},{"id":"A","raw":"a","title":"a","groupChild":true,"parentId":"P","lifted":true},{"id":"B","raw":"b","title":"b","groupChild":true,"parentId":"P"}]}"#)!
    eq(DtdTask.collapsed(Parsers.tasks(lj), expanded: [], filtering: false).map(\.id), ["P", "A"], "a started or claimed input stays on screen, as in the terminal")
    eq(DtdTask.leftCount(Parsers.tasks(lj), expanded: []), 2, "left counts the lifted input")
}

// 😈 -1ibx says where the unread is (2026-12-17): the per-inbox badge leads
// the meta and the row links to the busiest inbox.
do {
    let j = JSON.parse(#"{"tasks":[{"id":"R","raw":"😈 -1ibx","title":"😈 -1ibx","badge":"em:1 e个:0 sm:0 si:2","link":"slack://open","linkName":"si"},{"id":"H","raw":"ibx i9 (4) [20]","title":"ibx i9","est":4,"points":20,"badge":"✉3"},{"id":"X","raw":"plain (5) [5]","title":"plain","est":5,"points":5}]}"#)!
    let ts = Parsers.tasks(j)
    eq(ts[0].meta, "em:1 e个:0 sm:0 si:2 ↗", "ritual card: badge then the link mark")
    eq(ts[0].link, "slack://open", "ritual card carries the busiest inbox's link")
    eq(ts[0].linkName, "si", "and its label")
    eq(ts[1].meta, "✉3 (4) [20]", "inbox habit: envelope count ahead of (time) [value]")
    eq(ts[2].meta, "(5) [5]", "no badge, meta unchanged")
    eq(ts[0].withRunning(true).badge, "em:1 e个:0 sm:0 si:2", "badge survives a copy")
}

// janus habit strip (2026-11-10): habits.line1/line2 -> Timeline.habits; absent
// (lite pass, past day) -> []; the lite carry-over keeps the prior strip.
do {
    let full = JSON.parse(##"{"rows":[],"tracked_min":0,"points":12,"date":"2026-11-10","is_today":true,"habits":{"line1":[{"text":"hiit","bg":"#f81d78"},{"text":"ص 8","bg":"#aa00ff"}],"line2":[{"text":"hcb -1183","bg":"#f81d78"},{"text":"kcal 650","bg":"#f81d78"}]}}"##)!
    let t = Parsers.timeline(full)
    eq(t.habits.count, 2, "two strip lines")
    eq(t.habits[0].map(\.text), ["hiit", "ص 8"], "line 1 chips")
    eq(t.habits[1].last, HabitChip(text: "kcal 650", bg: "#f81d78"), "kcal closes the hcb line")
    let lite = Parsers.timeline(JSON.parse(##"{"rows":[],"tracked_min":0,"points":null,"date":"2026-11-10","is_today":true,"lite":true}"##)!)
    eq(lite.habits.count, 0, "no habits key -> empty strip")
    eq(lite.carryingHabits(from: t).habits, t.habits, "lite pass keeps the same day's strip")
    let other = Parsers.timeline(JSON.parse(##"{"rows":[],"tracked_min":0,"points":null,"date":"2026-11-09","is_today":false}"##)!)
    eq(other.carryingHabits(from: t).habits.count, 0, "a different day never inherits it")
    let oneLine = Parsers.timeline(JSON.parse(##"{"rows":[],"tracked_min":0,"date":"2026-11-10","habits":{"line1":[],"line2":[{"text":"kcal 1","bg":"#f81d78"}]}}"##)!)
    eq(oneLine.habits.count, 1, "an empty line is dropped, not drawn blank")
}

// Lite after full keeps what the lite pass lacks (2026-11-12): divider
// pts/lpts/n1 by block, the habit strip + summary, Σ分, and the calendar
// events — gaps carved around them and the event slotted after its block's
// divider — so the 60 s background poll never blanks the screen.
do {
    let full = Parsers.timeline(JSON.parse(##"""
      {"ok":true,"date":"2026-11-12","is_today":true,"tracked_min":300,"points":123,
      "rows":[
        {"type":"divider","label":"未 12:00","block":"未","pts":30,"lpts":28,"n1":2},
        {"type":"entry","id":4565301001,"desc":"lunch","project":"xk87","color":"#fd6c1d","start":"12:00","end":"13:50","minutes":110,"running":false,"logged":false},
        {"type":"divider","label":"申 14:00","block":"申","pts":null,"lpts":12,"n1":null},
        {"type":"gap","start":"13:50","end":"14:30","minutes":40},
        {"type":"event","title":"LX/JM","project":"m5x2","color":"#d50032","start":"14:30","end":"15:00","minutes":30,"is_past":false,"started":false,"start_iso":"2026-11-12T14:30:00-08:00","end_iso":"2026-11-12T15:00:00-08:00","event_id":"ev1","calendar_id":"c@g"},
        {"type":"gap","start":"15:00","end":"15:20","minutes":20}
      ],
      "habits":{"summary":"0₦ 12/17 · 0l 0t notes","line1":[{"text":"0l","bg":"#aa00ff"}],"line2":[]}}
      """##)!)
    eq(full.habitSummary, "0₦ 12/17 · 0l 0t notes", "habits.summary parsed")
    eq(full.rows[2].displayBlockPts, 12, "lpts fills in when pts is null")
    // The lite payload: Toggl entries + gaps only, no Neon, no events — the
    // gap runs straight through the event's window.
    let lite = Parsers.timeline(JSON.parse(##"""
      {"ok":true,"date":"2026-11-12","is_today":true,"tracked_min":305,"points":null,"lite":true,
      "rows":[
        {"type":"divider","label":"未 12:00","block":"未"},
        {"type":"entry","id":4565301001,"desc":"lunch","project":"xk87","color":"#fd6c1d","start":"12:00","end":"13:50","minutes":110,"running":false,"logged":false},
        {"type":"divider","label":"申 14:00","block":"申"},
        {"type":"gap","start":"13:50","end":"15:20","minutes":90},
        {"type":"entry","id":2,"desc":"coffee","project":"epcn","color":"","start":"15:20","end":"now","minutes":5,"running":true,"logged":false}
      ]}
      """##)!)
    check(lite.rows[0].blockPts == nil && lite.habitSummary.isEmpty && lite.points == nil, "lite carries nothing Neon-derived")
    let c = lite.carrying(from: full)
    eq(c.points, 123, "Σ分 carried")
    eq(c.trackedMin, 305, "lite's own tracked minutes win")
    eq(c.habitSummary, "0₦ 12/17 · 0l 0t notes", "summary carried")
    eq(c.habits, full.habits, "strip carried")
    eq(c.rows[0].blockPts, 30, "未 pts carried")
    eq(c.rows[0].blockN1, 2, "未 n1 carried")
    eq(c.rows[2].blockLedgerPts, 12, "申 lpts carried")
    check(c.rows[2].blockPts == nil, "a nil the full pass also had stays nil")
    eq(c.rows.map(\.type), ["divider", "entry", "divider", "gap", "event", "gap", "entry"], "event re-slotted, gap carved around it")
    eq(c.rows[3].start + "-" + c.rows[3].end, "13:50-14:30", "gap before the event")
    eq(c.rows[3].minutes, 40, "carved gap minutes")
    eq(c.rows[4].eventId, "ev1", "the carried event")
    eq(c.rows[5].start + "-" + c.rows[5].end, "15:00-15:20", "gap after the event")
    eq(c.rows[6].resolvedColor, "#00bfa5", "empty server colour → local palette (epcn)")
    eq(c.rows[1].resolvedColor, "#fd6c1d", "server colour wins when present")
    // A full pass with values present is never overwritten by the carry.
    let again = full.carrying(from: c)
    eq(again.rows[0].blockPts, 30, "present value kept")
    eq(again.rows.count, full.rows.count, "a payload with events gets none added")
    // A FULL pass with no events (hidden / converted) and failed Excel reads
    // keeps its 分 carry but never resurrects the events.
    let noEvents = Parsers.timeline(JSON.parse(##"{"ok":true,"date":"2026-11-12","is_today":true,"tracked_min":1,"points":null,"rows":[{"type":"divider","label":"未 12:00","block":"未"},{"type":"gap","start":"13:50","end":"15:20","minutes":90}]}"##)!)
    let ne = noEvents.carrying(from: c)
    check(!noEvents.isLite && !ne.rows.contains(where: \.isEvent), "full pass without events inherits none")
    eq(ne.rows[0].blockPts, 30, "…but still carries the divider 分")
    // Different day: nothing crosses midnight.
    let tomorrow = Parsers.timeline(JSON.parse(##"{"ok":true,"date":"2026-11-13","is_today":true,"tracked_min":0,"points":null,"lite":true,"rows":[{"type":"gap","start":"00:00","end":"00:10","minutes":10}]}"##)!)
    let t2 = tomorrow.carrying(from: c)
    check(t2.points == nil && t2.habitSummary.isEmpty && t2.rows.count == 1, "a new day inherits nothing")
    // Tiny leftovers under MIN_GAP_MIN vanish, like the server's leaf gaps.
    var ev = TimelineRow(type: "event"); ev.start = "14:02"; ev.end = "14:28"; ev.title = "x"
    var g = TimelineRow(type: "gap"); g.start = "14:00"; g.end = "14:30"; g.minutes = 30
    eq(Timeline.merging(events: [ev], into: [g]).map(\.type), ["event"], "2-minute slivers dropped")
    // Stable List keys (offset ids shifted under an open swipe).
    let keys = TimelineRow.listKeys(c.rows)
    eq(keys[0], "d:未:00", "divider key")
    eq(keys[1], "e:4565301001", "entry key")
    eq(keys[3], "g:13:50", "gap key")
    eq(keys[4], "v:ev1", "event key")
    eq(Set(keys).count, keys.count, "keys unique")
    eq(TimelineRow.listKeys([g, g]), ["g:14:00", "g:14:00#2"], "duplicates disambiguated")
}

// Local project palette (2026-11-12: "janus color should be a local hashmap
// lookup and instantaneous"): the static map is mobile.py COLORS; a learned
// server colour wins over it; unknown / blank → DEFAULT_COLOR.
do {
    ProjectColors.forgetLearned()
    eq(ProjectColors.hex(for: "i9"), "#2979ff", "i9 from the static map")
    eq(ProjectColors.hex(for: "家"), "#00b8d4", "家 from the static map")
    eq(ProjectColors.hex(for: "zz-unknown"), ProjectColors.defaultHex, "unknown → default")
    eq(ProjectColors.hex(for: ""), ProjectColors.defaultHex, "no project → default")
    eq(ProjectColors.defaultHex, "#bdbdbd", "DEFAULT_COLOR")
    var r = TimelineRow(type: "entry"); r.project = "i9"; r.color = "#123456"
    var bad = TimelineRow(type: "entry"); bad.project = "hcb"; bad.color = "red"
    ProjectColors.learn(from: [r, bad])
    eq(ProjectColors.hex(for: "i9"), "#123456", "server palette learned over the static map")
    eq(ProjectColors.hex(for: "hcb"), "#f81d78", "non-hex colour not learned")
    ProjectColors.forgetLearned()
    eq(ProjectColors.hex(for: "i9"), "#2979ff", "forget restores the static map")
}

// Optimistic janus edits (2026-12-15, "responsiveness of janus ios too low"):
// the row changes when the swipe fires, survives a payload that lands while
// the write is in flight, and is a no-op once the server shows the change.
do {
    func entry(_ id: String, _ desc: String, _ start: String, _ end: String, running: Bool = false) -> TimelineRow {
        var r = TimelineRow(type: "entry"); r.id = id; r.desc = desc; r.start = start; r.end = end; r.running = running
        return r
    }
    var div = TimelineRow(type: "divider"); div.label = "未:00"
    var ev = TimelineRow(type: "event"); ev.eventId = "ev1"; ev.title = "sync"; ev.start = "13:00"; ev.end = "13:30"
    let rows = [div, entry("1", "email", "12:00", "12:40"), ev, entry("2", "coffee", "12:40", "now", running: true)]

    // logged: only that entry; applying twice changes nothing more.
    let lg = OptimisticEdit.logged(id: "1")
    let l1 = lg.apply(rows)
    check(l1[1].logged && !l1[3].logged, "logged marks the one entry")
    eq(l1[1].displayTitle, "✓ email", "…and it reads ✓ at once")
    eq(lg.apply(l1), l1, "logged is idempotent")
    eq(OptimisticEdit.logged(id: "nope").apply(rows), rows, "unknown id is a no-op")

    // stopped: the running entry ends at `at`, logged; the timer card empties.
    let st = OptimisticEdit.stopped(id: "2", at: "13:05")
    let s1 = st.apply(rows)
    check(!s1[3].running && s1[3].logged, "stopped ends + logs the running entry")
    eq(s1[3].end, "13:05", "stopped sets the end")
    check(!s1.contains(where: \.running), "nothing left running")
    eq(st.apply(s1), s1, "stopped is idempotent")
    // The server already shows it stopped at its own minute: left alone.
    let serverStopped = [div, entry("1", "email", "12:00", "12:40"), ev, entry("2", "coffee", "12:40", "13:06")]
    eq(st.apply(serverStopped), serverStopped, "stopped never rewrites a settled entry")

    // removed: by list key, entry or event.
    eq(OptimisticEdit.removed(key: "e:1").apply(rows).map(\.listKey), ["d:未:00", "v:ev1", "e:2"], "entry removed")
    eq(OptimisticEdit.removed(key: "v:ev1").apply(rows).count, 3, "event removed")
    check(OptimisticEdit.removed(key: "e:1").settlesOnLite, "an entry edit is proven by the lite pass")
    check(!OptimisticEdit.removed(key: "v:ev1").settlesOnLite, "an event edit waits for the full pass")
    check(lg.settlesOnLite && st.settlesOnLite, "log / stop settle on lite")

    // retagged: the entry's chips change at once; other rows are untouched.
    let rt = OptimisticEdit.retagged(id: "1", tags: ["-2", "deep"], chips: [TagEdit.chip("-2"), TagEdit.chip("deep")])
    let r1 = rt.apply(rows)
    eq(r1[1].tags, ["-2", "deep"], "retagged sets the tags")
    eq(r1[1].chips.map(\.text), ["-2", "#deep"], "…and the chips show at once")
    eq(r1[3].tags, [], "retagged leaves other entries alone")
    eq(rt.apply(r1), r1, "retagged is idempotent")
    var served = r1; served[1].tagChips = [TagChip(text: "-2", bg: "#2979ff", ink: "#ffffff"), TagChip(text: "#deep", bg: "#123456", ink: "#ffffff")]
    eq(rt.apply(served), served, "retagged keeps the server's chips once the tags match")
    eq(OptimisticEdit.retagged(id: "1", tags: [], chips: []).apply(r1)[1].chips, [], "removing the last tag clears the chips")
    check(rt.settlesOnLite, "a retag settles on lite")

    // started: the running row closes at `at`, a pending row runs.
    let sd = OptimisticEdit.started(pendingId: "pending-x", desc: "lunch", project: "xk87", at: "13:05", replacing: "2")
    let a1 = sd.apply(rows)
    eq(a1.count, rows.count + 1, "started appends one row")
    check(!a1[3].running && a1[3].end == "13:05", "previous timer closed at the new start")
    check(!a1[3].logged, "…but not logged")
    let p = a1.last!
    check(p.isPending && p.running && p.desc == "lunch" && p.project == "xk87" && p.start == "13:05", "pending row")
    eq(a1.filter(\.running).count, 1, "exactly one running row")
    eq(sd.apply(a1), a1, "started is idempotent over its own placeholder")
    // A payload fetched mid-write that predates the start: placeholder again.
    eq(sd.apply(rows), a1, "re-applied over a stale payload")
    // A payload that already holds the real entry: nothing added.
    let real = [div, entry("1", "email", "12:00", "12:40"), ev, entry("2", "coffee", "12:40", "13:05"),
                entry("3", "lunch", "13:05", "now", running: true)]
    eq(sd.apply(real), real, "no placeholder beside the real entry")
    let realRenamed = [div, entry("2", "coffee", "12:40", "13:05"), entry("3", "Lunch w/ LX", "13:05", "now", running: true)]
    eq(sd.apply(realRenamed), realRenamed, "another running entry is the real one whatever the server named it")
    // Retyped inside one minute: the replaced timer shares the minute; it is
    // told apart by id, so it still closes and the placeholder shows.
    let sameMinute = [entry("2", "lunhc", "13:05", "now", running: true)]
    let sm = sd.apply(sameMinute)
    check(sm.count == 2 && !sm[0].running && sm[1].isPending, "same-minute replaced timer still closes")
    // Started from idle (replacing ""): any running Toggl entry is the real one.
    let idle = OptimisticEdit.started(pendingId: "pending-i", desc: "lunch", project: "", at: "13:05", replacing: "")
    eq(idle.apply(rows), rows, "from idle, a running entry means it already landed")
    // An offline (local-) timer is never mistaken for the server's entry.
    let localRun = [entry("local-9", "⇡ nap", "12:50", "now", running: true)]
    check(sd.apply(localRun).last!.isPending, "a local timer does not count as the real entry")
    // A newer start replaces an older placeholder rather than stacking.
    let sd2 = OptimisticEdit.started(pendingId: "pending-y", desc: "walk", project: "", at: "13:07", replacing: "pending-x")
    let a2 = sd2.apply(a1)
    eq(a2.filter(\.isPending).map(\.id), ["pending-y"], "one placeholder at a time")
    // Nothing running before: just the placeholder.
    eq(sd.apply([div]).map(\.type), ["divider", "entry"], "start from idle")
    // Which typed commands may show a placeholder timer (mobile.py run_command).
    for t in ["coffee", "coffee @epcn", "新闻 @hcmc #-1", "read deck [30]", "-1g review", "0l"] {
        check(OptimisticEdit.isPlainStart(t), "plain start: \(t)")
    }
    for t in ["", "stop", "Stop", "/d cook @xk87", "cook @xk87 /d", "/s 3", "+15 @i9", "-10 0g", "read COD deck +10",
              "set 0n!X 5", "1400 coffee", "coffee 1400-1415 @epcn", "600-607 walk", "a, b", "睡觉，xk22", "a; b"] {
        check(!OptimisticEdit.isPlainStart(t), "not a plain start: \(t)")
    }
    // Rollback is dropping the edit: the server rows are untouched by apply.
    check(!rows[1].logged && rows[3].running && rows.count == 4, "apply never mutates its input")
}

// jm reads: a feed card is about 100 words; the rest opens on a tap (2026-12-17).
do {
    let word = { (n: Int) in (1...n).map { "w\($0)" }.joined(separator: " ") }
    eq(ReadsExcerpt.count("It raised $1.2 billion, don't ask — why."), 7, "words: $1.2 and don't are one each, a dash none")
    eq(ReadsExcerpt.count("股价下跌。"), 2.4, "CJK: 0.6 a character, punctuation free")
    // Within the slack: whole, no tap.
    let near = ReadsExcerpt.cut(word(115))
    check(!near.cut && near.text == word(115), "115 words are shown whole")
    // No sentence end: cut at the word, with an ellipsis.
    let long = ReadsExcerpt.cut(word(300))
    check(long.cut && long.text == word(100) + "…", "300 words cut to 100 + …")
    // A sentence closing in the last quarter ends the card, with no ellipsis.
    let s = ReadsExcerpt.cut(word(90) + ". " + word(200))
    check(s.cut && s.text == word(90) + ".", "ends at the sentence at word 90")
    // "$1.2 billion" is not a sentence end; an early full stop is too far back.
    let money = ReadsExcerpt.cut(word(20) + ". " + word(70) + " $1.2 billion " + word(200))
    check(money.cut && money.text.hasSuffix("…") && money.text.contains("$1.2 billion"), "no cut inside $1.2")
    // Chinese: about 165 characters, ending on 。 when one is near.
    let zh = String(repeating: "财新报道市场下跌。", count: 40)
    let z = ReadsExcerpt.cut(zh)
    // 20 sentences of 8 characters = 96 words; the 。 are free, so 180 in all.
    check(z.cut && z.text.hasSuffix("。") && z.text.count == 180, "CJK cut at 20 sentences: \(z.text.count)")
    // Line breaks before the cut survive; trailing ones do not.
    let para = ReadsExcerpt.cut(word(50) + "\n" + word(49) + "\n" + word(100))
    check(para.cut && para.text.contains("\n") && !para.text.hasSuffix("\n…"), "paragraph break kept")
    eq(ReadsExcerpt.cut("").text, "", "empty")
}

// Replay of an idempotent queue (janus, 2026-12-29 airplane mode): a stub
// server that does each client_id once, with scripted faults per attempt.
// "lost" = the write is done, then the answer never arrives (a timeout);
// "cut" = the connection drops before the server sees it; "502" = a gateway
// page; "500" = a crash page; "refuse" = the server's own ok:false.
final class FaultNet: URLProtocol {
    static var script: [String] = []            // one fault per request, then "ok"
    static var done: [String: String] = [:]     // client_id → desc, what the server holds
    static var created: [String] = []           // every entry the server made
    static var attempts: [(desc: String, cid: String)] = []
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        var data = request.httpBody
        if data == nil, let s = request.httpBodyStream {
            s.open(); var d = Data(); var buf = [UInt8](repeating: 0, count: 4096)
            while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; d.append(buf, count: n) }
            s.close(); data = d
        }
        let body = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        let desc = body["desc"] as? String ?? "", cid = body["client_id"] as? String ?? ""
        FaultNet.attempts.append((desc, cid))
        let fault = FaultNet.script.isEmpty ? "ok" : FaultNet.script.removeFirst()
        func fail(_ code: Int) { client?.urlProtocol(self, didFailWithError: NSError(domain: NSURLErrorDomain, code: code)) }
        func reply(_ status: Int, _ text: String) {
            let resp = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: text.data(using: .utf8)!)
            client?.urlProtocolDidFinishLoading(self)
        }
        func apply() { if cid.isEmpty || FaultNet.done[cid] == nil { FaultNet.created.append(desc); if !cid.isEmpty { FaultNet.done[cid] = desc } } }
        switch fault {
        case "cut": fail(NSURLErrorNetworkConnectionLost)
        case "lost": apply(); fail(NSURLErrorTimedOut)
        case "502": reply(502, "<html>Bad Gateway</html>")
        case "500": reply(500, "<html>Internal Server Error</html>")
        case "refuse": reply(200, #"{"ok":false,"error":"overlaps a logged entry"}"#)
        case "busy": reply(503, #"{"ok":false,"retry":true,"error":"still running, retry"}"#)
        default: apply(); reply(200, #"{"ok":true}"#)
        }
    }
    override func stopLoading() {}
}

do {
    let cfg = URLSessionConfiguration.ephemeral
    cfg.protocolClasses = [FaultNet.self]
    let api = Api(configuration: cfg)
    typealias Run = (sent: Int, rejected: [String], refs: [String])
    func flush(_ ob: Outbox) -> Run {
        let sema = DispatchSemaphore(value: 0)
        var r: Run = (0, [], [])
        Task { r = await ob.flush(api); sema.signal() }
        sema.wait()
        return r
    }
    func count(_ d: String) -> Int { FaultNet.created.filter { $0 == d }.count }
    let ob = Outbox("corecheck-idem", idempotent: true); ob.clear()
    for d in ["juice", "soda", "tea"] {
        ob.enqueue(url: "http://ix/api/fill", body: ["desc": d, "start": "02:00", "end": "02:15"], label: "fill \(d)")
    }
    // juice: done, answer lost. The item must stay, and nothing behind it goes.
    FaultNet.script = ["lost"]
    var r = flush(ob)
    eq(r.sent, 0, "answer lost: not counted as sent"); eq(ob.count, 3, "answer lost: the item is kept")
    check(r.rejected.isEmpty, "answer lost: not reported as refused")
    eq(count("juice"), 1, "the server did juice once")
    // Replay: juice again (same id → the server does nothing new), then soda
    // is cut before the server sees it: kept, tea not attempted.
    FaultNet.script = ["ok", "cut"]
    r = flush(ob)
    eq(r.sent, 1, "juice confirmed on replay"); eq(ob.count, 2, "connection cut: soda is kept")
    check(r.rejected.isEmpty, "connection cut: not reported as refused")
    eq(count("juice"), 1, "timeout then replay: still one juice")
    eq(count("soda"), 0, "soda has not landed yet")
    // A gateway page, then the server saying "still running": both keep it.
    FaultNet.script = ["502"]; r = flush(ob); eq(ob.count, 2, "502 page keeps the item")
    FaultNet.script = ["busy"]; r = flush(ob); eq(ob.count, 2, "retry:true keeps the item")
    check(r.rejected.isEmpty, "neither is a refusal")
    r = flush(ob)
    eq(r.sent, 2, "soda and tea land"); eq(ob.count, 0, "queue empty")
    eq([count("juice"), count("soda"), count("tea")], [1, 1, 1], "exactly one entry each, none lost")
    let ids = Dictionary(grouping: FaultNet.attempts, by: \.desc).mapValues { Set($0.map(\.cid)) }
    check(ids.values.allSatisfy { $0.count == 1 && !($0.first ?? "").isEmpty }, "every attempt of one write carries the same client_id")
    eq(FaultNet.attempts.filter { $0.desc == "juice" }.count, 2, "juice was sent twice")
    eq(FaultNet.attempts.filter { $0.desc == "soda" }.count, 4, "soda was sent four times")

    // The server's own refusal drops the item and reports it; the next goes on.
    ob.enqueue(url: "http://ix/api/fill", body: ["desc": "bad"], label: "fill bad")
    ob.enqueue(url: "http://ix/api/fill", body: ["desc": "good"], label: "fill good")
    FaultNet.script = ["refuse"]
    r = flush(ob)
    eq(r.rejected, ["fill bad: overlaps a logged entry"], "a JSON refusal is dropped and reported")
    eq(r.sent, 1, "the item behind it is sent"); eq(ob.count, 0, "queue empty after a refusal")
    // A crash page five times running: dropped then, so the queue is not held forever.
    ob.enqueue(url: "http://ix/api/fill", body: ["desc": "poison"], label: "fill poison")
    for i in 1..<Outbox.maxBlindTries {
        FaultNet.script = ["500"]; r = flush(ob)
        eq(ob.count, 1, "crash page \(i): kept"); check(r.rejected.isEmpty, "crash page \(i): not yet reported")
    }
    FaultNet.script = ["500"]; r = flush(ob)
    eq(ob.count, 0, "fifth crash page: dropped"); eq(r.rejected.count, 1, "and reported")
    // The direct attempt's id is the queued retry's id.
    let cid = UUID()
    ob.enqueue(url: "http://ix/api/fill", body: ["desc": "same"], label: "fill same", id: cid)
    FaultNet.script = []; _ = flush(ob)
    eq(FaultNet.attempts.last?.cid, cid.uuidString, "enqueue(id:) keeps the caller's client_id")
    ob.clear()

    // A queue that is not idempotent (dtd) keeps its old rule and sends no id.
    let old = Outbox("corecheck-plain"); old.clear()
    old.enqueue(url: "http://ix/api/done", body: ["desc": "plain"], label: "done plain")
    FaultNet.script = ["cut"]; r = flush(old)
    eq(old.count, 0, "plain queue: a cut connection still drops, as before")
    old.enqueue(url: "http://ix/api/done", body: ["desc": "plain2"], label: "done plain2")
    FaultNet.script = ["lost"]; r = flush(old); eq(old.count, 1, "plain queue: a timeout still keeps")
    FaultNet.script = []; r = flush(old)
    eq(FaultNet.attempts.last?.cid, "", "plain queue sends no client_id")
    old.clear()

    if case .unknown(_, let st) = Api.verdict(data: Data("<html>".utf8), status: 502) { eq(st, 502, "non-JSON → unknown") } else { check(false, "non-JSON → unknown") }
    if case .refused(let m) = Api.verdict(data: Data(#"{"ok":false,"error":"no"}"#.utf8), status: 400) { eq(m, "no", "ok:false → refused") } else { check(false, "ok:false → refused") }
    if case .unknown = Api.verdict(data: Data(#"{"ok":false,"retry":true,"error":"x"}"#.utf8), status: 503) {} else { check(false, "retry:true → unknown") }
    if case .ok = Api.verdict(data: Data(#"{"ok":true}"#.utf8), status: 200) {} else { check(false, "ok → ok") }
}

// An edit shows at once and a later offline stop carries it (2026-12-29).
do {
    var a = TimelineRow(type: "entry"); a.id = "201"; a.desc = "write memo"; a.project = "i9"; a.start = "15:00"; a.end = "now"; a.running = true
    var b = TimelineRow(type: "entry"); b.id = "102"; b.desc = "email"; b.start = "14:00"; b.end = "15:00"
    let e = OptimisticEdit.edited(id: "201", desc: "write memo v2", start: "1455", end: "", project: "m5x2", tags: nil, chips: [])
    let out = e.apply([b, a])
    eq(out[1].desc, "write memo v2", "edited: description"); eq(out[1].start, "14:55", "edited: start, colon restored")
    eq(out[1].project, "m5x2", "edited: project"); check(out[1].running, "edited: no end typed, still running")
    check(out[0] == b, "edited: other rows untouched"); check(e.apply(out) == out, "edited: applying twice changes nothing")
    let stop = OptimisticEdit.edited(id: "201", desc: "", start: "", end: "15:30", project: "", tags: nil, chips: []).apply(out)
    check(!stop[1].running && stop[1].end == "15:30" && stop[1].desc == "write memo v2", "edited: an end stops the running entry, blanks keep")
}

// When janus goes offline (2026-12-29): no usable internet alone is enough;
// over 80 mph it probes sooner and needs two good probes to come back.
do {
    let t0 = Date(timeIntervalSince1970: 1_800_000_000)
    var g = AirplaneGate()
    check(!g.offline, "starts online")
    check(g.probe(reachable: false, at: t0) && g.offline, "one failed probe, no speed at all: offline")
    eq(g.probeInterval(at: t0), 15, "offline, slow: look again in 15 s")
    check(g.probe(reachable: true, at: t0) && !g.offline, "slow: one good probe is enough to return")
    eq(g.probeInterval(at: t0), 20, "online, slow: probe every 20 s"); eq(g.probeTimeout(at: t0), 4, "4 s to answer")

    g.speed(40, at: t0)                                  // 89 mph, one fix
    check(!g.fast(at: t0), "one fast fix is not enough")
    g.speed(250, at: t0.addingTimeInterval(1))           // 559 mph
    check(g.fast(at: t0.addingTimeInterval(1)), "two fixes over 80 mph: fast")
    check(AirplaneGate.fastMps > 35.7 && AirplaneGate.fastMps < 35.8, "80 mph = 35.76 m/s")
    check(!g.offline, "speed with working internet is not offline")
    eq(g.probeInterval(at: t0.addingTimeInterval(2)), 10, "fast: probe every 10 s"); eq(g.probeTimeout(at: t0.addingTimeInterval(2)), 2, "fast: 2 s to answer")
    g.probe(reachable: false, at: t0.addingTimeInterval(10))
    check(g.offline, "fast + no internet: offline")
    eq(g.probeInterval(at: t0.addingTimeInterval(10)), 60, "fast and offline: look again once a minute")
    check(!g.probe(reachable: true, at: t0.addingTimeInterval(70)) && g.offline, "fast: one good probe does not end it")
    g.probe(reachable: false, at: t0.addingTimeInterval(130))
    g.probe(reachable: true, at: t0.addingTimeInterval(190))
    check(g.offline, "fast: good, bad, good is still offline")
    check(g.probe(reachable: true, at: t0.addingTimeInterval(250)) && !g.offline, "fast: two good probes in a row end it")
    g.speed(-1, at: t0.addingTimeInterval(300))
    check(g.fast(at: t0.addingTimeInterval(300)), "a fix with no speed changes nothing")
    check(!g.fast(at: t0.addingTimeInterval(1 + AirplaneGate.fastHold + 1)), "no fast fix for 15 min: no longer fast")
    g.speed(250, at: t0.addingTimeInterval(400)); g.speed(3, at: t0.addingTimeInterval(401))
    check(!g.fast(at: t0.addingTimeInterval(401)), "a slow fix ends fast at once")

    var f = AirplaneGate(); f.forced = true
    check(f.offline, "forced: offline"); f.probe(reachable: true, at: t0); check(f.offline, "forced: a good probe does not lift it")
    var p = AirplaneGate(); p.pathUp = false
    check(p.offline, "no iOS path: offline"); p.pathUp = true; check(!p.offline, "path back: online")
    check(AirplaneGate(unreachable: true).offline, "restored offline across a relaunch")
}

if failures == 0 { print("CoreCheck: all checks passed") } else { print("CoreCheck: \(failures) failure(s)"); exit(1) }
