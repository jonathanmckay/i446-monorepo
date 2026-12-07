package com.mckay.neg1n.wear

import android.app.Activity
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.InputDevice
import android.view.MotionEvent
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import java.time.ZoneId

/** Set today's prayer count to any number (JM, 2026-12-07: "change the
 * prayer count arbitrarily"). A −/+ stepper, not a numpad: the count is
 * small and usually off by one or two, and the crown steps it too. Opened by
 * a second tap on the prayer complication within 5 s (PrayerTapActivity);
 * complications get no long-press. "set" writes through
 * PrayerTapStore.sendSet, i.e. the same complete path and salat-fast.py. */
class PrayerSetActivity : Activity() {

    private var count = 0
    private lateinit var countView: TextView
    private lateinit var setButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val synced = HcmpCache.load(applicationContext)
        count = PrayerCount.shown(
            synced.prayers, synced.updatedAtMillis, PrayerTapStore.load(applicationContext),
            System.currentTimeMillis(), ZoneId.systemDefault(),
        )?.let { PrayerCount.step(it, 0) } ?: 0

        countView = TextView(this).apply {
            textSize = 40f
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
        }
        fun stepButton(label: String, delta: Int) = Button(this).apply {
            text = label
            textSize = 22f
            setOnClickListener { move(delta) }
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            addView(stepButton("−", -1))
            addView(stepButton("+", 1))
        }
        setButton = Button(this).apply {
            text = "set"
            setOnClickListener { submit() }
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.BLACK)
            addView(TextView(context).apply {
                text = "صلاة today"
                setTextColor(Color.LTGRAY)
                gravity = Gravity.CENTER
            })
            addView(countView)
            addView(row)
            addView(setButton)
            isFocusable = true
            isFocusableInTouchMode = true
            // The crown: one detent, one step (clockwise up).
            setOnGenericMotionListener { _, ev ->
                if (ev.action == MotionEvent.ACTION_SCROLL && ev.isFromSource(InputDevice.SOURCE_ROTARY_ENCODER)) {
                    val v = -ev.getAxisValue(MotionEvent.AXIS_SCROLL)
                    if (v != 0f) move(if (v > 0) 1 else -1)
                    true
                } else false
            }
        }
        setContentView(root)
        root.requestFocus()
        render()
    }

    private fun move(delta: Int) {
        count = PrayerCount.step(count, delta)
        render()
    }

    private fun render() {
        countView.text = count.toString()
    }

    private fun submit() {
        setButton.isEnabled = false
        val app = applicationContext
        val n = count
        // Outlives the activity: sendSet's sync-now goes out 3.5 s later.
        CoroutineScope(SupervisorJob() + Dispatchers.Default).launch { PrayerTapStore.sendSet(app, n) }
        finish()
    }
}
