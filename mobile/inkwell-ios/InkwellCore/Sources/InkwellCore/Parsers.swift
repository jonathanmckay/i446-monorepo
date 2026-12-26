import Foundation

public enum Parsers {
    public static func tasks(_ json: JSON) -> [DtdTask] {
        json.objects("tasks").map { t in
            let raw = t.string("raw")
            let title = t.string("title")
            return DtdTask(
                id: t.string("id"),
                raw: raw,
                title: title.trimmingCharacters(in: .whitespaces).isEmpty ? raw : title,
                est: DtdTask.resolveEst(serverEst: t.intOrNil("est"), raw: raw, domain: t.string("domain")),
                points: t.intOrNil("points"),
                color: t.string("color", "#e6e6e0"),
                domain: t.string("domain"),
                recurring: t.bool("recurring"),
                // The server sends the prompt LABEL ("CPAP quality (1-3)") or
                // null, never a Bool; t.bool read the label as NSString.boolValue
                // = false, so no card ever asked its value (2026-10-25: cpap).
                variablePrompt: !variableLabel(t).isEmpty || (t["variablePrompt"].raw as? Bool ?? false),
                scheduledTime: DtdTask.parseScheduled(t.string("scheduled")),
                agent: t.bool("agent"),
                running: t.bool("running"),
                form: t.string("form"),
                agentDone: t.bool("agentDone"),
                variableLabel: variableLabel(t),
                runningSince: Double(t.intOrNil("runningSince") ?? 0),
                prefillBaseSecs: t.intOrNil("prefillBaseSecs") ?? 0,
                groupParent: t.bool("groupParent"),
                groupChild: t.bool("groupChild"),
                parentId: t.string("parentId"),
                owner: t.string("owner"),
                ctx: t.string("ctx"),
                groupSize: t.intOrNil("groupSize") ?? 0,
                groupPts: t.intOrNil("groupPts"),
                groupMin: t.intOrNil("groupMin"),
                badge: t.string("badge"),
                link: t.string("link"),
                linkName: t.string("linkName"),
                lifted: t.bool("lifted"))
        }
    }

    private static func variableLabel(_ t: JSON) -> String {
        ((t["variablePrompt"].raw as? String) ?? "").trimmingCharacters(in: .whitespaces)
    }

    public static func summary(_ json: JSON) -> DtdSummary {
        let s = json.has("summary") ? json["summary"] : json
        return DtdSummary(points: s.int("points"), done: s.int("done"))
    }

    public static func focus(_ json: JSON) -> DtdFocus {
        guard json.has("focus") else { return DtdFocus() }
        let f = json["focus"]
        return DtdFocus(domain: f.string("domain"),
                        until: Date(timeIntervalSince1970: Double(f.int("until"))),
                        hidden: f.int("hidden"))
    }

    public static func delayOptions(_ json: JSON) -> DelayOptions {
        let blocks = json.objects("blocks").map { DelayOptions.Block(glyph: $0.string("glyph"), hour: $0.int("hour")) }
        let minutes = (json["minutes"].array ?? []).compactMap { ($0 as? NSNumber)?.intValue }
        return DelayOptions(blocks: blocks, minutes: minutes)
    }

    public static func timeline(_ json: JSON) -> Timeline {
        let rows = json.objects("rows").map { r -> TimelineRow in
            var row = TimelineRow(type: r.string("type"))
            // Dividers read as the CLI's "卯:00" (the server sends the block name).
            let block = r.string("block")
            row.label = block.isEmpty ? r.string("label") : block + ":00"
            // Divider 分 / -1₦ (2026-11-12): absent on the lite pass → nil.
            row.blockPts = r.intOrNil("pts")
            row.blockLedgerPts = r.intOrNil("lpts")
            row.blockN1 = r.intOrNil("n1")
            row.start = r.string("start")
            row.end = r.string("end")
            row.minutes = r.int("minutes")
            row.id = r.string("id")           // Toggl ids arrive as JSON numbers → same digits as a string
            row.desc = r.string("desc")
            row.project = r.string("project")
            row.color = r.string("color")
            row.tags = r.strings("tags")
            row.tagChips = r.objects("tag_chips").map {
                TagChip(text: $0.string("text"), bg: $0.string("bg"), ink: $0.string("ink"))
            }
            row.running = r.bool("running")
            row.logged = r.bool("logged")
            row.points = r.intOrNil("points")
            row.previewPoints = r.intOrNil("preview_points")
            row.loggedPoints = r.intOrNil("logged_points")
            row.title = r.string("title")
            row.isPast = r.bool("is_past")
            row.started = r.bool("started")
            row.startIso = r.string("start_iso")
            row.endIso = r.string("end_iso")
            row.rawTitle = r.string("raw_title")
            row.eventId = r.string("event_id")
            row.calendarId = r.string("calendar_id")
            return row
        }
        let habits = ["line1", "line2"].map { key in
            json["habits"].objects(key).map { HabitChip(text: $0.string("text"), bg: $0.string("bg")) }
        }.filter { !$0.isEmpty }
        return Timeline(rows: rows, trackedMin: json.int("tracked_min"), points: json.intOrNil("points"),
                        date: json.string("date"),
                        isToday: json.has("is_today") ? json.bool("is_today") : true,
                        habits: habits,
                        // Optional string: an older server has no summary (2026-11-12).
                        habitSummary: json["habits"].string("summary").trimmingCharacters(in: .whitespaces),
                        isLite: json.bool("lite"))
    }

    public static func projectCodes(_ json: JSON) -> [String] { json.strings("codes") }

    /// A log response's `credits` → "+12 hcb · +5 0g" (2026-10-26: "a toast
    /// saying what points went where"); nil when the server listed none.
    public static func creditsSummary(_ json: JSON) -> String? {
        let parts = json.objects("credits").compactMap { c -> String? in
            let col = c.string("col")
            guard !col.isEmpty, let p = c.intOrNil("points") else { return nil }
            return (p >= 0 ? "+\(p)" : "\(p)") + " " + col
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// GET /api/form → the card's form, or nil when it has none ({form: null}).
    public static func form(_ json: JSON) -> DtdForm? {
        let name = json.string("form")
        guard !name.isEmpty else { return nil }
        let fields = json.objects("fields").map { f in
            DtdForm.Field(key: f.string("key"), label: f.string("label", f.string("key")),
                          type: f.string("type", "text"), options: f.strings("options"),
                          min: f.intOrNil("min"), max: f.intOrNil("max"),
                          value: f.string("value"), help: f.string("help"))
        }
        let cond = (json["closesIf"].raw as? [String: Any] ?? [:]).mapValues { JSON($0).string }
        return DtdForm(name: name, title: json.string("title", name), fields: fields,
                       keepsCard: json.bool("keepsCard"), closesIf: cond)
    }
}
