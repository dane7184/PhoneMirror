package com.mengheak.mirror.network

import com.mengheak.mirror.protocol.ClientHello
import com.mengheak.mirror.protocol.MirrorProtocolException
import com.mengheak.mirror.protocol.PacketReader
import com.mengheak.mirror.protocol.PacketWriter
import com.mengheak.mirror.protocol.Protocol
import java.io.EOFException
import java.io.IOException
import java.net.ConnectException
import java.net.InetSocketAddress
import java.net.NoRouteToHostException
import java.net.Socket
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.ArrayDeque
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.thread
import kotlin.concurrent.withLock

/**
 * One connection to the laptop: connect, handshake, then a send thread and a receive thread.
 *
 * [sendConfig] and [sendFrame] never block, so the encoder is never held up by the network.
 * Packets wait in a bounded queue. When it is full a frame is dropped, and from then on every
 * frame is dropped until the next keyframe (frames after a gap cannot be decoded), which is
 * asked for through [Listener.onKeyframeNeeded]. That keyframe also replaces the frames still
 * queued, so the picture catches up to live. A VIDEO_CONFIG is never dropped.
 *
 * Pure Kotlin/JVM: no Android types, so it is tested on the JVM.
 */
class StreamClient(
    private val host: String,
    private val port: Int,
    private val hello: ClientHello,
    private val listener: Listener,
    private val connectTimeoutMs: Int = 5_000,
    private val idleTimeoutMs: Int = 10_000,
    private val queueCapacity: Int = 60,
) {
    /** Called on the client's own threads, never on the caller's. */
    interface Listener {
        /** The laptop accepted the handshake. Video may be sent from now on. */
        fun onConnected()

        /** The next frame should be a keyframe (the laptop asked, or frames were dropped). */
        fun onKeyframeNeeded()

        /** The connection is over. Called exactly once, also when connecting failed. */
        fun onClosed(reason: String, isError: Boolean)
    }

    private class Item(val bytes: ByteArray, val isFrame: Boolean)

    private val lock = ReentrantLock()
    private val notEmpty = lock.newCondition()
    private val queue = ArrayDeque<Item>()
    private var framesQueued = 0
    private var connected = false
    private var waitingForKeyframe = false
    private var closeReason: String? = null

    private val finished = AtomicBoolean(false)
    @Volatile private var socket: Socket? = null
    private var sender: Thread? = null

    /** Counters for the status line. Read from any thread. */
    @Volatile var framesSent = 0L
        private set
    @Volatile var framesDropped = 0L
        private set
    @Volatile var bytesSent = 0L
        private set

    /** Connects in the background. The result arrives through the [Listener]. */
    fun start() {
        check(sender == null) { "already started" }
        sender = thread(name = "mirror-send", isDaemon = true) { runSender() }
    }

    /** Queues a VIDEO_CONFIG (SPS + PPS). Never dropped. */
    fun sendConfig(config: ByteArray) {
        enqueue(Item(PacketWriter.videoConfig(config), isFrame = false))
    }

    /**
     * Queues one access unit, or drops it when the laptop cannot keep up.
     * Returns false if the frame was dropped.
     */
    fun sendFrame(ptsUs: Long, keyframe: Boolean, data: ByteArray): Boolean {
        var needKeyframe = false
        var accepted = false
        lock.withLock {
            if (!connected || closeReason != null) {
                waitingForKeyframe = true
            } else if (waitingForKeyframe && !keyframe) {
                framesDropped++
            } else if (framesQueued >= queueCapacity && !keyframe) {
                framesDropped++
                waitingForKeyframe = true
                needKeyframe = true
            } else {
                // A keyframe that ends a gap replaces the frames still waiting: they are older
                // than the gap, and skipping them brings the picture back to live.
                if (waitingForKeyframe || framesQueued >= queueCapacity) dropQueuedFrames()
                waitingForKeyframe = false
                queue.addLast(Item(PacketWriter.videoFrame(data, ptsUs, keyframe), isFrame = true))
                framesQueued++
                notEmpty.signal()
                accepted = true
            }
        }
        if (needKeyframe) listener.onKeyframeNeeded()
        return accepted
    }

    /** Queues a CONTROL message such as `rotate`. Never dropped. */
    fun sendControl(cmd: String, fields: Map<String, Any> = emptyMap()) {
        enqueue(Item(PacketWriter.control(cmd, fields), isFrame = false))
    }

    /**
     * Ends the session: sends `stop` if the connection still works, then closes the socket.
     * [Listener.onClosed] reports [reason] with `isError = false`. Safe to call more than once.
     */
    fun close(reason: String) {
        lock.withLock {
            if (closeReason != null) return
            closeReason = reason
            notEmpty.signalAll()
        }
        val senderThread = sender
        thread(name = "mirror-close", isDaemon = true) {
            // The sender normally says goodbye within milliseconds. If it is stuck in a write
            // to a dead network (or still connecting), closing the socket unblocks it.
            senderThread?.join(CLOSE_GRACE_MS)
            finish(reason, isError = false)
        }
    }

    // ------------------------------------------------------------------ send thread

    private fun runSender() {
        try {
            val socket = Socket()
            this.socket = socket
            socket.tcpNoDelay = true
            socket.connect(InetSocketAddress(host, port), connectTimeoutMs)
            socket.soTimeout = connectTimeoutMs
            val output = socket.getOutputStream()
            output.write(PacketWriter.handshake(hello.toJson()))
            output.flush()
            val reply = PacketReader.readHandshake(socket.getInputStream())
            if (!reply.optBoolean("ok", false)) {
                val why = reply.optString("error", "no reason given")
                finish("The laptop refused the connection: $why", isError = true)
                return
            }
            socket.soTimeout = idleTimeoutMs
            val proceed = lock.withLock {
                connected = closeReason == null
                connected
            }
            if (proceed) {
                thread(name = "mirror-recv", isDaemon = true) { runReceiver(socket) }
                listener.onConnected()
            }
            while (true) {
                val item = take() ?: break
                output.write(item.bytes)
                bytesSent += item.bytes.size
                if (item.isFrame) framesSent++
            }
            val reason = lock.withLock { closeReason } ?: "stopped"
            output.write(PacketWriter.control("stop", mapOf("reason" to reason)))
            output.flush()
            finish(reason, isError = false)
        } catch (e: IOException) {
            finish(describe(e), isError = true)
        } catch (e: RuntimeException) { // e.g. IllegalArgumentException for a port out of range
            finish("Connection failed: ${e.message}", isError = true)
        }
    }

    /** Waits for the next item. Returns null when the session is closing. */
    private fun take(): Item? {
        lock.withLock {
            while (queue.isEmpty() && closeReason == null) notEmpty.await()
            if (closeReason != null) return null
            val item = queue.removeFirst()
            if (item.isFrame) framesQueued--
            return item
        }
    }

    private fun enqueue(item: Item, first: Boolean = false) {
        lock.withLock {
            if (closeReason != null) return
            if (first) queue.addFirst(item) else queue.addLast(item)
            notEmpty.signal()
        }
    }

    /** Caller holds the lock. */
    private fun dropQueuedFrames() {
        val kept = queue.filter { !it.isFrame }
        framesDropped += queue.size - kept.size
        queue.clear()
        queue.addAll(kept)
        framesQueued = 0
    }

    // --------------------------------------------------------------- receive thread

    private fun runReceiver(socket: Socket) {
        try {
            val input = socket.getInputStream()
            while (true) {
                val packet = PacketReader.readPacket(input)
                if (packet.type != Protocol.TYPE_CONTROL) {
                    throw MirrorProtocolException("the laptop sent packet type ${packet.type}")
                }
                val message = PacketReader.parseControl(packet.payload)
                when (message.getString("cmd")) {
                    "ping" -> enqueue(
                        Item(PacketWriter.control("pong", mapOf("t" to message.optLong("t"))), isFrame = false),
                        first = true, // ahead of queued video, so the laptop measures the network only
                    )
                    "request_keyframe" -> listener.onKeyframeNeeded()
                    "stop" -> {
                        val why = message.optString("reason", "no reason given")
                        finish("The laptop ended the session ($why)", isError = false)
                        return
                    }
                    else -> Unit // unknown commands are ignored, as the protocol requires
                }
            }
        } catch (e: SocketTimeoutException) {
            finish("The laptop stopped responding", isError = true)
        } catch (e: EOFException) {
            finish("The laptop closed the connection", isError = true)
        } catch (e: MirrorProtocolException) {
            finish("Protocol error: ${e.message}", isError = true)
        } catch (e: IOException) {
            finish("Connection lost: ${e.message}", isError = true)
        }
    }

    // ----------------------------------------------------------------------- ending

    /** Closes the socket and reports once. A requested [close] wins over a later error. */
    private fun finish(reason: String, isError: Boolean) {
        if (!finished.compareAndSet(false, true)) return
        val requested = lock.withLock {
            val requested = closeReason
            if (requested == null) closeReason = reason
            connected = false
            queue.clear()
            framesQueued = 0
            notEmpty.signalAll()
            requested
        }
        try {
            socket?.close()
        } catch (_: IOException) {
            // Already closed.
        }
        if (requested != null) listener.onClosed(requested, false) else listener.onClosed(reason, isError)
    }

    private fun describe(e: IOException): String = when (e) {
        is UnknownHostException -> "Unknown address \"$host\""
        is ConnectException, is NoRouteToHostException, is SocketTimeoutException ->
            "Cannot reach the laptop at $host:$port. Check that PhoneMirror is running on the " +
                "laptop, both are on the same Wi-Fi, and the firewall allows the port."
        is EOFException -> "The laptop closed the connection"
        is MirrorProtocolException -> "Protocol error: ${e.message}"
        else -> "Connection lost: ${e.message}"
    }

    private companion object {
        const val CLOSE_GRACE_MS = 500L
    }
}
