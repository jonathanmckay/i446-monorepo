package com.mckay.neg1n.wear

/** Row text for the ritual list. The 😈 -1ibx row carries dtd's inbox badge
 * (2026-12-07, JM: "can -1 ibx use the counters that I'm putting in dtd?"):
 * the same string dtd draws on that card, built on Ix by
 * tools/ibx/inbox_counts.card_badge and carried in the status as ibx_badge,
 * e.g. "em:1 e个:0 sm:0 si:2" (one count per inbox; an inbox whose last ping
 * failed or went stale is left out, so nothing is ever a partial sum). */
object RitualLabels {
    const val IBX_TAG = "-1ibx"

    fun rowLabel(tag: String, label: String, ibxBadge: String): String {
        val badge = ibxBadge.trim()
        return if (tag == IBX_TAG && badge.isNotEmpty()) "$label\n$badge" else label
    }
}
