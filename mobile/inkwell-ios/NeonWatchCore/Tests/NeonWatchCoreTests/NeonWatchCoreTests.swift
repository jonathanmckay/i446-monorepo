import Foundation
import Testing
@testable import NeonWatchCore

let cal = NeonConfig.calendar
func la(_ s: String) -> Date {   // "2026-12-07 10:35"
    let f = DateFormatter()
    f.calendar = cal; f.timeZone = NeonConfig.zone; f.dateFormat = "yyyy-MM-dd HH:mm"
    return f.date(from: s)!
}
func status(_ block: String?, done: [String], at: Date, badge: String = "") -> Neg1nStatus {
    let all = NeonConfig.rituals.map(\.tag)
    return Neg1nStatus(block: block, done: done, notDone: all.filter { !done.contains($0) }, updatedAt: at, ibxBadge: badge)
}

@Suite struct Parsing {
    @Test func statusBody() throws {
        let body = #"{"block":"午","done":["سمش"],"not_done":["-1g","-1ibx","-1t","-1l"],"ibx_badge":"e5:1 s5:0","labels":{}}"#
        let s = try StatusParser.status(from: Data(body.utf8), at: la("2026-12-07 10:35"))
        #expect(s.block == "午")
        #expect(s.done == ["سمش"])
        #expect(s.notDone.count == 4)
        #expect(s.ibxBadge == "e5:1 s5:0")
    }
    @Test func outsideBlocksIsNotAnError() throws {
        let s = try StatusParser.status(from: Data(#"{"block":null,"done":[],"not_done":["-1g"]}"#.utf8), at: Date())
        #expect(s.block == nil)
    }
    @Test func serverErrorIsAFailedFetch() {
        #expect(throws: StatusParseError.server("can't read build-order.md: x")) {
            try StatusParser.status(from: Data(#"{"error":"can't read build-order.md: x"}"#.utf8), at: Date())
        }
        #expect(throws: StatusParseError.notJSON) { try StatusParser.status(from: Data("<html>".utf8), at: Date()) }
    }
    @Test func snapshotWithNullsAndNegatives() throws {
        let body = #"{"neg1n":{"block":"未","done":[],"not_done":[]},"day_points":{"date":"2026-12-07","points":940,"max":1440},"hcb":{"calories":null,"hcbp_hcbc":-894,"goal":131},"hcmp":{"prayers":3,"hcmp_minutes":57}}"#
        let s = try StatusParser.snapshot(from: Data(body.utf8), at: Date())
        #expect(s.numbers.points == 940)
        #expect(s.numbers.calories == nil)
        #expect(s.numbers.hcbpHcbc == -894)
        #expect(s.numbers.prayers == 3)
        #expect(s.status.block == "未")
    }
    @Test func snapshotWithErrorStatusFails() {
        #expect(throws: StatusParseError.server("boom")) {
            try StatusParser.snapshot(from: Data(#"{"neg1n":{"error":"boom"},"day_points":{}}"#.utf8), at: Date())
        }
    }
}

@Suite struct Labels {
    @Test func ibxRowCarriesBadge() {
        #expect(RitualLabels.rowLabel(tag: "-1ibx", label: "😈 -1ibx", ibxBadge: " e5:1 e个:1 s5:0 ") == "😈 -1ibx\ne5:1 e个:1 s5:0")
        #expect(RitualLabels.rowLabel(tag: "-1ibx", label: "😈 -1ibx", ibxBadge: "  ") == "😈 -1ibx")
        #expect(RitualLabels.rowLabel(tag: "-1g", label: "😈 -1g", ibxBadge: "e5:1") == "😈 -1g")
    }
    @Test func rowsInBarOrder() {
        let s = status("午", done: ["-1g"], at: Date(), badge: "e5:2")
        #expect(RitualLabels.rows(for: s).map(\.tag) == ["سمش", "-1ibx", "-1t", "-1l"])
        #expect(RitualLabels.rows(for: s)[1].text == "😈 -1ibx\ne5:2")
    }
}

@Suite struct Nudge {
    @Test func slots() {
        #expect(NudgeLogic.slotAt(la("2026-12-07 10:35"))?.block == "午")
        #expect(NudgeLogic.slotAt(la("2026-12-07 10:35"))?.start == la("2026-12-07 10:00"))
        #expect(NudgeLogic.slotAt(la("2026-12-07 03:59")) == nil)
        #expect(NudgeLogic.slotAt(la("2026-12-07 21:59"))?.block == "亥")
        #expect(NudgeLogic.slotAt(la("2026-12-07 22:00")) == nil)
    }
    @Test func cadenceIsEveryTwentyMinutes() {
        #expect(NudgeLogic.intervalMinutes == 20)
        #expect(NudgeLogic.offsets == [0, 20, 40, 60, 80, 100])
    }
    @Test func decide() {
        let now = la("2026-12-07 10:45")
        #expect(NudgeLogic.decide(la("2026-12-07 03:59"), status("午", done: [], at: la("2026-12-07 03:58"))) == .notDue)
        #expect(NudgeLogic.decide(la("2026-12-07 10:15"), status("午", done: [], at: la("2026-12-07 10:14")))
                == .nudge(block: "午", missing: ["سمش", "-1g"]))
        #expect(NudgeLogic.decide(now, status("午", done: ["سمش"], at: la("2026-12-07 10:40")))
                == .nudge(block: "午", missing: ["-1g"]))
        #expect(NudgeLogic.decide(now, status("午", done: [], at: la("2026-12-07 10:20"))) == .stale)
        #expect(NudgeLogic.decide(now, status("巳", done: [], at: la("2026-12-07 10:44"))) == .stale)
        // Yesterday's 午 is not today's.
        #expect(NudgeLogic.decide(now, status("午", done: NeonConfig.rituals.map(\.tag), at: la("2026-12-06 10:44"))) == .stale)
        // All done is all done even when old.
        #expect(NudgeLogic.decide(la("2026-12-07 11:50"), status("午", done: NeonConfig.rituals.map(\.tag), at: la("2026-12-07 10:10"))) == .allDone)
    }
    @Test func planUsesFreshnessAtFireTime() {
        let now = la("2026-12-07 10:05")
        let p = NudgeLogic.plan(now: now, status: status("午", done: ["سمش", "-1ibx"], at: now))
        #expect(p.first?.fire == la("2026-12-07 10:20"))
        #expect(p[0].title == "-1n 午 · 1 left at 20m")
        #expect(p[0].body.hasPrefix("😈 -1g (as of"))
        // 10:40 is 35 min after the read: no longer known.
        #expect(p[1].title == "-1n 午 · status unknown at 40m")
        #expect(p.count == NudgeLogic.maxPending || p.allSatisfy { $0.fire > now })
        #expect(Set(p.map(\.id)).count == p.count)
    }
    @Test func planSkipsAllDoneBlockAndCoversTomorrow() {
        let now = la("2026-12-07 10:05")
        let p = NudgeLogic.plan(now: now, status: status("午", done: NeonConfig.rituals.map(\.tag), at: now))
        #expect(p.first?.fire == la("2026-12-07 12:00"))
        #expect(p.contains { $0.fire == la("2026-12-08 04:00") })
        #expect(!p.contains { $0.fire >= la("2026-12-07 22:00") && $0.fire < la("2026-12-08 04:00") })
        #expect(p.count <= NudgeLogic.maxPending)
    }
    @Test func lateNightPlansTomorrow() {
        let p = NudgeLogic.plan(now: la("2026-12-07 23:00"), status: .empty)
        #expect(p.first?.fire == la("2026-12-08 04:00"))
        #expect(p.count == 9 * 6)
    }
    // 2026-12-11: the top of the block nudges too, whatever the status says.
    @Test func topOfBlockNamesWristRituals() {
        let now = la("2026-12-07 09:50")
        let p = NudgeLogic.plan(now: now, status: status("巳", done: NeonConfig.rituals.map(\.tag), at: now))
        let top = p.first { $0.fire == la("2026-12-07 10:00") }
        #expect(top?.title == "-1n 午 · 2 left at 0m")
        #expect(top?.body == "😈 سمش · 😈 -1g")
    }
    // 2026-12-26: the nudge counts only what the wrist can finish.
    @Test func wristRitualsDoneSilencesTheBlock() {
        let now = la("2026-12-07 10:05")
        let p = NudgeLogic.plan(now: now, status: status("午", done: ["سمش", "-1g"], at: now))
        #expect(p.first?.fire == la("2026-12-07 12:00"))
        #expect(NudgeLogic.decide(la("2026-12-07 11:50"), status("午", done: ["سمش", "-1g"], at: now)) == .allDone)
        #expect(NudgeLogic.missing(status("午", done: ["سمش", "-1g"], at: now)) == ["-1ibx", "-1t", "-1l"])
    }
    // 2026-12-26: "that number of minutes replaces the 20m heartbeat for that block".
    @Test func delayReplacesTheHeartbeatForItsBlockOnly() {
        let now = la("2026-12-07 10:25")
        let slot = NudgeLogic.slotAt(now)!
        let d = NudgeLogic.Delay(blockStart: slot.start, anchor: now, minutes: 45)
        #expect(NudgeLogic.fireTimes(slot, delay: d) == [la("2026-12-07 11:10"), la("2026-12-07 11:55")])
        let p = NudgeLogic.plan(now: now, status: status("午", done: [], at: now), delay: d)
        #expect(Array(p.prefix(4).map(\.fire)) == [
            la("2026-12-07 11:10"), la("2026-12-07 11:55"), la("2026-12-07 12:00"), la("2026-12-07 12:20"),
        ])
        #expect(p[0].id == NudgeLogic.noteID(slot, minute: 70))
        #expect(Set(p.map(\.id)).count == p.count)
        // The next block is back on the grid, and so is a later re-plan in it.
        let next = NudgeLogic.slotAt(la("2026-12-07 12:05"))!
        #expect(NudgeLogic.fireTimes(next, delay: d) == next.nudgeTimes)
        #expect(NudgeLogic.delay(d, for: next) == nil)
    }
    @Test func restOfBlockDelayLeavesTheBlockQuiet() {
        let now = la("2026-12-07 10:01")
        let slot = NudgeLogic.slotAt(now)!
        let d = NudgeLogic.Delay(blockStart: slot.start, anchor: now, minutes: NudgeLogic.restOfBlockMinutes)
        #expect(NudgeLogic.fireTimes(slot, delay: d).isEmpty)
        #expect(NudgeLogic.plan(now: now, status: status("午", done: [], at: now), delay: d).first?.fire == la("2026-12-07 12:00"))
        #expect(NudgeLogic.clampDelay(3) == 5)
        #expect(NudgeLogic.clampDelay(500) == 120)
    }
    // A delayed nudge is reworded from fresh data like a grid one: the refresh
    // is asked for 5 min before ITS time, not before the grid's.
    @Test func refreshFollowsTheDelay() {
        let now = la("2026-12-07 10:25")
        let d = NudgeLogic.Delay(blockStart: la("2026-12-07 10:00"), anchor: now, minutes: 45)
        #expect(NudgeLogic.nextRefresh(after: now) == la("2026-12-07 10:35"))
        #expect(NudgeLogic.nextRefresh(after: now, delay: d) == la("2026-12-07 11:05"))
    }
    @Test func delayRoundTripsThroughTheStore() {
        let store = SharedStore(defaults: UserDefaults(suiteName: "neon-test-\(UUID().uuidString)")!)
        let now = la("2026-12-07 10:25")
        let d = NudgeLogic.Delay(blockStart: la("2026-12-07 10:00"), anchor: now, minutes: 30)
        store.nudgeDelay = d
        #expect(store.activeDelay(at: now) == d)
        #expect(store.activeDelay(at: la("2026-12-07 12:01")) == nil)
        #expect(store.activeDelay(at: la("2026-12-07 23:00")) == nil)
    }
    @Test func reportedMorningTicksArePlannedEvenWithoutFreshStatus() {
        let now = la("2026-12-11 09:59")
        for cached in [Neg1nStatus.empty, status("巳", done: NeonConfig.rituals.map(\.tag), at: now)] {
            let plan = NudgeLogic.plan(now: now, status: cached)
            #expect(Array(plan.prefix(3).map(\.fire)) == [
                la("2026-12-11 10:00"), la("2026-12-11 10:20"), la("2026-12-11 10:40"),
            ])
        }
    }
    @Test func noteIdRoundTrip() {
        let slot = NudgeLogic.slotAt(la("2026-12-07 10:35"))!
        let id = NudgeLogic.noteID(slot, minute: 40)
        #expect(NudgeLogic.slotStart(ofNoteID: id) == slot.start)
        #expect(NudgeLogic.slotStart(ofNoteID: "other") == nil)
    }
    @Test func deliveredCleanup() {
        let now = la("2026-12-07 10:50")
        let cur = NudgeLogic.noteID(NudgeLogic.slotAt(now)!, minute: 20)
        let old = NudgeLogic.noteID(NudgeLogic.slotAt(la("2026-12-07 08:30"))!, minute: 100)
        #expect(NudgeLogic.deliveredToRemove(ids: [cur, old, "x"], now: now, status: status("午", done: [], at: now)) == [old])
        #expect(NudgeLogic.deliveredToRemove(ids: [cur, old], now: now,
                                             status: status("午", done: NeonConfig.rituals.map(\.tag), at: now)) == [cur, old])
    }
    @Test func nextRefresh() {
        #expect(NudgeLogic.nextRefresh(after: la("2026-12-07 10:05")) == la("2026-12-07 10:15"))
        #expect(NudgeLogic.nextRefresh(after: la("2026-12-07 10:12")) == la("2026-12-07 10:35"))
        #expect(NudgeLogic.nextRefresh(after: la("2026-12-07 21:50")) == la("2026-12-08 03:55"))
    }
}

