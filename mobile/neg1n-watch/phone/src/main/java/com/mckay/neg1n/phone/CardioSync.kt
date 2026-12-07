package com.mckay.neg1n.phone

import android.content.Context
import android.util.Log
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.Vo2MaxRecord
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.time.Duration
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlin.reflect.KClass

private const val TAG = "Neg1n"

/** VO2max (cardio fitness score) + resting HR for the quarterly hcbp check
 * (vault g245/neon-habit-principles/fen-hiit.md), 2026-12-07: "fv should not
 * be manual".
 *
 * Pixel Watch -> Google Health (ex-Fitbit) app -> this phone's Health Connect
 * -> here -> POST /api/cardio on Ix (tools/watch/neg1n_status.py) -> vault
 * hcbi/hcbp/cardio-fitness.md, which also stamps each quarter's baseline.
 * The watch's own Health Connect is empty (checked 2026-12-07: no app
 * contributes data there), so the read has to happen on the phone.
 *
 * Re-sends the last BACKFILL_DAYS every time: the server merges per day, so
 * a lost upload heals on the next one. Throttled to one upload per
 * MIN_INTERVAL from the periodic worker; MainActivity forces one. */
object CardioSync {
    val PERMISSIONS: Set<String> = setOf(
        HealthPermission.getReadPermission(Vo2MaxRecord::class),
        HealthPermission.getReadPermission(RestingHeartRateRecord::class),
    )
    /** Android 14+ reads from a background worker need this as well; asked
     * for alongside, optional (a foreground open of the app still syncs). */
    const val BACKGROUND_PERMISSION = "android.permission.health.READ_HEALTH_DATA_IN_BACKGROUND"

    private const val BACKFILL_DAYS = 35L
    private val MIN_INTERVAL = Duration.ofHours(3)
    private const val PREF_LAST_UPLOAD = "cardio_last_upload"

    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()

    fun cardioUrl(neg1nEndpoint: String) = neg1nEndpoint.replaceAfterLast('/', "cardio")

    fun available(context: Context): Boolean =
        HealthConnectClient.getSdkStatus(context) == HealthConnectClient.SDK_AVAILABLE

    suspend fun missingPermissions(context: Context): Set<String> {
        if (!available(context)) return emptySet()
        val granted = HealthConnectClient.getOrCreate(context).permissionController.getGrantedPermissions()
        return (PERMISSIONS + BACKGROUND_PERMISSION) - granted
    }

    /** Read and upload. Returns a one-line outcome for the log / status text.
     * Never throws: a failure here must not touch the -1n sync. */
    suspend fun sync(context: Context, neg1nEndpoint: String, force: Boolean): String {
        val prefs = context.getSharedPreferences(Neg1nConfig.PREFS_NAME, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        if (!force && now - prefs.getLong(PREF_LAST_UPLOAD, 0L) < MIN_INTERVAL.toMillis()) {
            return "cardio: throttled"
        }
        if (!available(context)) return "cardio: Health Connect unavailable"
        return try {
            val hc = HealthConnectClient.getOrCreate(context)
            val granted = hc.permissionController.getGrantedPermissions()
            if (!granted.containsAll(PERMISSIONS)) return "cardio: permission not granted (open Neon Watch on the phone)"
            val since = Instant.ofEpochMilli(now).minus(Duration.ofDays(BACKFILL_DAYS))
            val readings = JSONArray()
            readAll(hc, Vo2MaxRecord::class, since).forEach { r ->
                readings.put(reading("vo2max", r.time, r.vo2MillilitersPerMinuteKilogram, r.metadata.dataOrigin.packageName))
            }
            readAll(hc, RestingHeartRateRecord::class, since).forEach { r ->
                readings.put(reading("rhr", r.time, r.beatsPerMinute.toDouble(), r.metadata.dataOrigin.packageName))
            }
            val body = JSONObject().put("readings", readings).toString()
                .toRequestBody("application/json".toMediaType())
            val req = Request.Builder().url(cardioUrl(neg1nEndpoint)).post(body).build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: ""
                if (!resp.isSuccessful) return "cardio: HTTP ${resp.code} $text"
                prefs.edit().putLong(PREF_LAST_UPLOAD, now).apply()
                "cardio: sent ${readings.length()} reading(s) -> $text"
            }
        } catch (e: SecurityException) {
            // Background read without READ_HEALTH_DATA_IN_BACKGROUND, or a
            // revoked permission: the next foreground open retries.
            Log.e(TAG, "CardioSync: Health Connect refused the read", e)
            "cardio: read refused (${e.message})"
        } catch (e: Exception) {
            Log.e(TAG, "CardioSync: failed", e)
            "cardio: failed ${e.javaClass.simpleName}: ${e.message}"
        }
    }

    private fun reading(kind: String, time: Instant, value: Double, source: String) =
        JSONObject().put("kind", kind).put("time_ms", time.toEpochMilli()).put("value", value).put("source", source)

    private suspend fun <T : Record> readAll(hc: HealthConnectClient, type: KClass<T>, since: Instant): List<T> {
        val out = mutableListOf<T>()
        var token: String? = null
        do {
            val resp = hc.readRecords(ReadRecordsRequest(type, TimeRangeFilter.after(since), pageSize = 500, pageToken = token))
            out += resp.records
            token = resp.pageToken
        } while (!token.isNullOrEmpty() && out.size < 2000)
        return out
    }
}
