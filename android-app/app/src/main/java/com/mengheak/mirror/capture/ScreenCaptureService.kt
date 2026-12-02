package com.mengheak.mirror.capture

import android.content.Intent
import android.os.IBinder
import androidx.lifecycle.LifecycleService

/**
 * Foreground service (type mediaProjection) that owns one streaming session.
 *
 * Phase 3 implements, in this order (required on Android 14+):
 *  1. startForeground() with an ongoing notification that has a Stop action,
 *  2. MediaProjectionManager.getMediaProjection(),
 *  3. MediaProjection.registerCallback(),
 *  4. createVirtualDisplay() onto the encoder's input Surface.
 *
 * Every way of ending a session (Stop, projection revoked, socket closed) goes through a
 * single stop path so resources are released exactly once.
 */
class ScreenCaptureService : LifecycleService() {

    override fun onBind(intent: Intent): IBinder? {
        super.onBind(intent)
        return null
    }
}
