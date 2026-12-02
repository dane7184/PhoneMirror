package com.mengheak.mirror.network

import com.mengheak.mirror.protocol.ClientHello
import com.mengheak.mirror.protocol.Packet
import com.mengheak.mirror.protocol.PacketReader
import com.mengheak.mirror.protocol.PacketWriter
import com.mengheak.mirror.protocol.Protocol
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** StreamClient against a small fake laptop on loopback. */
class StreamClientTest {

    private val server = ServerSocket(0, 1, InetAddress.getLoopbackAddress())
    private val hello = ClientHello("TestPhone", 640, 368, 30, 1_000_000)
    private var laptop: Socket? = null

    private class Events : StreamClient.Listener {
        val connected = CountDownLatch(1)
        val closed = CountDownLatch(1)
        val keyframeRequests = AtomicInteger()
        val closes = LinkedBlockingQueue<Pair<String, Boolean>>()

        override fun onConnected() = connected.countDown()
        override fun onKeyframeNeeded() { keyframeRequests.incrementAndGet() }
        override fun onClosed(reason: String, isError: Boolean) {
            closes.add(reason to isError)
            closed.countDown()
        }

        fun awaitClose(): Pair<String, Boolean> {
            assertTrue("not closed in time", closed.await(5, TimeUnit.SECONDS))
            return closes.peek()!!
        }
    }

    @After
    fun tearDown() {
        laptop?.close()
        server.close()
    }

    private fun client(events: Events, capacity: Int = 60, idleTimeoutMs: Int = 10_000) = StreamClient(
        "127.0.0.1", server.localPort, hello, events,
        connectTimeoutMs = 2_000, idleTimeoutMs = idleTimeoutMs, queueCapacity = capacity,
    )

    /** Accepts the phone, checks its hello and sends [reply]. */
    private fun accept(reply: String = "{\"ok\":true,\"server\":\"PhoneMirror-Desktop\",\"version\":1}"): Socket {
        val socket = server.accept()
        socket.soTimeout = 5_000
        laptop = socket
        val received = PacketReader.readHandshake(socket.getInputStream())
        assertEquals("TestPhone", received.getString("device"))
        assertEquals(1, received.getInt("version"))
        socket.getOutputStream().write(PacketWriter.handshake(reply))
        return socket
    }

    private fun connect(events: Events, capacity: Int = 60): Pair<StreamClient, Socket> {
        val client = client(events, capacity)
        client.start()
        val socket = accept()
        assertTrue(events.connected.await(5, TimeUnit.SECONDS))
        return client to socket
    }

    private fun read(socket: Socket): Packet = PacketReader.readPacket(socket.getInputStream())

    private fun control(packet: Packet): JSONObject {
        assertEquals(Protocol.TYPE_CONTROL, packet.type)
        return PacketReader.parseControl(packet.payload)
    }

    @Test
    fun sendsConfigThenFramesInOrder() {
        val events = Events()
        val (client, socket) = connect(events)
        client.sendConfig(byteArrayOf(0, 0, 0, 1, 0x67))
        assertTrue(client.sendFrame(1_000, true, byteArrayOf(1)))
        assertTrue(client.sendFrame(34_333, false, byteArrayOf(2, 3)))

        val config = read(socket)
        assertEquals(Protocol.TYPE_VIDEO_CONFIG, config.type)
        assertEquals(5, config.payload.size)
        val key = read(socket)
        assertEquals(Protocol.TYPE_VIDEO_FRAME, key.type)
        assertEquals(Protocol.FLAG_KEYFRAME, key.flags)
        assertEquals(1_000L, key.pts)
        val delta = read(socket)
        assertEquals(0, delta.flags)
        assertEquals(34_333L, delta.pts)
        assertEquals(2, delta.payload.size)

        client.close("user")
        val stop = control(read(socket))
        assertEquals("stop", stop.getString("cmd"))
        assertEquals("user", stop.getString("reason"))
        assertEquals("user" to false, events.awaitClose())
        assertEquals(-1, socket.getInputStream().read()) // and the socket is closed
        assertEquals(2L, client.framesSent)
        assertEquals(0L, client.framesDropped)
    }

    @Test
    fun answersPingAndForwardsKeyframeRequests() {
        val events = Events()
        val (client, socket) = connect(events)
        val out = socket.getOutputStream()
        out.write(PacketWriter.control("ping", mapOf("t" to 123456L)))
        out.write(PacketWriter.control("some_future_command", mapOf("x" to 1)))
        out.write(PacketWriter.control("request_keyframe"))
        val pong = control(read(socket))
        assertEquals("pong", pong.getString("cmd"))
        assertEquals(123456L, pong.getLong("t"))
        val deadline = System.nanoTime() + 5_000_000_000
        while (events.keyframeRequests.get() == 0 && System.nanoTime() < deadline) Thread.sleep(5)
        assertEquals(1, events.keyframeRequests.get())
        client.close("done")
        events.awaitClose()
    }

    @Test
    fun laptopStopEndsTheSessionWithoutAnError() {
        val events = Events()
        val (_, socket) = connect(events)
        socket.getOutputStream().write(PacketWriter.control("stop", mapOf("reason" to "desktop app closed")))
        val (reason, isError) = events.awaitClose()
        assertTrue(reason, reason.contains("desktop app closed"))
        assertFalse(isError)
    }

