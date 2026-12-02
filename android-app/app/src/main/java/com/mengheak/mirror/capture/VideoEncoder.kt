package com.mengheak.mirror.capture

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import android.view.Surface
import kotlin.math.max

/**
 * H.264 hardware encoder fed from a Surface (the virtual display draws into it).
 *
 * Output arrives on the encoder's own thread through [Listener]: one `onConfig` (SPS + PPS)
 * after every [start], then one `onFrame` per access unit. Timestamps never go backwards,
 * also across restarts.
 */
class VideoEncoder(
    private val bitrate: Int,
    private val fps: Int,
    private val listener: Listener,
) {
    /** Called on the encoder thread. Must not block. */
    interface Listener {
        fun onConfig(config: ByteArray)
        fun onFrame(ptsUs: Long, keyframe: Boolean, data: ByteArray)
        fun onEncoderError(error: Exception)
    }

    private val thread = HandlerThread("mirror-encoder").apply { start() }
    private val handler = Handler(thread.looper)

    @Volatile private var codec: MediaCodec? = null
    private var inputSurface: Surface? = null
    private var lastPtsUs = -1L // encoder thread only

    /**
     * Starts encoding at [width] x [height] (multiples of 16) and returns the Surface to draw
     * into. Calling it again restarts the encoder at a new size, e.g. after a rotation.
     *
     * Throws if the device has no encoder that accepts this size.
     */
    fun start(width: Int, height: Int): Surface {
        stopCodec()
        val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, KEYFRAME_INTERVAL_SECONDS)
            // A still screen produces no new frames. Repeating the last one keeps the stream
            // (and a recording's timeline) going.
            setLong(MediaFormat.KEY_REPEAT_PREVIOUS_FRAME_AFTER, REPEAT_FRAME_AFTER_US)
            // The display may refresh faster than the chosen frame rate (90/120 Hz screens).
            setFloat(MediaFormat.KEY_MAX_FPS_TO_ENCODER, fps.toFloat())
            setInteger(MediaFormat.KEY_PRIORITY, 0) // real time
        }
        val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        try {
            codec.setCallback(Callback(), handler)
            codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            val surface = codec.createInputSurface()
            this.codec = codec
            codec.start()
            inputSurface = surface
            Log.i(TAG, "encoder started: ${width}x$height, $fps fps, $bitrate bps (${codec.name})")
            return surface
        } catch (e: Exception) {
            this.codec = null
            codec.release()
            throw e
        }
    }

    /** Asks for a keyframe as soon as possible. Safe from any thread. */
    fun requestKeyframe() {
        val codec = codec ?: return
        try {
            codec.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) })
        } catch (e: IllegalStateException) {
            Log.w(TAG, "keyframe request ignored: the encoder is not running")
        }
    }

    /** Stops encoding and ends the encoder thread. The object cannot be used afterwards. */
    fun release() {
        stopCodec()
        thread.quitSafely()
    }

    private fun stopCodec() {
        val codec = codec ?: return
        this.codec = null
        try {
            codec.stop()
        } catch (e: IllegalStateException) {
            Log.w(TAG, "encoder was already stopped", e)
        }
        codec.release()
        inputSurface?.release()
        inputSurface = null
    }

    private inner class Callback : MediaCodec.Callback() {

        override fun onInputBufferAvailable(codec: MediaCodec, index: Int) {
            // Not used: input comes from the Surface.
        }

        override fun onOutputBufferAvailable(codec: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
            if (codec !== this@VideoEncoder.codec) return // left over from before a restart
            try {
                val buffer = codec.getOutputBuffer(index)
                if (buffer != null && info.size > 0) {
                    val data = ByteArray(info.size)
                    buffer.position(info.offset)
                    buffer.limit(info.offset + info.size)
                    buffer.get(data)
                    if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                        listener.onConfig(data)
                    } else {
                        val pts = max(info.presentationTimeUs, lastPtsUs + 1)
                        lastPtsUs = pts
                        listener.onFrame(pts, info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0, data)
                    }
                }
                codec.releaseOutputBuffer(index, false)
            } catch (e: IllegalStateException) {
                // The encoder was stopped while this callback was waiting to run.
                Log.d(TAG, "output buffer dropped: ${e.message}")
            }
        }

        override fun onError(codec: MediaCodec, e: MediaCodec.CodecException) {
            if (codec !== this@VideoEncoder.codec) return
            Log.e(TAG, "encoder error", e)
            listener.onEncoderError(e)
        }

        override fun onOutputFormatChanged(codec: MediaCodec, format: MediaFormat) {
            // SPS/PPS are taken from the BUFFER_FLAG_CODEC_CONFIG buffer instead.
        }
    }

    private companion object {
        const val TAG = "VideoEncoder"
        const val KEYFRAME_INTERVAL_SECONDS = 1
        const val REPEAT_FRAME_AFTER_US = 100_000L
    }
}
