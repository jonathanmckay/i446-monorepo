package com.mckay.neg1n.wear

import android.content.Context
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

private const val TAG = "Neg1n"

/** The watch's own route to Ix (2026-11-30), used only when no phone is
 * connected (see PhoneMessenger). Before this, a phone left at home meant the
 * watch had no status and the 30-minute nudge stayed silent.
 *
 * Path: Tailscale Funnel https://ix.tail9c51d5.ts.net:8443/neg1n → a loopback
 * listener in tools/watch/neg1n_status.py behind a bearer-token gate
 * (lib/funnel_gate.py). The token is this watch's alone
 * (~/.config/neg1n/tokens.json on Ix, baked in at build time from
 * ~/files/i447/secrets/neg1n-watch.token); an empty one disables the path.
 *
 * Deadlines: blocking HttpURLConnection runs in a detached IO coroutine and
 * the caller waits on it with a hard deadline, so a slow DNS or TLS handshake
 * cannot hold the alarm receiver past its 10 s limit or a caller's own
 * timeout (PrayerTap waits 3 s). A request still in flight at the deadline
 * finishes or fails on its own thread, bounded by the socket timeouts. */
object DirectApi {
    private const val SOCKET_TIMEOUT_MS = 5000
    /** With PhoneMessenger's 0.8 s node lookup, under PrayerTap's 3 s and inside the alarm's 6.5 s. */
    const val DEADLINE_MS = 2100L
    private const val GOAL_DEADLINE_MS = 20_000L

    enum class Outcome { OK, FAILED, UNKNOWN }

    val enabled: Boolean get() = BuildConfig.DIRECT_TOKEN.isNotEmpty()

    /** GET the current status and store it if newer. True when stored. */
    suspend fun fetchStatus(context: Context): Boolean {
        if (!enabled) return false
        val body = call("GET", "/api/neg1n", null, DEADLINE_MS) ?: return false
        if (body.first !in 200..299) return false
        return try {
            val j = JSONObject(body.second)
            val block = j.optString("block").ifBlank { null }?.takeIf { it != "null" }
            val done = j.optJSONArray("done")?.let { a -> List(a.length()) { a.getString(it) } } ?: emptyList()
            val notDone = j.optJSONArray("not_done")?.let { a -> List(a.length()) { a.getString(it) } } ?: emptyList()
            // Stamped with the watch's clock at receipt, as the phone stamps
            // its own fetch time: NudgeLogic only asks "how old is this".
            val now = System.currentTimeMillis()
            if (now >= StatusStore.load(context).updatedAtMillis) {
                StatusStore.save(context, block, done, notDone, now, "direct", j.optString("ibx_badge"))
            }
            Log.i(TAG, "DirectApi: status block=$block done=$done")
            true
        } catch (e: Exception) {
            Log.e(TAG, "DirectApi: bad status body", e)
            false
        }
    }

    /** Ritual swipe or prayer tap ("ص:<ms>"). The server queues it and
     * answers 202 at once (async), so a slow did-fast cannot turn a delivered
     * request into a reported failure, and with it a second prayer tap. */
    suspend fun complete(tag: String): Outcome =
        post("/api/neg1n/complete", JSONObject().put("tag", tag).put("async", true), DEADLINE_MS)

    suspend fun goal(text: String): Outcome =
        post("/api/neg1n/goal", JSONObject().put("text", text), GOAL_DEADLINE_MS)

    private suspend fun post(path: String, json: JSONObject, deadline: Long): Outcome {
        if (!enabled) return Outcome.FAILED
        val r = call("POST", path, json.toString(), deadline) ?: return Outcome.UNKNOWN
        return if (r.first in 200..299) Outcome.OK else Outcome.FAILED
    }

    /** (status, body), or null when the deadline passed first. A connection
     * failure inside the deadline is a status of -1. */
    private suspend fun call(method: String, path: String, body: String?, deadline: Long): Pair<Int, String>? {
        val job = CoroutineScope(Dispatchers.IO).async {
            try {
                val conn = URL(BuildConfig.DIRECT_BASE + path).openConnection() as HttpURLConnection
                conn.requestMethod = method
                conn.connectTimeout = SOCKET_TIMEOUT_MS
                conn.readTimeout = SOCKET_TIMEOUT_MS
                conn.setRequestProperty("Authorization", "Bearer ${BuildConfig.DIRECT_TOKEN}")
                if (body != null) {
                    conn.doOutput = true
                    conn.setRequestProperty("Content-Type", "application/json")
                    conn.outputStream.use { it.write(body.toByteArray()) }
                }
                val code = conn.responseCode
                val text = (if (code in 200..299) conn.inputStream else conn.errorStream)
                    ?.bufferedReader()?.use { it.readText() } ?: ""
                conn.disconnect()
                Log.i(TAG, "DirectApi: $method $path → $code")
                code to text
            } catch (e: Exception) {
                Log.e(TAG, "DirectApi: $method $path failed: ${e.javaClass.simpleName} ${e.message}")
                -1 to ""
            }
        }
        val r = withTimeoutOrNull(deadline) { job.await() }
        if (r == null) Log.e(TAG, "DirectApi: $method $path still pending at ${deadline}ms")
        return r
    }
}
