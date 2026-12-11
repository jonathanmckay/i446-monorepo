package com.mckay.neg1n.wear

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId
import java.time.ZonedDateTime

/** The 20-minute -1n nudge (2026-12-11): buzz on every tick from the top of
 * the block while a ritual is open, stay silent when all five are done, and
 * never guess from a status that is old or belongs to another block. */
class NudgeLogicTest {

    private val zone = ZoneId.of("America/Los_Angeles")
    private val allTags = listOf("سمش", "-1g", "-1ibx", "-1t", "-1l")

    private fun at(hour: Int, minute: Int, day: Int = 19) =
        ZonedDateTime.of(2026, 11, day, hour, minute, 0, 0, zone).toInstant().toEpochMilli()

    private fun status(block: String?, done: Set<String>, updatedAt: Long) =
        Neg1nStatus(block, done, allTags - done, updatedAt, endpoint = null)

    @Test
    fun `nudges with the open rituals in bar order`() {
        val now = at(8, 40)
        val d = NudgeLogic.decide(now, status("巳", setOf("-1g", "سمش"), now - 60_000), zone)
        assertEquals(NudgeLogic.Decision.Nudge("巳", listOf("-1ibx", "-1t", "-1l")), d)
    }

    @Test
    fun `silent when all five are done`() {
        val now = at(8, 41)
        assertEquals(NudgeLogic.Decision.AllDone,
            NudgeLogic.decide(now, status("巳", allTags.toSet(), now - 60_000), zone))
    }

    @Test
    fun `due from the first minute of the block to the last`() {
        assertTrue(NudgeLogic.decide(at(8, 0), status("巳", emptySet(), at(8, 0)), zone) is NudgeLogic.Decision.Nudge)
        assertTrue(NudgeLogic.decide(at(9, 50), status("巳", emptySet(), at(9, 45)), zone) is NudgeLogic.Decision.Nudge)
    }

    @Test
    fun `ticks every 20 minutes from the top of the block`() {
        val slot = NudgeLogic.slotAt(at(8, 0), zone)!!
        assertEquals(listOf(at(8, 0), at(8, 20), at(8, 40), at(9, 0), at(9, 20), at(9, 40)), slot.ticks)
        assertEquals(at(8, 0), slot.tickAt(at(8, 19)))
        assertEquals(at(8, 20), slot.tickAt(at(8, 20)))
        assertEquals(at(9, 40), slot.tickAt(at(9, 59)))
    }

    @Test
    fun `the alarm walks the ticks and rolls over to tomorrow`() {
        assertEquals(at(8, 20), NudgeLogic.nextWake(at(8, 0), zone))
        assertEquals(at(8, 40), NudgeLogic.nextWake(at(8, 25), zone))
        assertEquals(at(10, 0), NudgeLogic.nextWake(at(9, 40), zone))
        assertEquals(at(4, 0), NudgeLogic.nextWake(at(2, 0), zone))
        assertEquals(at(4, 0, day = 20), NudgeLogic.nextWake(at(21, 40), zone))
    }

    // At 10:00:00 Ix may still answer for 巳: nothing can be done in 午 yet.
    @Test
    fun `top of the block - the last block's status means all five open`() {
        val old = status("巳", allTags.toSet(), at(9, 55))
        assertEquals(NudgeLogic.Decision.Nudge("午", allTags), NudgeLogic.decide(at(10, 0), old, zone))
        assertEquals(NudgeLogic.Decision.Nudge("午", allTags), NudgeLogic.decide(at(10, 4), old, zone))
        // Past the boundary window, or a status hours old: not sure.
        assertEquals(NudgeLogic.Decision.Stale, NudgeLogic.decide(at(10, 5), old, zone))
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(at(10, 0), status("卯", emptySet(), at(5, 0)), zone))
    }

    // "If -1n is not completely done, or you are not sure, buzz" (2026-12-07).
    @Test
    fun `not sure buzzes - at once from the alarm, after the grace from a refresh`() {
        val tick = at(8, 20)
        assertTrue(NudgeLogic.buzzUnknown(at(8, 20), tick, fromAlarm = true))
        assertFalse(NudgeLogic.buzzUnknown(at(8, 24), tick, fromAlarm = false))
        assertTrue(NudgeLogic.buzzUnknown(at(8, 25), tick, fromAlarm = false))
        // Never-synced watch (no status at all) is Stale, not silent.
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(at(8, 40), Neg1nStatus(null, emptySet(), emptyList(), 0L, null), zone))
    }

    // A refresh late in a tick must not buzz seconds before the next tick's alarm.
    @Test
    fun `a refresh only delivers early in the tick`() {
        assertTrue(NudgeLogic.refreshMayDeliver(at(8, 29), at(8, 20)))
        assertFalse(NudgeLogic.refreshMayDeliver(at(8, 30), at(8, 20)))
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
        val slot = NudgeLogic.slotAt(at(8, 40), zone)!!
        assertEquals(40L, NudgeLogic.minutesIn(at(8, 40), slot))
        assertEquals(77L, NudgeLogic.minutesIn(at(9, 17), slot))
    }

    @Test
    fun `a status for the previous block is stale past the boundary`() {
        val now = at(10, 30)
        assertEquals(NudgeLogic.Decision.Stale,
            NudgeLogic.decide(now, status("巳", emptySet(), now - 60_000), zone))
    }

    @Test
    fun `test mode names why the real nudge is silent, and adds nothing to a real one`() {
        val slot = NudgeLogic.slotAt(at(8, 30), zone)
        val done = status("巳", allTags.toSet(), at(8, 29))
        assertEquals("all done", NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), done, zone), slot))
        val old = status("卯", emptySet(), at(5, 0))
        assertEquals("status stale", NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), old, zone), slot))
        val open = status("巳", emptySet(), at(8, 29))
        assertNull(NudgeLogic.testNote(NudgeLogic.decide(at(8, 30), open, zone), slot))
        assertNull(NudgeLogic.testNote(NudgeLogic.Decision.NotDue, NudgeLogic.slotAt(at(23, 0), zone)))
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
    fun `blocks follow Los Angeles time whatever zone the watch is in`() {
        // 08:20 in LA is 11:20 in New York: still 巳, on its second tick.
        val now = ZonedDateTime.of(2026, 11, 19, 11, 20, 0, 0, ZoneId.of("America/New_York"))
            .toInstant().toEpochMilli()
        assertEquals("巳", NudgeLogic.slotAt(now)?.block)
        assertEquals(now, NudgeLogic.slotAt(now)?.tickAt(now))
    }
}
