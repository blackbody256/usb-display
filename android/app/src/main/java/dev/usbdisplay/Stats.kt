package dev.usbdisplay

import org.json.JSONObject

/**
 * Per-second statistics, sent to the laptop and shown in the overlay.
 * Decode latency is measured from the moment a frame finished arriving on the socket
 * until the decoder hands it over for display. (MediaCodec's render timestamps are
 * unusable on the Tab S8, so time on screen after that is not measured.)
 */
class Stats {
    private val lock = Any()
    private var decodeMs = ArrayList<Double>()   // arrival → decoder output
    private var received = 0
    private var dropped = 0
    private var bytes = 0L
    private var windowStart = System.nanoTime()

    fun onReceived(len: Int) = synchronized(lock) { received++; bytes += len }
    fun onDropped() = synchronized(lock) { dropped++ }
    fun onDecoded(ns: Long) = synchronized(lock) { decodeMs.add(ns / 1e6) }

    /** A report once a second has passed since the last one, otherwise null. */
    fun poll(): JSONObject? = synchronized(lock) {
        val now = System.nanoTime()
        val secs = (now - windowStart) / 1e9
        if (secs < 1.0) return null
        val report = JSONObject()
            .put("recv_fps", received / secs)
            .put("decoded_fps", decodeMs.size / secs)
            .put("mbps", bytes * 8 / secs / 1e6)
            .put("dropped", dropped)
            .put("decode_ms", percentile(decodeMs, 0.5))
            .put("decode_p95_ms", percentile(decodeMs, 0.95))
        decodeMs = ArrayList()
        received = 0
        dropped = 0
        bytes = 0
        windowStart = now
        report
    }

    private fun percentile(samples: List<Double>, p: Double): Double {
        if (samples.isEmpty()) return -1.0  // JSON can't hold NaN
        val sorted = samples.sorted()
        return sorted[((sorted.size - 1) * p).toInt()]
    }
}
