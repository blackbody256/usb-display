package dev.usbdisplay

import android.net.LocalSocket
import android.net.LocalSocketAddress
import java.io.BufferedOutputStream
import java.io.Closeable
import java.io.DataOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket

/**
 * Wire format shared with host/streamer.py (see protocol.md).
 * Every message: 16-byte big-endian header [type u8][flags u8][reserved u16][length u32][pts_us u64] + payload.
 */
object Protocol {
    const val HEADER_SIZE = 16

    // laptop → tablet
    const val MSG_CONFIG = 1   // payload: width u32, height u32, codec u8
    const val MSG_FRAME = 2    // payload: one encoded access unit (Annex-B)
    const val MSG_PING = 3     // payload: 8 bytes, echoed back as PONG
    const val MSG_CURSOR = 7   // payload: x i32, y i32 (stream pixels), size u16, visible u8

    // tablet → laptop
    const val MSG_PONG = 4
    const val MSG_STATS = 5             // payload: UTF-8 JSON
    const val MSG_KEYFRAME_REQUEST = 6  // decoder needs a fresh keyframe

    const val FLAG_KEY = 1

    const val CODEC_H264 = 0
    const val CODEC_HEVC = 1

    const val SOCKET_NAME = "usbdisplay"  // adb reverse localabstract:usbdisplay tcp:27183
    const val TCP_PORT = 27183            // adb reverse tcp:27183 tcp:27183
    const val MAX_MESSAGE = 32 shl 20
}

/**
 * One connection to the laptop through `adb reverse`. Tries the Unix socket first
 * (no Nagle / delayed-ACK stalls on the tablet's loopback), then falls back to TCP.
 */
class Connection private constructor(
    val input: InputStream,
    output: OutputStream,
    private val closeable: Closeable,
    val transport: String,
) : Closeable {
    private val out = DataOutputStream(BufferedOutputStream(output, 8192))

    @Synchronized
    fun send(type: Int, payload: ByteArray = EMPTY, flags: Int = 0, pts: Long = 0) {
        out.writeByte(type)
        out.writeByte(flags)
        out.writeShort(0)
        out.writeInt(payload.size)
        out.writeLong(pts)
        out.write(payload)
        out.flush()
    }

    override fun close() {
        try {
            closeable.close()
        } catch (_: IOException) {
        }
    }

    companion object {
        private val EMPTY = ByteArray(0)

        /** Why the Unix socket couldn't be used, if it couldn't (shown in the overlay). */
        @Volatile
        var unixError: String? = null
            private set

        fun open(): Connection {
            val local = LocalSocket()
            try {
                local.connect(LocalSocketAddress(Protocol.SOCKET_NAME, LocalSocketAddress.Namespace.ABSTRACT))
                unixError = null
                return Connection(local.inputStream, local.outputStream, local, "unix socket")
            } catch (e: IOException) {
                unixError = e.message
                try {
                    local.close()
                } catch (_: IOException) {
                }
            }
            val tcp = Socket()
            try {
                tcp.tcpNoDelay = true
                tcp.connect(InetSocketAddress("127.0.0.1", Protocol.TCP_PORT), 1000)
            } catch (e: IOException) {
                tcp.close()
                throw e
            }
            return Connection(tcp.getInputStream(), tcp.getOutputStream(), tcp, "tcp")
        }
    }
}
