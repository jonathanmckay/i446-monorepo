package com.mckay.neg1n.wear

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.VibrationEffect
import android.os.Vibrator
import android.util.Log
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceUpdateRequester
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.time.ZoneId

private const val TAG = "Neg1n"
private const val ACTION_PRAYER_TAP = "com.mckay.neg1n.wear.PRAYER_TAP"
private const val REQUEST_PRAYER_TAP = 7310
private const val PREF_OPT_COUNT = "prayer_opt_count"
private const val PREF_OPT_AT = "prayer_opt_at"
private const val PREF_LAST_TAP_AT = "prayer_last_tap_at"
private const val PREF_OPT_EXACT = "prayer_opt_exact"
/** The ritual-completion path, reused: the phone relays any tag on it to
 * /api/neg1n/complete unchanged, so a prayer tap needs no phone rebuild. */
private const val COMPLETE_PATH = "/neg1n_complete"
private const val SYNC_NOW_PATH = "/neg1n_sync_now"
private const val PRAYER_TAG_PREFIX = "ص:"

/** The standing tap count (PrayerCount.Optimistic) in prefs. */
object PrayerTapStore {
    private fun prefs(context: Context) =
        context.getSharedPreferences(Neg1nConfig.PREFS_NAME, Context.MODE_PRIVATE)

    fun load(context: Context): PrayerCount.Optimistic? {
        val p = prefs(context)
        val at = p.getLong(PREF_OPT_AT, 0L)
        return if (at > 0L) PrayerCount.Optimistic(p.getInt(PREF_OPT_COUNT, 0), at, p.getBoolean(PREF_OPT_EXACT, false))
        else null
    }

    fun save(context: Context, opt: PrayerCount.Optimistic) {
        prefs(context).edit().putInt(PREF_OPT_COUNT, opt.count).putLong(PREF_OPT_AT, opt.tapAtMillis)
            .putBoolean(PREF_OPT_EXACT, opt.exact).apply()
    }

    fun lastTapAt(context: Context) = prefs(context).getLong(PREF_LAST_TAP_AT, 0L)
    fun markTap(context: Context, now: Long) = prefs(context).edit().putLong(PREF_LAST_TAP_AT, now).apply()

    /** The prayer complication's tap action: PrayerTapActivity, a no-UI
     * trampoline. One tap = +1 (handed straight to PrayerTapReceiver, nothing
     * opens); a second tap within DEBOUNCE_MS opens the stepper. An activity
     * because Wear OS complications deliver taps only (no long-press), and a
     * broadcast receiver may not start an activity from the background. */
    fun tapAction(context: Context): PendingIntent = PendingIntent.getActivity(
        context, REQUEST_PRAYER_TAP,
        Intent(context, PrayerTapActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    fun plusOneBroadcast(context: Context): Intent =
        Intent(context, PrayerTapReceiver::class.java).setAction(ACTION_PRAYER_TAP)

    /** The stepper's write: "ص:<ms>=<n>" down the same complete path as a
     * tap (phone relay, or Ix directly), applied by the same salat-fast.py
     * (`salat-fast.py n`). Shows n at once when delivered. */
    suspend fun sendSet(context: Context, n: Int): Boolean {
        val now = System.currentTimeMillis()
        val sent = withTimeoutOrNull(3000) {
            PhoneMessenger.send(context, COMPLETE_PATH, PrayerCount.setTag(n, now))
        } == true
        if (sent) save(context, PrayerCount.afterSet(n, now))
        Log.i(TAG, "PrayerSet: n=$n sent=$sent")
        prayerBuzz(context, sent)
        ComplicationDataSourceUpdateRequester
            .create(context, ComponentName(context, HcmpComplicationService::class.java))
            .requestUpdateAll()
        if (sent) {
            delay(3500)
            withTimeoutOrNull(2000) { PhoneMessenger.send(context, SYNC_NOW_PATH) }
        }
        return sent
    }
}

/** Short buzz: delivered. Double buzz: not. */
fun prayerBuzz(context: Context, ok: Boolean) {
    try {
        val effect = if (ok) VibrationEffect.createOneShot(70, VibrationEffect.DEFAULT_AMPLITUDE)
        else VibrationEffect.createWaveform(longArrayOf(0, 200, 120, 200), -1)
        context.getSystemService(Vibrator::class.java)?.vibrate(effect)
    } catch (e: Exception) {
        Log.e(TAG, "PrayerTap: vibrate failed", e)
    }
}

/** The complication's tap target. No UI of its own (Theme.NoDisplay,
 * finishes in onCreate): +1 via the receiver, or the stepper on a quick
 * second tap. The stepper path stamps the tap too, so a third quick tap
 * reopens the stepper rather than adding a prayer. */
class PrayerTapActivity : android.app.Activity() {
    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        super.onCreate(savedInstanceState)
        val now = System.currentTimeMillis()
        if (PrayerCount.debounced(PrayerTapStore.lastTapAt(this), now)) {
            PrayerTapStore.markTap(applicationContext, now)
            startActivity(Intent(this, PrayerSetActivity::class.java))
        } else {
            sendBroadcast(PrayerTapStore.plusOneBroadcast(this))
        }
        finish()
    }
}

/** A tap on the prayer complication: +1 prayer today (the /s increment).
 * The tap's own timestamp is its nonce; the server applies each nonce at
 * most once, so nothing here retries. The on-watch count only moves when
 * the phone took the message: a short buzz for sent, a double buzz for not. */
class PrayerTapReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ACTION_PRAYER_TAP) return
        val app = context.applicationContext
        val now = System.currentTimeMillis()
        if (PrayerCount.debounced(PrayerTapStore.lastTapAt(app), now)) {
            Log.i(TAG, "PrayerTap: ignored, within ${PrayerCount.DEBOUNCE_MS} ms of the last tap")
            return
        }
        PrayerTapStore.markTap(app, now)
        // goAsync: about 10 s. Send (3 s) + settle (3.5 s) + sync-now (2 s).
        val pending = goAsync()
        CoroutineScope(Dispatchers.Default).launch {
            try {
                val sent = withTimeoutOrNull(3000) {
                    PhoneMessenger.send(app, COMPLETE_PATH, "$PRAYER_TAG_PREFIX$now")
                } == true
                if (sent) {
                    val remote = HcmpCache.load(app)
                    val next = PrayerCount.afterTap(
                        remote.prayers, remote.updatedAtMillis, PrayerTapStore.load(app), now, ZoneId.systemDefault())
                    PrayerTapStore.save(app, next)
                    Log.i(TAG, "PrayerTap: sent, showing ${next.count}")
                } else {
                    Log.e(TAG, "PrayerTap: not delivered to the phone, count unchanged")
                }
                prayerBuzz(app, sent)
                ComplicationDataSourceUpdateRequester
                    .create(app, ComponentName(app, HcmpComplicationService::class.java))
                    .requestUpdateAll()
                if (sent) {
                    // Not at once: the phone would fetch before Ix has written.
                    delay(3500)
                    withTimeoutOrNull(2000) { PhoneMessenger.send(app, SYNC_NOW_PATH) }
                }
            } catch (e: Exception) {
                Log.e(TAG, "PrayerTap: failed", e)
            } finally {
                pending.finish()
            }
        }
    }
}