@Suite struct Prayer {
    let c = Calendar.current
    @Test func numpadTakesTwoDigits() {   // 2026-12-26: "only allows 1 digit numbers"
        #expect(PrayerCount.numpad("", 1) == "1")
        #expect(PrayerCount.numpad("1", 2) == "12")
        #expect(PrayerCount.numpadFull("12"))
        #expect(!PrayerCount.numpadFull("7"))
        #expect(PrayerCount.numpad("12", 3) == "3")      // a third digit starts afresh
        #expect(PrayerCount.numpad("6", 0) == "0")       // 60 > setMax: start afresh
        #expect(PrayerCount.numpad("0", 5) == "5")       // leading zero drops
        #expect(PrayerCount.numpad("5", 0) == "50")      // setMax itself is allowed
    }
    @Test func numpadShowsTypedDigitWithCursor() {   // 2026-12-26: "still shows single digit numpad"
        #expect(PrayerCount.numpadShown("", current: "7") == "7")
        #expect(PrayerCount.numpadShown("1", current: "7") == "1_")
        #expect(PrayerCount.numpadShown("12", current: "7") == "12")
    }
    @Test func tapsAndSettle() {
        let t: Int64 = la("2026-12-07 10:00").ms
        let o = PrayerCount.afterTap(3, t - 60_000, nil, t, c)
        #expect(o.count == 4)
        // A fetch inside the settle window that missed the write: keep the higher.
        #expect(PrayerCount.shown(3, t + 10_000, o, t + 20_000, c) == 4)
        // A settled fetch is authoritative, even lower.
        #expect(PrayerCount.shown(3, t + PrayerCount.settleMs + 1, o, t + 200_000, c) == 3)
    }
    @Test func setIsExact() {
        let t: Int64 = la("2026-12-07 10:00").ms
        let o = PrayerCount.afterSet(2, t)
        #expect(PrayerCount.shown(5, t - 1000, o, t + 1000, c) == 2)
        #expect(PrayerCount.afterTap(5, t - 1000, o, t + 2000, c) == PrayerCount.Optimistic(count: 3, tapAtMs: t + 2000, exact: true))
        #expect(PrayerCount.afterSet(99, t).count == 50)
        #expect(PrayerCount.setTag(7, 123) == "ص:123=7")
        #expect(PrayerCount.tapTag(123) == "ص:123")
    }
    @Test func yesterdaysCountIsNotTodays() {
        let t: Int64 = la("2026-12-07 10:00").ms
        let y: Int64 = la("2026-12-06 20:00").ms
        #expect(PrayerCount.afterTap(5, y, nil, t, c).count == 1)
    }
    @Test func stepAndDebounce() {
        #expect(PrayerCount.step(0, -1) == 0)
        #expect(PrayerCount.step(50, 1) == 50)
        #expect(PrayerCount.debounced(lastTapAt: 1000, now: 5999))
        #expect(!PrayerCount.debounced(lastTapAt: 1000, now: 6000))
    }
}

