package dev.usbdisplay

import android.view.Surface
import java.io.BufferedInputStream
import java.io.DataInputStream
import java.io.IOException
import java.nio.ByteBuffer
import java.util.Locale

/**
 * Keeps (re)connecting to the laptop, feeds received frames to the decoder and
 * forwards cursor updates. Listener calls come from the receiver thread.
 */
class Receiver(private val surface: Surface, private val listener: Listener) {
    interface Listener {
        fun onStatus(text: String)
        fun onStreamSize(width: Int, height: Int)
        fun onCursor(x: Int, y: Int, size: Int, visible: Boolean)
    }

    private fun ui(text: String) = listener.onStatus(text)
    @Volatile
    private var running = false

    @Volatile
    private var connection: Connection? = null
    private var thread: Thread? = null

    fun start() {
        running = true
        thread = Thread({ loop() }, "usbdisplay-receiver").apply { start() }
    }

    fun stop() {
        running = false
        connection?.close()  // unblocks the read
        thread?.interrupt()
        thread?.join(2000)
        thread = null
    }

    private fun loop() {
        ui(WAITING)
        while (running) {
            try {
                Connection.open().use { c ->
                    connection = c
                    session(c)
                }
            } catch (_: IOException) {
                // laptop not there yet, or the connection dropped
            }
            connection = null
            if (!running) break
            ui(WAITING)
            try {
                Thread.sleep(RETRY_MS)
            } catch (_: InterruptedException) {
                break
            }
        }
    }

    private fun session(c: Connection) {
        val input = DataInputStream(BufferedInputStream(c.input, 1 shl 16))
        val stats = Stats()
        var decoder: VideoDecoder? = null
        var buf = ByteArray(1 shl 20)
        var size = ""
        try {
            while (running) {
                val type = input.readUnsignedByte()
                val flags = input.readUnsignedByte()
                input.readUnsignedShort()
                val len = input.readInt()
                val pts = input.readLong()
                if (len < 0 || len > Protocol.MAX_MESSAGE) throw IOException("bad message length $len")
                if (len > buf.size) buf = ByteArray(len)
                input.readFully(buf, 0, len)
                val arrived = System.nanoTime()

                when (type) {
                    Protocol.MSG_CONFIG -> {
                        val bb = ByteBuffer.wrap(buf, 0, len)
                        val w = bb.int
                        val h = bb.int
                        val codec = bb.get().toInt()
                        decoder?.release()
                        decoder = VideoDecoder(surface, w, h, codec, stats) {
                            try {
                                c.send(Protocol.MSG_KEYFRAME_REQUEST)
                            } catch (_: IOException) {
                            }
                        }
                        size = "${w}×$h"
                        listener.onStreamSize(w, h)
                        ui("Connected via ${c.transport} · $size ${decoder.codecName}\nWaiting for first frame…")
                    }
                    Protocol.MSG_FRAME ->
                        decoder?.submit(buf, len, pts, flags and Protocol.FLAG_KEY != 0, arrived)
                    Protocol.MSG_PING -> c.send(Protocol.MSG_PONG, buf.copyOf(len))
                    Protocol.MSG_CURSOR -> {
                        // The laptop sends the pointer position separately and the tablet
                        // draws the cursor: GNOME 50 doesn't draw it into virtual monitors.
                        val bb = ByteBuffer.wrap(buf, 0, len)
                        val x = bb.int
                        val y = bb.int
                        val cursorSize = bb.short.toInt() and 0xFFFF
                        val visible = bb.get().toInt() != 0
                        listener.onCursor(x, y, cursorSize, visible)
                    }
                }

                stats.poll()?.let { report ->
                    report.put("transport", c.transport)
                    report.put("decoder", decoder?.description ?: "none")
                    Connection.unixError?.let { report.put("unix_error", it) }
                    c.send(Protocol.MSG_STATS, report.toString().toByteArray())
                    ui(overlayText(report, c.transport, size, decoder))
                }
            }
        } finally {
            listener.onCursor(0, 0, 0, false)
            decoder?.release()
        }
    }

    private fun overlayText(r: org.json.JSONObject, transport: String, size: String, d: VideoDecoder?): String {
        fun ms(key: String) = r.optDouble(key, -1.0).let { if (it < 0) "–" else String.format(Locale.US, "%.1f ms", it) }
        return String.format(
            Locale.US,
            "USB Display · %s %s · via %s\n%.0f fps · %.1f Mbps · dropped %d\n" +
                "decode %s (p95 %s) after arrival\n%s\n(tap to hide)",
            size, d?.codecName ?: "", transport,
            r.optDouble("decoded_fps"), r.optDouble("mbps"), r.optInt("dropped"),
            ms("decode_ms"), ms("decode_p95_ms"),
            d?.description ?: "",
        )
    }

    companion object {
        private const val RETRY_MS = 500L
        private const val WAITING =
            "USB Display\nWaiting for the laptop…\nRun: python3 host/streamer.py\n(tap to hide)"
    }
}
