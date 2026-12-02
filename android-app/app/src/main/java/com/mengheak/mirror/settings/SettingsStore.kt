package com.mengheak.mirror.settings

import android.content.Context

/** Keeps the last used [StreamSettings] in SharedPreferences. */
class SettingsStore(context: Context) {

    private val prefs = context.applicationContext.getSharedPreferences("stream_settings", Context.MODE_PRIVATE)

    /** Returns the saved settings. Missing or no longer offered values fall back to the defaults. */
    fun load(): StreamSettings {
        val defaults = StreamSettings()
        return StreamSettings(
            host = prefs.getString(KEY_HOST, defaults.host) ?: defaults.host,
            port = prefs.getInt(KEY_PORT, defaults.port).takeIf { it in 1..65535 } ?: defaults.port,
            maxShortSide = prefs.getInt(KEY_SHORT_SIDE, defaults.maxShortSide)
                .takeIf { it in StreamSettings.SHORT_SIDES } ?: defaults.maxShortSide,
            bitrate = prefs.getInt(KEY_BITRATE, defaults.bitrate)
                .takeIf { it in StreamSettings.BITRATES } ?: defaults.bitrate,
            fps = prefs.getInt(KEY_FPS, defaults.fps)
                .takeIf { it in StreamSettings.FRAME_RATES } ?: defaults.fps,
        )
    }

    fun save(settings: StreamSettings) {
        prefs.edit()
            .putString(KEY_HOST, settings.host)
            .putInt(KEY_PORT, settings.port)
            .putInt(KEY_SHORT_SIDE, settings.maxShortSide)
            .putInt(KEY_BITRATE, settings.bitrate)
            .putInt(KEY_FPS, settings.fps)
            .apply()
    }

    private companion object {
        const val KEY_HOST = "host"
        const val KEY_PORT = "port"
        const val KEY_SHORT_SIDE = "max_short_side"
        const val KEY_BITRATE = "bitrate"
        const val KEY_FPS = "fps"
    }
}