@Suite struct Overlay {
    @Test func completionBelongsOnlyToTheCurrentBlock() {
        let now = la("2026-12-11 10:30")
        let all = NeonConfig.rituals.map(\.tag)
        func view(_ done: [String], fetchedAt: Date = now, shownAt: Date = now) -> NeonView {
            NeonView.make(snapshot: WatchSnapshot(status: status("午", done: done, at: fetchedAt), numbers: .empty),
                          pending: PendingCompletions(), prayerOpt: nil, lastError: nil, now: shownAt)
        }
        #expect(view(all).isComplete)
        #expect(view(all, shownAt: la("2026-12-11 11:59")).isComplete)
        #expect(!view(Array(all.dropLast())).isComplete)
        #expect(!view(all, shownAt: la("2026-12-11 12:00")).isComplete)
        #expect(!view(all, fetchedAt: la("2026-12-10 10:30")).isComplete)
        #expect(!view(all, shownAt: la("2026-12-11 23:00")).isComplete)
    }

    @Test func swipeShowsDoneUntilConfirmedOrExpired() {
        let now = la("2026-12-07 10:30")
        let s = status("午", done: [], at: now)
        var p = PendingCompletions()
        p.markCompleted("-1g", block: "午", at: now)
        let applied = p.apply(to: s, now: now.addingTimeInterval(60))
        #expect(applied.doneSet.contains("-1g"))
        #expect(!applied.notDone.contains("-1g"))
        #expect(!p.apply(to: s, now: now.addingTimeInterval(PendingCompletions.defaultTTL + 1)).doneSet.contains("-1g"))
        #expect(!p.apply(to: status("未", done: [], at: now), now: now).doneSet.contains("-1g"))
    }
    @Test func oneRightwardSwipeCompletesARow() {
        // Dragged past the commit distance and let go: done, no tap.
        #expect(SwipeComplete.completes(dx: 60, dy: 4, predictedDx: 60))
        #expect(SwipeComplete.armed(dx: 60, dy: 4))
        // A short nudge is not a swipe; a short flick is.
        #expect(!SwipeComplete.completes(dx: 30, dy: 0, predictedDx: 40))
        #expect(!SwipeComplete.armed(dx: 30, dy: 0))
        #expect(SwipeComplete.completes(dx: 30, dy: 0, predictedDx: 150))
        #expect(!SwipeComplete.completes(dx: 10, dy: 0, predictedDx: 150))
        // Scrolling the list (vertical, or diagonal) never completes or slides a row.
        #expect(!SwipeComplete.completes(dx: 60, dy: 80, predictedDx: 200))
        #expect(!SwipeComplete.completes(dx: 60, dy: -40, predictedDx: 200))
        #expect(SwipeComplete.offset(dx: 20, dy: 60) == 0)
        // Leftward does nothing.
        #expect(!SwipeComplete.completes(dx: -90, dy: 0, predictedDx: -200))
        #expect(SwipeComplete.offset(dx: -30, dy: 0) == 0)
        #expect(SwipeComplete.offset(dx: 30, dy: 5) == 30)
        // A full swipe completes before the finger lifts; a committed one waits for it.
        #expect(SwipeComplete.full(dx: 100, dy: 10))
        #expect(!SwipeComplete.full(dx: 60, dy: 4))
        #expect(!SwipeComplete.full(dx: 100, dy: 90))
    }
    @Test func viewUsesOverlayAndFlagsStale() {
        let now = la("2026-12-07 10:30")
        let store = SharedStore(defaults: UserDefaults(suiteName: "neonwatch-test-\(UUID())")!)
        store.save(WatchSnapshot(status: status("午", done: ["سمش"], at: now), numbers: DayNumbers(points: 900, prayers: 2, updatedAt: now)))
        store.markCompleted("-1g", at: now)
        let v = store.view(at: now.addingTimeInterval(60), calendar: cal)
        #expect(v.doneCount == 2)
        #expect(!v.stale)
        #expect(v.neg1nShort == "午 2/5")
        #expect(v.pointsText == "900")
        #expect(!v.numbersStale)
        #expect(store.view(at: now.addingTimeInterval(30 * 60), calendar: cal).numbersStale)
        let later = store.view(at: now.addingTimeInterval(25 * 60), calendar: cal)
        #expect(later.stale)
        #expect(later.neg1nShort == "午 ?/5")
        // Next block: nothing done yet, and stale until a fetch lands.
        let next = store.view(at: la("2026-12-07 12:05"), calendar: cal)
        #expect(next.block == "未")
        #expect(next.doneCount == 0)
        #expect(next.stale)
    }
    @Test func hcbTextIsNegativeSafe() {
        let now = Date()
        let v = NeonView.make(snapshot: WatchSnapshot(status: .empty, numbers: DayNumbers(calories: 1530, hcbpHcbc: -894, updatedAt: now)),
                              pending: PendingCompletions(), prayerOpt: nil, lastError: nil, now: now)
        #expect(v.hcbText == "1530kcal · -894/131")
        #expect(v.hcbScoreText == "-894")
    }
}

