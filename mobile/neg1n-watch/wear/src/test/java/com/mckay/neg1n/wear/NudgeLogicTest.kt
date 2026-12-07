package com.mckay.neg1n.wear

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId
import java.time.ZonedDateTime

/** The 30-minute -1n nudge: buzz once when a block is 30 minutes old and a
 * ritual is still open, stay silent when all five are done, and never guess
 * from a status that is old or belongs to another block. */
class NudgeLogicTest {

    private val zone = ZoneId.of("America/Los_Angeles")
    private val allTags = listOf("سمش", "-1g", "-1ibx", "-1t", "-1l")

    private fun at(hour: Int, minute: Int, day: Int = 19) =
        ZonedDateTime.of(2026, 11, day, hour, minute, 0, 0, zone).toInstant().toEpochMilli()

    private fun status(block: String?, done: Set<String>, updatedAt: Long) =
        Neg1nStatus(block, done, allTags - done, updatedAt, endpoint = null)

    @Test
    fun `nudges with the open rituals in bar order at 30 minutes`() {
        val now = at(8, 30)
        val d = NudgeLogic.decide(now, status("巳", setOf("-1g", "سمش"), now - 60_000), zone)
        assertEquals(NudgeLogic.Decision.Nudge("巳", listOf("-1ibx", "-1t", "-1l")), d)
    }

    @Test
    fun `silent when all five are done`() {
        val now = at(8, 31)
        assertEquals(NudgeLogic.Decision.AllDone,
            NudgeLogic.decide(now, status("巳", allTags.toSet(), now - 60_000), zone))
    }

    @Test
    fun `not due before 30 minutes, still due for the rest of the block`() {
        val open = status("巳", emptySet(), at(8, 29))
        assertEquals(NudgeLogic.Decision.NotDue, NudgeLogic.decide(at(8, 29), open, zone))
        assertTrue(NudgeLogic.decide(at(8, 44), open.copy(updatedAtMillis = at(8, 40)), zone) is NudgeLogic.Decision.Nudge)
        // 2026-12-07: a late alarm or refresh still buzzes; the old 15-minute
        // window made a Doze-delayed alarm a silent block.
        assertTrue(NudgeLogic.decide(at(9, 50), open.copy(updatedAtMillis = at(9, 45)), zone) is NudgeLogic.Decision.Nudge)
        assertEquals(NudgeLogic.Decision.Stale, NudgeLogic.decide(at(9, 59), open, zone))
    }

    // "If -1n is not completely done, or you are not sure, buzz" (2026-12-07).
    @Test
    fun `not sure buzzes - at once from the alarm, after the grace from a refresh`() {
        val slot = NudgeLogic.slotAt(at(8, 30), zone)!!
        assertTrue(NudgeLogic.buzzUnknown(at(8, 30), slot, fromAlarm = true))
        assertTrue(!NudgeLogic.buzzUnknown(at(8, 34), slot, fromAlarm = false))
        assertTrue(NudgeLogic.buzzUnknown(at(8, 35), slot, fromAlarm = false))
        assertTrue(NudgeLogic.buzzUnknown(at(9, 40), slot, fromAlarm = false))
        // Never-synced watch (no status at all) is Stale, not silent.
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(at(8, 40), Neg1nStatus(null, emptySet(), emptyList(), 0L, null), zone))
    }

    @Test
    fun `only a fresh all-done status is silent`() {
        val now = at(8, 30)
        val four = status("巳", allTags.toSet() - "-1l", now - 60_000)
        assertEquals(NudgeLogic.Decision.Nudge("巳", listOf("-1l")), NudgeLogic.decide(now, four, zone))
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(now, status("巳", allTags.toSet(), at(8, 5)), zone))
    }

    @Test
    fun `the title counts minutes into the block`() {
        val slot = NudgeLogic.slotAt(at(8, 30), zone)!!
        assertEquals(30L, NudgeLogic.minutesIn(at(8, 30), slot))
        assertEquals(77L, NudgeLogic.minutesIn(at(9, 17), slot))
    }

    @Test
    fun `a status for the previous block is stale, not five open rituals`() {
        val now = at(10, 30)
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(now, status("巳", emptySet(), now - 60_000), zone))
    }

    // Always-test mode (2026-11-22): JM wants a buzz at +30 in every block
    // while debugging, including the blocks where the real nudge is silent.
    @Test
    fun `test mode names why the real nudge is silent, and adds nothing to a real one`() {
        val slot = NudgeLogic.slotAt(at(8, 30), zone)
        val done = status("巳", allTags.toSet(), at(8, 29))
        assertEquals("all done", NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), done, zone), at(8, 30), slot))
        val old = status("卯", emptySet(), at(5, 0))
        assertEquals("status stale", NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), old, zone), at(8, 30), slot))
        val open = status("巳", emptySet(), at(8, 29))
        assertNull(NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), open, zone), at(8, 30), slot))
    }

    @Test
    fun `test mode is quiet before 30 minutes and outside block hours`() {
        val done = status("巳", allTags.toSet(), at(8, 29))
        val slot = NudgeLogic.slotAt(at(8, 29), zone)
        assertNull(NudgeLogic.testNote(NudgeLogic.decide(at(8, 29), done, zone), at(8, 29), slot))
        assertEquals("all done",
            NudgeLogic.testNote(NudgeLogic.decide(at(8, 50), done.copy(updatedAtMillis = at(8, 49)), zone), at(8, 50), slot))
        assertNull(NudgeLogic.testNote(NudgeLogic.Decision.NotDue, at(23, 0), NudgeLogic.slotAt(at(23, 0), zone)))
    }

    @Test
    fun `a status older than 20 minutes is stale`() {
        val now = at(8, 30)
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(now, status("巳", emptySet(), at(8, 9)), zone))
        assertTrue(NudgeLogic.decide(now, status("巳", emptySet(), at(8, 11)), zone) is NudgeLogic.Decision.Nudge)
    }

    @Test
    fun `no block and no nudge outside 0400-2200`() {
        assertNull(NudgeLogic.slotAt(at(3, 59), zone))
        assertNull(NudgeLogic.slotAt(at(22, 0), zone))
        assertEquals("亥", NudgeLogic.slotAt(at(21, 59), zone)?.block)
        assertEquals("卯", NudgeLogic.slotAt(at(4, 0), zone)?.block)
        assertEquals(NudgeLogic.Decision.NotDue,
            NudgeLogic.decide(at(22, 30), status(null, emptySet(), at(22, 29)), zone))
    }

    @Test
    fun `the alarm walks presync then nudge and rolls over to tomorrow`() {
        assertEquals(at(8, 25), NudgeLogic.nextWake(at(8, 0), zone))
        assertEquals(at(8, 30), NudgeLogic.nextWake(at(8, 25), zone))
        assertEquals(at(10, 25), NudgeLogic.nextWake(at(8, 30), zone))
        assertEquals(at(20, 30), NudgeLogic.nextWake(at(20, 27), zone))
        assertEquals(at(4, 25, day = 20), NudgeLogic.nextWake(at(20, 30), zone))
    }

    @Test
    fun `blocks follow Los Angeles time whatever zone the watch is in`() {
        // 08:30 in LA is 11:30 in New York: still 巳, 30 minutes in.
        val now = ZonedDateTime.of(2026, 11, 19, 11, 30, 0, 0, ZoneId.of("America/New_York"))
            .toInstant().toEpochMilli()
        assertEquals("巳", NudgeLogic.slotAt(now)?.block)
        assertEquals(now, NudgeLogic.slotAt(now)?.nudgeAt)
    }
}
