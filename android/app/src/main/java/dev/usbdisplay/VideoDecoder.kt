package dev.usbdisplay

import android.media.MediaCodec
import android.media.MediaCodecInfo.CodecCapabilities
import android.media.MediaFormat
import android.util.Log
import android.view.Surface
import java.nio.ByteBuffer
import java.util.concurrent.ConcurrentHashMap

/**
 * Hardware decoder rendering straight to the SurfaceView. Starts on the first keyframe
 * (its SPS/PPS become the codec config) and renders each frame as soon as it's decoded.
 */
class VideoDecoder(
    private val surface: Surface,
    private val width: Int,
    private val height: Int,
    private val codecType: Int,
    private val stats: Stats,
    private val requestKeyframe: () -> Unit,
) {
    private val mime =
        if (codecType == Protocol.CODEC_HEVC) MediaFormat.MIMETYPE_VIDEO_HEVC else MediaFormat.MIMETYPE_VIDEO_AVC
    private val arrival = ConcurrentHashMap<Long, Long>()  // pts → arrival time (ns)

    @Volatile
    private var codec: MediaCodec? = null
    private var drainThread: Thread? = null

    @Volatile
    private var draining = false

    /** Decoder name and whether it advertises low-latency mode, once started. */
    @Volatile
    var description: String = "waiting for keyframe"
        private set

    val codecName: String get() = if (codecType == Protocol.CODEC_HEVC) "HEVC" else "H.264"

    /** Called on the receiver thread for every FRAME message. */
    fun submit(data: ByteArray, len: Int, pts: Long, key: Boolean, arrivedNs: Long) {
        var c = codec
        if (c == null) {
            if (!key) {
                stats.onDropped()  // can't start mid-GOP
                return
            }
            c = try {
                start(data, len)
            } catch (e: Exception) {
                Log.e(TAG, "decoder start failed", e)
                description = "decoder start failed: ${e.message}"
                requestKeyframe()
                return
            }
        }
        try {
            val index = c.dequeueInputBuffer(INPUT_TIMEOUT_US)
            if (index < 0) {
                // Decoder is backed up. Losing this frame corrupts the following ones,
                // so ask for a keyframe to resynchronise.
                stats.onDropped()
                requestKeyframe()
                return
            }
            c.getInputBuffer(index)!!.apply {
                clear()
                put(data, 0, len)
            }
            if (arrival.size > 256) arrival.clear()  // entries for frames never decoded
            arrival[pts] = arrivedNs
            c.queueInputBuffer(index, 0, len, pts, 0)
            stats.onReceived(len)
        } catch (e: IllegalStateException) {  // includes MediaCodec.CodecException
            Log.e(TAG, "decoder error, restarting", e)
            release()
            requestKeyframe()
        }
    }

    private fun start(data: ByteArray, len: Int): MediaCodec {
        val format = MediaFormat.createVideoFormat(mime, width, height).apply {
            NalUnits.codecConfig(data, len, codecType).forEachIndexed { i, csd ->
                setByteBuffer("csd-$i", csd)
            }
            setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
            setInteger(MediaFormat.KEY_PRIORITY, 0)  // real-time
            // Qualcomm extensions (ignored by other vendors): low-latency mode, and output in
            // decode order instead of waiting for the DPB (2 frames here) to fill.
            setInteger("vendor.qti-ext-dec-low-latency.enable", 1)
            setInteger("vendor.qti-ext-dec-picture-order.enable", 1)
        }
        val c = MediaCodec.createDecoderByType(mime)
        c.configure(format, surface, null, 0)
        c.start()

        val lowLatency = c.codecInfo.getCapabilitiesForType(mime)
            .isFeatureSupported(CodecCapabilities.FEATURE_LowLatency)
        description = "${c.name} (low-latency ${if (lowLatency) "yes" else "not advertised"})"
        codec = c
        draining = true
        drainThread = Thread({ drain(c) }, "usbdisplay-decoder-out").apply { start() }
        return c
    }

    private fun drain(c: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (draining) {
            val index = try {
                c.dequeueOutputBuffer(info, OUTPUT_TIMEOUT_US)
            } catch (e: IllegalStateException) {
                break
            }
            if (index >= 0) {
                arrival.remove(info.presentationTimeUs)?.let { stats.onDecoded(System.nanoTime() - it) }
                c.releaseOutputBuffer(index, true)  // show it now
            }
        }
    }

    fun release() {
        draining = false
        drainThread?.join(500)
        drainThread = null
        codec?.let {
            try {
                it.stop()
            } catch (_: IllegalStateException) {
            }
            it.release()
        }
        codec = null
        arrival.clear()
        description = "waiting for keyframe"
    }

    companion object {
        private const val TAG = "UsbDisplay"
        private const val INPUT_TIMEOUT_US = 100_000L
        private const val OUTPUT_TIMEOUT_US = 50_000L
    }
}

/** Minimal Annex-B parsing: pull the parameter sets out of a keyframe. */
object NalUnits {
    /** (start, end, headerIndex) of each NAL unit, start/end including the start code. */
    private fun units(d: ByteArray, len: Int): List<Triple<Int, Int, Int>> {
        val starts = ArrayList<Pair<Int, Int>>()  // (start code position, header index)
        var i = 0
        while (i + 3 <= len) {
            if (d[i].toInt() == 0 && d[i + 1].toInt() == 0) {
                if (d[i + 2].toInt() == 1) {
                    starts.add(i to i + 3); i += 3; continue
                }
                if (i + 4 <= len && d[i + 2].toInt() == 0 && d[i + 3].toInt() == 1) {
                    starts.add(i to i + 4); i += 4; continue
                }
            }
            i++
        }
        return starts.mapIndexed { n, (pos, hdr) ->
            Triple(pos, if (n + 1 < starts.size) starts[n + 1].first else len, hdr)
        }
    }

    /** csd-0/csd-1 for H.264 (SPS, PPS) or csd-0 for HEVC (VPS+SPS+PPS). */
    fun codecConfig(d: ByteArray, len: Int, codec: Int): List<ByteBuffer> {
        val all = units(d, len)
        fun pick(type: Int): ByteArray? {
            val u = all.firstOrNull { (_, _, hdr) ->
                val t = if (codec == Protocol.CODEC_HEVC) (d[hdr].toInt() shr 1) and 0x3F else d[hdr].toInt() and 0x1F
                t == type
            } ?: return null
            return d.copyOfRange(u.first, u.second)
        }
        return if (codec == Protocol.CODEC_HEVC) {
            val parts = listOf(32, 33, 34).map { pick(it) ?: error("keyframe has no HEVC parameter set $it") }
            listOf(ByteBuffer.wrap(parts.reduce { a, b -> a + b }))
        } else {
            val sps = pick(7) ?: error("keyframe has no SPS")
            val pps = pick(8) ?: error("keyframe has no PPS")
            listOf(ByteBuffer.wrap(sps), ByteBuffer.wrap(pps))
        }
    }
}
