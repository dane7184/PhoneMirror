package com.mengheak.mirror.protocol

import org.json.JSONObject

/** Constants of the PhoneMirror wire protocol, version 1 (docs/PROTOCOL.md). */
object Protocol {
    const val VERSION = 1
    const val DEFAULT_PORT = 47800
    const val HEADER_SIZE = 14
    const val MAX_PAYLOAD = 8 * 1024 * 1024
    const val MAX_HANDSHAKE = 65536

    const val TYPE_VIDEO_CONFIG = 0
    const val TYPE_VIDEO_FRAME = 1
    const val TYPE_AUDIO_FRAME = 2
    const val TYPE_CONTROL = 3

    const val FLAG_KEYFRAME = 0x01
}

/** The handshake message the phone sends first. */
data class ClientHello(
    val device: String,
    val width: Int,
    val height: Int,
    val fps: Int,
    val bitrate: Int,
) {
    fun toJson(): String = JSONObject()
        .put("version", Protocol.VERSION)
        .put("device", device)
        .put("width", width)
        .put("height", height)
        .put("fps", fps)
        .put("bitrate", bitrate)
        .put("codec", "h264")
        .put("audio", false)
        .toString()
}

/**
 * Encodes handshake messages and packets. Pure Kotlin (org.json only), so it is unit-tested
 * on the JVM. All integers are big-endian.
 */
object PacketWriter {

    /** `uint32 length` followed by the UTF-8 JSON. */
    fun handshake(json: String): ByteArray {
        val body = json.toByteArray(Charsets.UTF_8)
        require(body.size in 1..Protocol.MAX_HANDSHAKE) { "handshake of ${body.size} bytes" }
        val out = ByteArray(4 + body.size)
        putInt(out, 0, body.size)
        body.copyInto(out, 4)
        return out
    }

    /** One packet: the 14-byte header followed by `length` bytes of [payload] from [offset]. */
    fun packet(
        type: Int,
        payload: ByteArray,
        offset: Int = 0,
        length: Int = payload.size - offset,
        pts: Long = 0,
        flags: Int = 0,
    ): ByteArray {
        require(length in 0..Protocol.MAX_PAYLOAD) { "payload of $length bytes" }
        val out = ByteArray(Protocol.HEADER_SIZE + length)
        out[0] = type.toByte()
        out[1] = flags.toByte()
        putLong(out, 2, pts)
        putInt(out, 10, length)
        payload.copyInto(out, Protocol.HEADER_SIZE, offset, offset + length)
        return out
    }

    /** VIDEO_CONFIG: SPS + PPS in Annex-B format. */
    fun videoConfig(config: ByteArray): ByteArray = packet(Protocol.TYPE_VIDEO_CONFIG, config)

    /** VIDEO_FRAME: one Annex-B access unit. [ptsUs] is in microseconds. */
    fun videoFrame(data: ByteArray, ptsUs: Long, keyframe: Boolean): ByteArray = packet(
        Protocol.TYPE_VIDEO_FRAME,
        data,
        pts = ptsUs,
        flags = if (keyframe) Protocol.FLAG_KEYFRAME else 0,
    )

    /** CONTROL: `{"cmd": cmd, ...fields}`. Field values must be strings, numbers or booleans. */
    fun control(cmd: String, fields: Map<String, Any> = emptyMap()): ByteArray {
        val json = JSONObject().put("cmd", cmd)
        for ((key, value) in fields) json.put(key, value)
        return packet(Protocol.TYPE_CONTROL, json.toString().toByteArray(Charsets.UTF_8))
    }

    private fun putInt(out: ByteArray, at: Int, value: Int) {
        for (i in 0 until 4) out[at + i] = (value ushr (24 - 8 * i)).toByte()
    }

    private fun putLong(out: ByteArray, at: Int, value: Long) {
        for (i in 0 until 8) out[at + i] = (value ushr (56 - 8 * i)).toByte()
    }
}
