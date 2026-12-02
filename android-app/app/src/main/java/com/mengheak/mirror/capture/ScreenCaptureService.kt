package com.mengheak.mirror.capture

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.DisplayMetrics
import android.util.Log
import android.view.Display
import android.view.Surface
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.core.content.IntentCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import com.mengheak.mirror.R
import com.mengheak.mirror.network.StreamClient
import com.mengheak.mirror.protocol.ClientHello
import com.mengheak.mirror.settings.StreamSettings
import com.mengheak.mirror.settings.VideoSize
import com.mengheak.mirror.settings.encodedSize
import com.mengheak.mirror.ui.MainActivity
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Foreground service (type mediaProjection) that owns one streaming session.
 *
 * Order of operations, required on Android 14+:
 *  1. startForeground() with the ongoing notification,
 *  2. MediaProjectionManager.getMediaProjection(),
 *  3. MediaProjection.registerCallback(),
 *  4. createVirtualDisplay() onto the encoder's input Surface (once the laptop accepted
 *     the connection, so nothing is captured if it cannot be reached).
 *
 * Every way of ending a session (Stop button, notification action, projection revoked,
 * connection lost, encoder error) goes through [stopSession], which releases everything
 * exactly once. All fields are touched on the main thread only, except [client] and
 * [encoder], which the encoder and network threads read.
 */
class ScreenCaptureService : LifecycleService() {

    private val main = Handler(Looper.getMainLooper())
    private lateinit var displayManager: DisplayManager

    private var running = false
    private var settings = StreamSettings()
    private var address = ""
    private var size = VideoSize(0, 0)
    private var densityDpi = DisplayMetrics.DENSITY_DEFAULT
    private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var statsJob: Job? = null
    @Volatile private var encoder: VideoEncoder? = null
    @Volatile private var client: StreamClient? = null

    override fun onCreate() {
        super.onCreate()
        displayManager = getSystemService(DisplayManager::class.java)
    }

    override fun onBind(intent: Intent): IBinder? {
        super.onBind(intent)
        return null
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_START -> if (!running) startSession(intent)
            ACTION_STOP -> if (running) stopSession(getString(R.string.reason_stopped), false) else stopSelf()
            else -> if (!running) stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        stopSession(getString(R.string.reason_stopped), false)
        super.onDestroy()
    }

    // ----------------------------------------------------------------------- start

    private fun startSession(intent: Intent) {
        running = true
        settings = StreamSettings(
            host = intent.getStringExtra(EXTRA_HOST).orEmpty(),
            port = intent.getIntExtra(EXTRA_PORT, settings.port),
            maxShortSide = intent.getIntExtra(EXTRA_SHORT_SIDE, settings.maxShortSide),
            bitrate = intent.getIntExtra(EXTRA_BITRATE, settings.bitrate),
            fps = intent.getIntExtra(EXTRA_FPS, settings.fps),
        )
        address = "${settings.host}:${settings.port}"
        try {
            // 1. Foreground first: getMediaProjection() throws otherwise on Android 14+.
            ServiceCompat.startForeground(
                this,
                NOTIFICATION_ID,
                buildNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION,
            )
            // 2. and 3.
            val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
            val resultData = IntentCompat.getParcelableExtra(intent, EXTRA_RESULT_DATA, Intent::class.java)
                ?: throw IllegalStateException("no screen capture permission")
            val projection = getSystemService(MediaProjectionManager::class.java)
                .getMediaProjection(resultCode, resultData)
                ?: throw IllegalStateException("screen capture permission was not granted")
            projection.registerCallback(projectionCallback, main)
            this.projection = projection
        } catch (e: Exception) {
            Log.e(TAG, "cannot start screen capture", e)
            stopSession(getString(R.string.error_capture, e.message ?: e.javaClass.simpleName), true)
            return
        }

        size = currentVideoSize()
        SessionStatus.set(SessionState.Connecting(address))
        val hello = ClientHello(deviceName(), size.width, size.height, settings.fps, settings.bitrate)
        val listener = ClientListener()
        val client = StreamClient(settings.host, settings.port, hello, listener)
        listener.owner = client
        this.client = client
        client.start()
        Log.i(TAG, "connecting to $address as ${hello.device}")
    }

