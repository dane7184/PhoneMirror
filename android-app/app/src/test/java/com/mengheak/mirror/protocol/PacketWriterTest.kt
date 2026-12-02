package com.mengheak.mirror.protocol

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.EOFException

/** Byte-level checks against docs/PROTOCOL.md. */
class PacketWriterTest {

    private fun bytes(vararg values: Int) = ByteArray(values.size) { values[it].toByte() }

    @Test
    fun requestKeyframeMatchesTheWorkedExampleInTheProtocolDoc() {
        val packet = PacketWriter.control("request_keyframe")
        val header = bytes(0x03, 0x00, 0, 0, 0, 0, 0, 0, 0, 0, 0x00, 0x00, 0x00, 0x1A)
        assertArrayEquals(header, packet.copyOfRange(0, 14))
        assertEquals("{\"cmd\":\"request_keyframe\"}", String(packet, 14, packet.size - 14, Charsets.UTF_8))
        assertEquals(14 + 26, packet.size)
    }

    @Test
    fun videoFrameHeaderIsBigEndianWithKeyframeFlag() {
        val payload = bytes(0, 0, 0, 1, 0x65, 0xAA)
        val packet = PacketWriter.videoFrame(payload, ptsUs = 0x0102030405060708, keyframe = true)
        val header = bytes(0x01, 0x01, 1, 2, 3, 4, 5, 6, 7, 8, 0, 0, 0, 6)
        assertArrayEquals(header + payload, packet)
        assertEquals(0, PacketWriter.videoFrame(payload, ptsUs = 1, keyframe = false)[1].toInt())
    }

    @Test
    fun videoConfigHasTypeZeroAndNoFlagsOrPts() {
        val config = bytes(0, 0, 0, 1, 0x67, 1, 0, 0, 0, 1, 0x68, 2)
        val packet = PacketWriter.videoConfig(config)
        assertArrayEquals(bytes(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 12) + config, packet)
    }

    @Test
    fun packetCanCopyASliceOfABuffer() {
        val packet = PacketWriter.packet(Protocol.TYPE_VIDEO_FRAME, bytes(9, 9, 1, 2, 3, 9), offset = 2, length = 3)
        assertEquals(3, packet[13].toInt())
        assertArrayEquals(bytes(1, 2, 3), packet.copyOfRange(14, 17))
    }

    @Test
    fun handshakeIsLengthPrefixedJsonWithEveryRequiredField() {
        val hello = ClientHello("Pixel \"7\" ទូរស័ព្ទ", 1088, 2400, 30, 8_000_000)
        val message = PacketWriter.handshake(hello.toJson())
        val parsed = PacketReader.readHandshake(ByteArrayInputStream(message))
        assertEquals(message.size - 4, (message[2].toInt() and 0xFF shl 8) or (message[3].toInt() and 0xFF))
        assertEquals(1, parsed.getInt("version"))
        assertEquals("Pixel \"7\" ទូរស័ព្ទ", parsed.getString("device"))
        assertEquals(1088, parsed.getInt("width"))
        assertEquals(2400, parsed.getInt("height"))
        assertEquals(30, parsed.getInt("fps"))
        assertEquals(8_000_000, parsed.getInt("bitrate"))
        assertEquals("h264", parsed.getString("codec"))
        assertFalse(parsed.getBoolean("audio"))
        assertEquals(8, parsed.length())
    }

    @Test
    fun controlFieldsRoundTripThroughTheReader() {
        val wire = PacketWriter.control("rotate", mapOf("width" to 2400, "height" to 1088, "rotation" to 90))
        val packet = PacketReader.readPacket(ByteArrayInputStream(wire))
        assertEquals(Protocol.TYPE_CONTROL, packet.type)
        assertEquals(0, packet.flags)
        assertEquals(0L, packet.pts)
        val message = PacketReader.parseControl(packet.payload)
        assertEquals("rotate", message.getString("cmd"))
        assertEquals(2400, message.getInt("width"))
        assertEquals(90, message.getInt("rotation"))
    }

    @Test
    fun readerReadsConsecutivePackets() {
        val wire = PacketWriter.control("ping", mapOf("t" to 123456L)) + PacketWriter.control("stop")
        val input = ByteArrayInputStream(wire)
        assertEquals(123456L, PacketReader.parseControl(PacketReader.readPacket(input).payload).getLong("t"))
        assertEquals("stop", PacketReader.parseControl(PacketReader.readPacket(input).payload).getString("cmd"))
        assertThrows(EOFException::class.java) { PacketReader.readPacket(input) }
    }

    @Test
    fun readerRejectsMalformedData() {
        fun read(vararg header: Int) = PacketReader.readPacket(ByteArrayInputStream(bytes(*header)))
        assertThrows(MirrorProtocolException::class.java) { read(9, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) }
        assertThrows(MirrorProtocolException::class.java) { read(3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x7F, 0, 0, 0) }
        assertThrows(MirrorProtocolException::class.java) { read(3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF) }
        assertThrows(EOFException::class.java) { read(3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 1, 2) }
        assertThrows(MirrorProtocolException::class.java) { PacketReader.parseControl("[1]".toByteArray()) }
        assertThrows(MirrorProtocolException::class.java) { PacketReader.parseControl("{\"cmd\":5}".toByteArray()) }
        assertThrows(MirrorProtocolException::class.java) { PacketReader.parseControl("nonsense".toByteArray()) }
        assertThrows(MirrorProtocolException::class.java) {
            PacketReader.readHandshake(ByteArrayInputStream(bytes(0, 0, 0, 0)))
        }
        assertTrue(JSONObject(ClientHello("a", 16, 16, 1, 1).toJson()).has("device"))
    }
}