@Suite struct Api {
    @Test func requestCarriesBearer() {
        let api = DirectApi(token: "tok")
        let r = api.request("GET", "/api/watch", body: nil, timeout: 5)
        #expect(r.url?.absoluteString == "https://ix.tail9c51d5.ts.net:8443/neg1n/api/watch")
        #expect(r.value(forHTTPHeaderField: "Authorization") == "Bearer tok")
        #expect(!DirectApi(token: "").enabled)
    }
}

/// 2026-12-29: the -1t / -1l mics describe the last two hours, the -1g mic
/// sets the block's goals; Ix's line is the confirmation.
@Suite struct Voice {
    @Test func eachMicKnowsWhatItIsFor() {
        #expect(VoiceInput.kind(forRitual: "-1t") == .describe)
        #expect(VoiceInput.kind(forRitual: "-1l") == .describe)
        #expect(VoiceInput.kind(forRitual: "-1g") == .goal)
        #expect(VoiceInput.kind(forRitual: "-1ibx") == nil)
        #expect(VoiceInput.kind(forRitual: "سمش") == nil)
    }
    @Test func aDoneRitualLeavesItsMicAtTheFootOfTheList() {
        #expect(VoiceInput.footKinds(notDone: ["سمش", "-1g", "-1ibx", "-1t", "-1l"]) == [])
        #expect(VoiceInput.footKinds(notDone: ["سمش", "-1ibx", "-1t"]) == [.goal])
        #expect(VoiceInput.footKinds(notDone: ["-1g", "-1l"]) == [])
        #expect(VoiceInput.footKinds(notDone: ["-1g"]) == [.describe])
        #expect(VoiceInput.footKinds(notDone: []) == [.describe, .goal])
    }
    @Test func emptyOrBlankTextIsNotSent() {
        #expect(VoiceInput.clean("  \n ") == nil)
        #expect(VoiceInput.clean("") == nil)
        #expect(VoiceInput.clean("  reorg draft \n then  lunch ") == "reorg draft then lunch")
    }
    @Test func theToastIsIxsLineWhenItAnswered() {
        let logged = DirectApi.Reply(outcome: .ok, line: "logged 2: reorg draft 60m, lunch 15m", status: 200)
        #expect(VoiceInput.toast(.describe, text: "x", reply: logged) == "logged 2: reorg draft 60m, lunch 15m")
        let saved = DirectApi.Reply(outcome: .ok, line: "saved for -1t: names a clock time", status: 200)
        #expect(VoiceInput.toast(.describe, text: "x", reply: saved) == "saved for -1t: names a clock time")
        #expect(VoiceInput.toast(.goal, text: "x", reply: .init(outcome: .failed, line: "outside the 04:00-22:00 block window", status: 400))
                == "outside the 04:00-22:00 block window")
        #expect(VoiceInput.toast(.goal, text: "ship it", reply: .init(outcome: .ok, status: 200)) == "goal: ship it")
    }
    @Test func noAnswerReadsLikeEveryOtherFailedWrite() {
        #expect(VoiceInput.toast(.describe, text: "x", reply: .init(outcome: .failed)) == "Ix unreachable")
        #expect(VoiceInput.toast(.goal, text: "x", reply: .init(outcome: .failed)) == "Ix unreachable")
        #expect(VoiceInput.toast(.describe, text: "x", reply: .init(outcome: .unknown)) == "no answer: check -1t")
        #expect(VoiceInput.toast(.goal, text: "x", reply: .init(outcome: .unknown)) == "goal: no answer")
        #expect(VoiceInput.toast(.describe, text: "x", reply: .init(outcome: .failed, status: 502)) == "Ix refused (502)")
    }
    @Test func undeliveredTextIsKeptAndARefusalIsNot() {
        #expect(VoiceInput.keepsForRetry(.init(outcome: .failed)))                  // unreachable
        #expect(VoiceInput.keepsForRetry(.init(outcome: .unknown)))                 // timed out: may have landed
        #expect(VoiceInput.keepsForRetry(.init(outcome: .failed, status: 502)))
        #expect(!VoiceInput.keepsForRetry(.init(outcome: .failed, line: "empty description", status: 400)))
        #expect(!VoiceInput.keepsForRetry(.init(outcome: .ok, line: "logged 1: x 5m", status: 200)))
    }
    @Test func aRetryCarriesTheSameNonce() {
        let n = VoiceInput.nonce(at: la("2026-12-29 12:05"))
        let u = VoiceInput.Unsent(kind: .describe, text: "worked on the reorg draft for about an hour", nonce: n)
        #expect(u.nonce == n && n == String(Int64(la("2026-12-29 12:05").timeIntervalSince1970 * 1000)))
        #expect(u.label == "retry: worked on the reorg d…")
    }
    @Test func replyLineComesFromLineThenError() {
        #expect(DirectApi.line(from: Data(#"{"ok":true,"line":"午: 2 goals set"}"#.utf8)) == "午: 2 goals set")
        #expect(DirectApi.line(from: Data(#"{"ok":false,"error":"empty goal text"}"#.utf8)) == "empty goal text")
        #expect(DirectApi.line(from: Data("<html>".utf8)) == nil)
    }
}