    /** Main thread, after the laptop accepted the handshake. */
    private fun startCapture(client: StreamClient) {
        val projection = projection
        if (!running || client !== this.client || projection == null) return
        try {
            val newSize = currentVideoSize()
            if (newSize != size) { // rotated while connecting
                size = newSize
                client.sendControl("rotate", rotateFields())
            }
            val encoder = VideoEncoder(settings.bitrate, settings.fps, EncoderListener(client))
            this.encoder = encoder
            val surface = encoder.start(size.width, size.height)
            // 4.
            virtualDisplay = projection.createVirtualDisplay(
                "PhoneMirror",
                size.width,
                size.height,
                densityDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                surface,
                null,
                null,
            )
            displayManager.registerDisplayListener(displayListener, main)
        } catch (e: Exception) {
            Log.e(TAG, "cannot start capture at ${size.width}x${size.height}", e)
            stopSession(getString(R.string.error_encoder, size.width, size.height, e.message ?: ""), true)
            return
        }
        SessionStatus.set(SessionState.Streaming(address, size.width, size.height, 0, 0f, 0))
        statsJob = lifecycleScope.launch { publishStats(client) }
        Log.i(TAG, "streaming ${size.width}x${size.height} to $address")
    }

    // -------------------------------------------------------------------- rotation

    private val displayListener = object : DisplayManager.DisplayListener {
        override fun onDisplayAdded(displayId: Int) = Unit
        override fun onDisplayRemoved(displayId: Int) = Unit
        override fun onDisplayChanged(displayId: Int) {
            if (displayId == Display.DEFAULT_DISPLAY) onScreenChanged()
        }
    }

    /** The screen rotated or changed size: restart the encoder at the new size. */
    private fun onScreenChanged() {
        val client = client
        val encoder = encoder
        val display = virtualDisplay
        if (!running || client == null || encoder == null || display == null) return
        val newSize = currentVideoSize()
        if (newSize == size) return
        Log.i(TAG, "screen changed: ${size.width}x${size.height} -> ${newSize.width}x${newSize.height}")
        size = newSize
        try {
            // "rotate" is queued before the new VIDEO_CONFIG, which the restarted encoder emits.
            client.sendControl("rotate", rotateFields())
            display.surface = null
            val surface = encoder.start(size.width, size.height)
            display.resize(size.width, size.height, densityDpi)
            display.surface = surface
        } catch (e: Exception) {
            Log.e(TAG, "cannot restart the encoder", e)
            stopSession(getString(R.string.error_encoder, size.width, size.height, e.message ?: ""), true)
        }
    }

    private fun rotateFields(): Map<String, Any> {
        val rotation = when (displayManager.getDisplay(Display.DEFAULT_DISPLAY)?.rotation) {
            Surface.ROTATION_90 -> 90
            Surface.ROTATION_180 -> 180
            Surface.ROTATION_270 -> 270
            else -> 0
        }
        return mapOf("width" to size.width, "height" to size.height, "rotation" to rotation)
    }

    /** Reads the screen's real size in its current rotation and derives the video size. */
    private fun currentVideoSize(): VideoSize {
        val metrics = DisplayMetrics()
        // A Service has no window, so WindowManager.currentWindowMetrics is not available here.
        @Suppress("DEPRECATION")
        displayManager.getDisplay(Display.DEFAULT_DISPLAY).getRealMetrics(metrics)
        densityDpi = metrics.densityDpi
        return encodedSize(metrics.widthPixels, metrics.heightPixels, settings.maxShortSide)
    }

    // ------------------------------------------------------------------- callbacks

    /** Network threads. [owner] tells this session's client from one of an earlier session. */
    private inner class ClientListener : StreamClient.Listener {
        @Volatile var owner: StreamClient? = null

        override fun onConnected() {
            val client = owner ?: return
            main.post { startCapture(client) }
        }

        override fun onKeyframeNeeded() {
            encoder?.requestKeyframe()
        }

        override fun onClosed(reason: String, isError: Boolean) {
            val client = owner
            main.post {
                // After stopSession() the field is null, so a session's own goodbye is ignored.
                if (client != null && client === this@ScreenCaptureService.client) stopSession(reason, isError)
            }
        }
    }

    /** Encoder thread. Hands packets to the client, which never blocks. */
    private inner class EncoderListener(private val client: StreamClient) : VideoEncoder.Listener {
        override fun onConfig(config: ByteArray) = client.sendConfig(config)

        override fun onFrame(ptsUs: Long, keyframe: Boolean, data: ByteArray) {
            client.sendFrame(ptsUs, keyframe, data)
        }

        override fun onEncoderError(error: Exception) {
            main.post { stopSession(getString(R.string.error_encoder_failed, error.message ?: ""), true) }
        }
    }

