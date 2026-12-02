package com.mengheak.mirror.protocol

import org.json.JSONException
import org.json.JSONObject
import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream

/** The laptop sent data that violates the protocol. The connection must be closed. */
class MirrorProtocolException(message: String) : IOException(message)

/** One packet received from the laptop. */
class Packet(val type: Int, val flags: Int, val pts: Long, val payload: ByteArray)

/**
 * Decodes what the laptop sends: its handshake reply and CONTROL packets. Pure Kotlin.
 *
 * The read functions block. They throw [java.io.EOFException] when the connection closes
 * and [MirrorProtocolException] on malformed data.
 */
object PacketReader {

    /** Reads one handshake message (`uint32 length` + JSON object). */
    fun readHandshake(input: InputStream): JSONObject {
        val data = DataInputStream(input)
        val length = data.readInt()
        if (length !in 1..Protocol.MAX_HANDSHAKE) {
            throw MirrorProtocolException("handshake length $length is out of range")
        }
        val body = ByteArray(length)
        data.readFully(body)
        return parseObject(body, "handshake")
    }

    /** Reads one packet (14-byte header + payload). */
    fun readPacket(input: InputStream): Packet {
        val data = DataInputStream(input)
        val type = data.readUnsignedByte()
        val flags = data.readUnsignedByte()
        val pts = data.readLong()
        val length = data.readInt()
        if (type !in Protocol.TYPE_VIDEO_CONFIG..Protocol.TYPE_CONTROL) {
            throw MirrorProtocolException("unknown packet type $type")
        }
        if (length !in 0..Protocol.MAX_PAYLOAD) {
            throw MirrorProtocolException("payload length $length is out of range")
        }
        val payload = ByteArray(length)
        data.readFully(payload)
        return Packet(type, flags, pts, payload)
    }

    /** Parses a CONTROL payload. The result always has a string `"cmd"`. */
    fun parseControl(payload: ByteArray): JSONObject {
        val message = parseObject(payload, "CONTROL payload")
        if (message.opt("cmd") !is String) {
            throw MirrorProtocolException("CONTROL payload has no string \"cmd\"")
        }
        return message
    }

    private fun parseObject(bytes: ByteArray, what: String): JSONObject = try {
        JSONObject(String(bytes, Charsets.UTF_8))
    } catch (e: JSONException) {
        throw MirrorProtocolException("$what is not a JSON object: ${e.message}")
    }
}
