package com.mckay.neg1n.wear

import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime

/** When the 20-minute -1n nudge is due and whether it should buzz. Pure
 * (no Android types) so wear/src/test covers it; NudgeCheck is the Android
 * half that syncs, reads and notifies.
 *
 * Since 2026-12-11 a block buzzes at every tick (+0, +20, ... +100) until
 * all rituals are done (was: once at +30). Each tick is nudged at most
 * once: the alarm fires on the tick, and a complication refresh can still
 * deliver it within REFRESH_WINDOW_MIN when the alarm ran late or was lost.
 *
 * "If -1n is not completely done, or you are not sure, buzz" (JM,
 * 2026-12-07): silence is earned only by a fresh all-done status. Open
 * rituals buzz; no fresh status buzzes "status unknown". */
object NudgeLogic {
    const val EVERY_MIN = 20L
    /** At the top of a block Ix may still report the block just ended; a
     * status stamped before the block began means nothing is done yet. Only
     * trusted this close to the boundary. */
    const val BOUNDARY_MIN = 5L
    /** How long a complication refresh holding stale data defers to the
     * alarm (which syncs first) before it buzzes "status unknown" itself. */
    const val STALE_GRACE_MIN = 5L
    /** A complication refresh only delivers a tick's nudge this early in the
     * tick, so a lost alarm's late delivery cannot land seconds before the
     * next tick's own buzz. */
    const val REFRESH_WINDOW_MIN = 10L
    /** A status older than this says nothing about now: the phone syncs every
     * 15 minutes and is asked again on every tick, so anything older means
     * the phone is off the tailnet or out of range. */
    const val FRESH_WITHIN_MIN = 20L
    private const val MIN = 60_000L

    data class Slot(val block: String, val startMillis: Long) {
        val endMillis: Long get() = startMillis + Neg1nConfig.BLOCK_HOURS_LONG * 60 * MIN
        /** +0, +20, ... +100. */
        val ticks: List<Long>
            get() = (0 until Neg1nConfig.BLOCK_HOURS_LONG * 60 / EVERY_MIN.toInt())
                .map { startMillis + it * EVERY_MIN * MIN }
        /** The latest tick at or before `nowMillis` (the block start if earlier). */
        fun tickAt(nowMillis: Long): Long =
            startMillis + ((nowMillis - startMillis).coerceAtLeast(0) / (EVERY_MIN * MIN)) * EVERY_MIN * MIN
    }

    sealed class Decision {
        /** Outside block hours. */
        object NotDue : Decision()
        /** The status is for another block or too old to trust: not sure,
         * so it buzzes "status unknown" (see buzzUnknown). */
        object Stale : Decision()
        object AllDone : Decision()
        data class Nudge(val block: String, val missing: List<String>) : Decision()
    }

    /** The block containing `nowMillis`, or null outside 04:00-22:00. */
    fun slotAt(nowMillis: Long, zone: ZoneId = Neg1nConfig.ZONE): Slot? {
        val now = ZonedDateTime.ofInstant(Instant.ofEpochMilli(nowMillis), zone)
        val (startHour, glyph) = Neg1nConfig.BLOCK_HOURS.lastOrNull { it.first <= now.hour } ?: return null
        if (now.hour >= startHour + Neg1nConfig.BLOCK_HOURS_LONG) return null
        val start = now.toLocalDate().atTime(startHour, 0).atZone(zone)
        return Slot(glyph, start.toInstant().toEpochMilli())
    }

    /** The next tick strictly after `nowMillis`, today or tomorrow. One alarm
     * per tick and no separate pre-sync: under Doze the system rations
     * allow-while-idle alarms to about one per 9-15 minutes, and a pre-sync
     * 5 minutes ahead would spend the ration and push the buzz late. The
     * tick alarm syncs and waits itself (NudgeCheck.onAlarm). */
    fun nextWake(nowMillis: Long, zone: ZoneId = Neg1nConfig.ZONE): Long {
        val today = ZonedDateTime.ofInstant(Instant.ofEpochMilli(nowMillis), zone).toLocalDate()
        return (0L..1L).asSequence()
            .flatMap { day ->
                Neg1nConfig.BLOCK_HOURS.asSequence().map { (hour, glyph) ->
                    Slot(glyph, today.plusDays(day).atTime(hour, 0).atZone(zone).toInstant().toEpochMilli())
                }
            }
            .flatMap { it.ticks.asSequence() }
            .first { it > nowMillis }
    }

    /** Rituals of the status's block not yet done, in the fixed bar order. */
    fun missing(status: Neg1nStatus): List<String> =
        Neg1nConfig.RITUALS.map { it.first }.filter { it !in status.done }

    /** Test mode (`deploy-wear.sh always on`): what to say in a block where
     * the real nudge stays silent, or null when there is nothing to add. */
    fun testNote(d: Decision, slot: Slot?): String? = when {
        slot == null -> null
        d is Decision.AllDone -> "all done"
        d is Decision.Stale -> "status stale"
        else -> null
    }

    /** Whether a Stale decision buzzes "status unknown" now. The alarm has
     * already asked the phone and Ix, so it buzzes at once; a complication
     * refresh waits out the grace so it cannot pre-empt the alarm's sync. */
    fun buzzUnknown(nowMillis: Long, tick: Long, fromAlarm: Boolean): Boolean =
        fromAlarm || nowMillis >= tick + STALE_GRACE_MIN * MIN

    /** Whether a complication refresh may still deliver this tick's nudge. */
    fun refreshMayDeliver(nowMillis: Long, tick: Long): Boolean =
        nowMillis < tick + REFRESH_WINDOW_MIN * MIN

    /** Whole minutes into the block, for the notification title. */
    fun minutesIn(nowMillis: Long, slot: Slot): Long = (nowMillis - slot.startMillis) / MIN

    fun decide(nowMillis: Long, status: Neg1nStatus, zone: ZoneId = Neg1nConfig.ZONE): Decision {
        val slot = slotAt(nowMillis, zone) ?: return Decision.NotDue
        if (status.block != slot.block) {
            // Top of the block, and the last word is from the block just
            // ended: nothing can be done yet in this one.
            val boundary = status.block != null && status.updatedAtMillis < slot.startMillis &&
                status.updatedAtMillis >= nowMillis - FRESH_WITHIN_MIN * MIN &&
                nowMillis < slot.startMillis + BOUNDARY_MIN * MIN
            return if (boundary) Decision.Nudge(slot.block, Neg1nConfig.RITUALS.map { it.first })
            else Decision.Stale
        }
        if (status.updatedAtMillis < nowMillis - FRESH_WITHIN_MIN * MIN) return Decision.Stale
        val left = missing(status)
        return if (left.isEmpty()) Decision.AllDone else Decision.Nudge(slot.block, left)
    }
}
