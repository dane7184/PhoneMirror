package com.mengheak.mirror.settings

import com.mengheak.mirror.protocol.Protocol
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * What the user chose for a streaming session. Pure Kotlin; [SettingsStore] persists it.
 *
 * @param maxShortSide cap for the shorter side of the video in pixels, 0 = the screen's own size.
 */
data class StreamSettings(
    val host: String = "",
    val port: Int = Protocol.DEFAULT_PORT,
    val maxShortSide: Int = 1080,
    val bitrate: Int = 8_000_000,
    val fps: Int = 30,
) {
    companion object {
        /** Choices offered in the UI, in display order. */
        val SHORT_SIDES = listOf(0, 1080, 720)
        val BITRATES = listOf(2_000_000, 4_000_000, 8_000_000)
        val FRAME_RATES = listOf(30, 60)
    }
}

/** A laptop address the phone can connect to. */
data class Endpoint(val host: String, val port: Int)

/**
 * Parses what the user typed or pasted: `192.168.1.20`, `192.168.1.20:47800`, a host name,
 * or a pairing link `phonemirror://192.168.1.20:47800`. Returns null when it is not usable.
 */
fun parseEndpoint(text: String, defaultPort: Int = Protocol.DEFAULT_PORT): Endpoint? {
    var rest = text.trim()
    val scheme = rest.indexOf("://")
    if (scheme >= 0) {
        if (!rest.substring(0, scheme).equals("phonemirror", ignoreCase = true)) return null
        rest = rest.substring(scheme + 3)
    }
    rest = rest.trimEnd('/')
    var port = defaultPort
    val colon = rest.lastIndexOf(':')
    if (colon >= 0) {
        port = rest.substring(colon + 1).toIntOrNull() ?: return null
        rest = rest.substring(0, colon)
    }
    val hostOk = rest.isNotEmpty() && rest.all { it.isLetterOrDigit() || it == '.' || it == '-' }
    return if (hostOk && port in 1..65535) Endpoint(rest, port) else null
}

/** Width and height of the encoded video. */
data class VideoSize(val width: Int, val height: Int)

/**
 * The video size for a screen of [screenWidth] x [screenHeight] (in its current rotation).
 *
 * The shorter side is scaled down to [maxShortSide] if it is larger (0 = no cap), the aspect
 * ratio is kept, and both sides are rounded to multiples of 16, which every H.264 encoder
 * accepts. 1080x2400 becomes 1088x2400.
 */
fun encodedSize(screenWidth: Int, screenHeight: Int, maxShortSide: Int): VideoSize {
    require(screenWidth > 0 && screenHeight > 0) { "screen size $screenWidth x $screenHeight" }
    val shortSide = min(screenWidth, screenHeight)
    val scale = if (maxShortSide in 1 until shortSide) maxShortSide.toDouble() / shortSide else 1.0
    fun align(pixels: Int) = max(16, ((pixels * scale) / 16).roundToInt() * 16)
    return VideoSize(align(screenWidth), align(screenHeight))
}