    @Test
    fun droppedConnectionIsAnError() {
        val events = Events()
        val (client, socket) = connect(events)
        socket.close()
        val (reason, isError) = events.awaitClose()
        assertTrue(reason, isError)
        assertFalse(client.sendFrame(1, true, byteArrayOf(1))) // nothing is queued afterwards
        assertEquals(1, events.closes.size)
    }

    @Test
    fun videoFromTheLaptopIsAProtocolError() {
        val events = Events()
        val (_, socket) = connect(events)
        socket.getOutputStream().write(PacketWriter.videoConfig(byteArrayOf(1)))
        val (reason, isError) = events.awaitClose()
        assertTrue(reason, reason.startsWith("Protocol error") && isError)
    }

    @Test
    fun silentLaptopTimesOut() {
        val events = Events()
        val client = client(events, idleTimeoutMs = 300)
        client.start()
        accept()
        assertEquals("The laptop stopped responding" to true, events.awaitClose())
    }

    @Test
    fun refusedHandshakeReportsTheLaptopsReason() {
        val events = Events()
        client(events).start()
        accept("{\"ok\":false,\"error\":\"busy: already mirroring Pixel 7\"}")
        val (reason, isError) = events.awaitClose()
        assertTrue(reason, reason.contains("busy: already mirroring Pixel 7") && isError)
        assertEquals(1L, events.connected.count) // onConnected was never called
    }

    @Test
    fun nothingListeningGivesAHelpfulError() {
        val port = server.localPort
        server.close()
        val events = Events()
        StreamClient("127.0.0.1", port, hello, events, connectTimeoutMs = 2_000).start()
        val (reason, isError) = events.awaitClose()
        assertTrue(reason, reason.startsWith("Cannot reach the laptop at 127.0.0.1:$port") && isError)
    }

    @Test
    fun closeWhileConnectingReportsTheRequestedReason() {
        val events = Events()
        val client = client(events)
        client.start()
        client.close("cancelled") // the fake laptop never answers the handshake
        assertEquals("cancelled" to false, events.awaitClose())
        client.close("again")
        Thread.sleep(50)
        assertEquals(1, events.closes.size)
    }

    @Test
    fun framesBeforeTheConnectionAreDropped() {
        val events = Events()
        val client = client(events)
        assertFalse(client.sendFrame(1, true, byteArrayOf(1)))
        client.close("x")
    }

    /**
     * A laptop that stops reading: the queue fills, then frames are dropped up to the next
     * keyframe, the config still gets through, and what arrives is decodable (no frame
     * follows a gap unless it is a keyframe).
     */
    @Test
    fun fullQueueDropsUntilTheNextKeyframeAndNeverBlocks() {
        val events = Events()
        val capacity = 8
        val (client, socket) = connect(events, capacity)
        val big = ByteArray(1024 * 1024) // large enough to fill the socket buffers quickly
        client.sendConfig(byteArrayOf(0, 0, 0, 1, 0x67))
        var pts = 0L
        val accepted = ArrayList<Long>()
        fun send(keyframe: Boolean): Boolean {
            pts += 1
            val startedAt = System.nanoTime()
            val ok = client.sendFrame(pts, keyframe, big)
            assertTrue("sendFrame blocked", System.nanoTime() - startedAt < 500_000_000)
            if (ok) accepted += pts
            return ok
        }
        assertTrue(send(true))
        var sent = 1
        while (send(false)) check(++sent < 500) { "the queue never filled" }
        assertEquals(1, events.keyframeRequests.get()) // asked once, at the first drop
        assertFalse(send(false)) // still dropping: this frame depends on the dropped one
        assertFalse(send(false))
        assertEquals(1, events.keyframeRequests.get())
        client.sendConfig(byteArrayOf(0, 0, 0, 1, 0x67, 0x42)) // e.g. a rotation: must not be lost
        assertTrue(send(true)) // the keyframe replaces the queued backlog
        assertTrue(send(false))
        assertTrue(client.framesDropped >= 3)

        // Now the laptop reads everything.
        val received = ArrayList<Packet>()
        val lastPts = pts
        while (received.lastOrNull()?.pts != lastPts) received += read(socket)
        val configs = received.filter { it.type == Protocol.TYPE_VIDEO_CONFIG }
        assertEquals(listOf(5, 6), configs.map { it.payload.size })
        val frames = received.filter { it.type == Protocol.TYPE_VIDEO_FRAME }
        assertTrue(frames.all { it.pts in accepted })
        for ((previous, frame) in frames.zipWithNext()) {
            assertTrue(frame.pts > previous.pts)
            val contiguous = frame.pts == previous.pts + 1
            assertTrue("frame ${frame.pts} follows a gap", contiguous || frame.flags == Protocol.FLAG_KEYFRAME)
        }
        assertEquals(Protocol.FLAG_KEYFRAME, frames.first().flags)
        assertTrue(received.indexOf(configs[1]) < received.indexOf(frames.last()))
        client.close("done")
        events.awaitClose()
    }

    @Test
    fun closeDoesNotHangWhenTheLaptopStopsReading() {
        val events = Events()
        val (client, _) = connect(events, capacity = 200)
        val big = ByteArray(1024 * 1024)
        assertTrue(client.sendFrame(1, true, big))
        repeat(60) { client.sendFrame(2L + it, false, big) } // the sender is now stuck in write()
        client.close("user")
        assertEquals("user" to false, events.awaitClose())
        assertNotNull(laptop)
        assertNull(events.closes.drop(1).firstOrNull())
    }
}
