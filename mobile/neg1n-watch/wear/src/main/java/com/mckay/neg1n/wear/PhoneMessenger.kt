package com.mckay.neg1n.wear

import android.content.Context
import android.util.Log
import com.google.android.gms.wearable.Wearable
import kotlinx.coroutines.tasks.await
import kotlinx.coroutines.withTimeoutOrNull

private const val TAG = "Neg1n"

/** Sends a fire-and-forget message to the paired phone over Bluetooth —
 * works regardless of WiFi/location on either device, since it never
 * touches the internet itself (see RitualCompleter and RitualListActivity's
 * "sync now on open", the two callers). The phone does the actual network
 * call (it has Tailscale, so it can reach the backend from anywhere, unlike
 * a bare LAN IP the watch alone could never reach off the home network —
 * see RitualCompleter's doc comment for the fuller history of why this
 * isn't a direct watch HTTP call anymore).
 *
 * No request/reply channel: the caller doesn't learn success/failure from
 * this call directly, only "delivered to a connected phone or not". Callers
 * reconcile by re-pulling DataLayerReader.readLatest() after a short delay
 * instead — simpler than a full ack protocol, and self-correcting either
 * way (if the phone-side action actually failed, the re-pull just shows the
 * old state, same as if nothing had been swiped). */
object PhoneMessenger {
    suspend fun send(context: Context, path: String, payload: String = ""): Boolean {
        val viaPhone = try {
            val nodes = withTimeoutOrNull(800) { Wearable.getNodeClient(context).connectedNodes.await() }
            val node = nodes?.firstOrNull()
            if (node == null) {
                Log.e(TAG, "PhoneMessenger: no connected phone node for $path")
                false
            } else {
                Wearable.getMessageClient(context).sendMessage(node.id, path, payload.toByteArray()).await()
                Log.i(TAG, "PhoneMessenger: sent $path to ${node.displayName}")
                true
            }
        } catch (e: Exception) {
            Log.e(TAG, "PhoneMessenger: send $path failed", e)
            false
        }
        return viaPhone || direct(context, path, payload)
    }

    /** No phone: go to Ix directly (DirectApi, 2026-11-30). An UNKNOWN
     * outcome (deadline passed with the request sent) counts as delivered:
     * callers reconcile by re-reading status, and a prayer tap must not be
     * re-tapped into a double count. */
    private suspend fun direct(context: Context, path: String, payload: String): Boolean {
        if (!DirectApi.enabled) return false
        return when (path) {
            "/neg1n_sync_now" -> DirectApi.fetchStatus(context)
            "/neg1n_complete" -> DirectApi.complete(payload) != DirectApi.Outcome.FAILED
            "/neg1n_goal" -> DirectApi.goal(payload) != DirectApi.Outcome.FAILED
            else -> false
        }
    }
}