    private val projectionCallback = object : MediaProjection.Callback() {
        override fun onStop() {
            // The user ended sharing from the system UI, or another app started capturing.
            stopSession(getString(R.string.reason_capture_ended), false)
        }
    }

    private suspend fun publishStats(client: StreamClient) {
        var lastFrames = client.framesSent
        var lastBytes = client.bytesSent
        while (true) {
            delay(1000) // ends by cancellation
            val frames = client.framesSent
            val bytes = client.bytesSent
            SessionStatus.set(
                SessionState.Streaming(
                    address,
                    size.width,
                    size.height,
                    fps = (frames - lastFrames).toInt(),
                    mbps = (bytes - lastBytes) * 8 / 1e6f,
                    framesDropped = client.framesDropped,
                ),
            )
            lastFrames = frames
            lastBytes = bytes
        }
    }

    // ------------------------------------------------------------------------ stop

    /** The single shutdown path. Main thread. Does nothing if no session is running. */
    private fun stopSession(reason: String, isError: Boolean) {
        if (!running) return
        running = false
        Log.i(TAG, "session ended: $reason")
        statsJob?.cancel()
        statsJob = null
        val client = client
        this.client = null
        val encoder = encoder
        this.encoder = null
        release("display listener") { displayManager.unregisterDisplayListener(displayListener) }
        release("virtual display") { virtualDisplay?.release() }
        virtualDisplay = null
        release("encoder") { encoder?.release() }
        release("projection") {
            projection?.unregisterCallback(projectionCallback)
            projection?.stop()
        }
        projection = null
        release("client") { client?.close(reason) }
        SessionStatus.set(SessionState.Stopped(reason, isError))
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private inline fun release(what: String, block: () -> Unit) {
        try {
            block()
        } catch (e: Exception) {
            Log.w(TAG, "error releasing the $what", e)
        }
    }

    // ---------------------------------------------------------------- notification

    private fun buildNotification(): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, getString(R.string.notification_channel), NotificationManager.IMPORTANCE_LOW),
        )
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val stop = PendingIntent.getService(
            this,
            1,
            Intent(this, ScreenCaptureService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_mirror)
            .setContentTitle(getString(R.string.notification_title))
            .setContentText(getString(R.string.notification_text, address))
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(0, getString(R.string.action_stop), stop)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    private fun deviceName(): String =
        Build.MODEL.trim().take(64).ifEmpty { "Android" }

    companion object {
        private const val TAG = "ScreenCaptureService"
        private const val CHANNEL_ID = "streaming"
        private const val NOTIFICATION_ID = 1
        private const val ACTION_START = "com.mengheak.mirror.action.START"
        private const val ACTION_STOP = "com.mengheak.mirror.action.STOP"
        private const val EXTRA_RESULT_CODE = "result_code"
        private const val EXTRA_RESULT_DATA = "result_data"
        private const val EXTRA_HOST = "host"
        private const val EXTRA_PORT = "port"
        private const val EXTRA_SHORT_SIDE = "max_short_side"
        private const val EXTRA_BITRATE = "bitrate"
        private const val EXTRA_FPS = "fps"

        /**
         * Starts a session. [resultCode] and [resultData] are the result of the screen capture
         * consent dialog, which must have been shown for this session.
         */
        fun start(context: Context, resultCode: Int, resultData: Intent, settings: StreamSettings) {
            val intent = Intent(context, ScreenCaptureService::class.java)
                .setAction(ACTION_START)
                .putExtra(EXTRA_RESULT_CODE, resultCode)
                .putExtra(EXTRA_RESULT_DATA, resultData)
                .putExtra(EXTRA_HOST, settings.host)
                .putExtra(EXTRA_PORT, settings.port)
                .putExtra(EXTRA_SHORT_SIDE, settings.maxShortSide)
                .putExtra(EXTRA_BITRATE, settings.bitrate)
                .putExtra(EXTRA_FPS, settings.fps)
            ContextCompat.startForegroundService(context, intent)
        }

        /** Stops the running session, if any. */
        fun stop(context: Context) {
            context.startService(Intent(context, ScreenCaptureService::class.java).setAction(ACTION_STOP))
        }
    }
}
