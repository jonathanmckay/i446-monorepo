import Foundation

/// Request bodies, byte-for-byte what the web pages (and the Android client) send.
public enum Bodies {
    /// /api/done. A variable habit's typed value rides in the content, exactly
    /// as the web's submitVal does (title + " " + value); blank = skip.
    public static func done(_ t: DtdTask, value: String? = nil) -> [String: Any] {
        let v = (value ?? "").filter { $0.isNumber }
        let content = v.isEmpty ? t.raw : "\(t.title) \(v)"
        return ["id": t.id, "content": content]
    }
    /// The id lets the server log the start in the started tier terminal dtd
    /// shares (tools/did/dtd_started.py, 2026-12-05).
    public static func start(_ t: DtdTask) -> [String: Any] { ["content": t.raw, "id": t.id] }
    public static func byId(_ t: DtdTask) -> [String: Any] { ["id": t.id] }
    /// /api/delete (2026-12-08): deletes the Todoist task outright.
    public static func deleteTask(_ t: DtdTask) -> [String: Any] { ["id": t.id] }
    public static func delayHour(_ t: DtdTask, hour: Int) -> [String: Any] { ["id": t.id, "hour": hour] }
    /// days 0 = next occurrence (recurring) / one day (one-off), N = N days out.
    public static func delayDays(_ t: DtdTask, days: Int) -> [String: Any] { ["id": t.id, "days": days] }
    public static func delayMinutes(_ t: DtdTask, minutes: Int) -> [String: Any] { ["id": t.id, "minutes": minutes] }
    public static func add(_ content: String) -> [String: Any] { ["content": content] }

    public static func log(_ r: TimelineRow) -> [String: Any] {
        ["id": r.id, "desc": r.desc, "minutes": r.minutes, "project": r.project, "tags": r.tags]
    }
    public static func doneCurrent(_ r: TimelineRow) -> [String: Any] {
        ["id": r.id, "desc": r.desc, "project": r.project]
    }
    /// /api/convert-event. The raw title, not the displayed one: since 2026-11-12
    /// `title` may be the server's Haiku short, and the Toggl description, the
    /// "already tracked" match and the speedy-meeting credit all key on the raw.
    public static func convertEvent(_ r: TimelineRow) -> [String: Any] {
        ["title": r.rawTitle.isEmpty ? r.title : r.rawTitle, "start_iso": r.startIso, "end_iso": r.endIso,
         "code": r.project, "is_past": r.isPast]
    }
    /// `project` is optional: the server also honours a trailing `@code` in
    /// the description, exactly like /tg.
    public static func fill(desc: String, start: String, end: String, project: String = "") -> [String: Any] {
        var b: [String: Any] = ["desc": desc, "start": start, "end": end]
        if !project.isEmpty { b["project"] = project }
        return b
    }
    /// /api/kid-tag, the answer to the 中文 "which kid?" alert (2026-12-29):
    /// a kid code tags the entry; nil is "not now" and the server writes its
    /// new-notes warning.
    public static func kidTag(id: String, kid: String?) -> [String: Any] {
        if let kid { return ["id": id, "kid": kid] }
        return ["id": id, "dismiss": true]
    }
    /// `tags` nil = the key is left out and the server keeps the entry's tags
    /// (mobile.py edit_entry: `"tags" in b`); a list, even an empty one, is
    /// the full new set, so [] clears them (2026-12-29, the edit sheet's
    /// tags section).
    public static func edit(id: String, desc: String, start: String, end: String, project: String,
                            tags: [String]? = nil) -> [String: Any] {
        var b: [String: Any] = ["id": id, "desc": desc, "start": start, "end": end, "project": project]
        if let tags { b["tags"] = tags }
        return b
    }
    public static func split(id: String, mode: String) -> [String: Any] { ["id": id, "mode": mode] }
    /// /api/delete-event. `hide_only: true` (2026-11-12: JM "swipe left should
    /// hide from janis only"): the server never touches Google Calendar for
    /// this request, it only hides the event from janus — Google-hosted or
    /// Outlook alike. The ids still ride along so the server can key the hide.
    public static func deleteEvent(_ r: TimelineRow) -> [String: Any] {
        ["title": r.rawTitle.isEmpty ? r.title : r.rawTitle, "start_iso": r.startIso, "end_iso": r.endIso,
         "event_id": r.eventId, "calendar_id": r.calendarId, "hide_only": true]
    }
}
