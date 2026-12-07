package com.mckay.neg1n.wear

import org.junit.Assert.assertEquals
import org.junit.Test

class RitualLabelsTest {
    @Test
    fun ibxRowCarriesTheDtdBadgeOnASecondLine() {
        assertEquals("😈 -1ibx\ne5:1 e个:0 s5:0",
            RitualLabels.rowLabel("-1ibx", "😈 -1ibx", "e5:1 e个:0 s5:0"))
    }

    @Test
    fun noBadgeMeansThePlainLabel() {
        assertEquals("😈 -1ibx", RitualLabels.rowLabel("-1ibx", "😈 -1ibx", ""))
        assertEquals("😈 -1ibx", RitualLabels.rowLabel("-1ibx", "😈 -1ibx", "  "))
    }

    @Test
    fun otherRitualsNeverShowIt() {
        assertEquals("😈 -1g", RitualLabels.rowLabel("-1g", "😈 -1g", "e5:1"))
    }
}
