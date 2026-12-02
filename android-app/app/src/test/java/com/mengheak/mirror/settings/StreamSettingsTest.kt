package com.mengheak.mirror.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StreamSettingsTest {

    @Test
    fun parsesAddressesPortsAndPairingLinks() {
        assertEquals(Endpoint("192.168.1.20", 47800), parseEndpoint("192.168.1.20"))
        assertEquals(Endpoint("192.168.1.20", 5000), parseEndpoint("  192.168.1.20:5000 "))
        assertEquals(Endpoint("192.168.1.20", 47800), parseEndpoint("phonemirror://192.168.1.20:47800"))
        assertEquals(Endpoint("10.0.0.2", 6000), parseEndpoint("PhoneMirror://10.0.0.2", defaultPort = 6000))
        assertEquals(Endpoint("my-laptop.local", 47800), parseEndpoint("my-laptop.local/"))
        assertEquals(Endpoint("127.0.0.1", 47800), parseEndpoint("127.0.0.1:47800"))
    }

    @Test
    fun rejectsUnusableAddresses() {
        for (text in listOf("", "   ", ":47800", "192.168.1.20:", "192.168.1.20:0", "192.168.1.20:70000",
            "192.168.1.20:abc", "http://192.168.1.20", "two words", "a/b")) {
            assertNull(text, parseEndpoint(text))
        }
    }

    @Test
    fun sizesAreMultiplesOf16WithTheAspectRatioKept() {
        assertEquals(VideoSize(1088, 2400), encodedSize(1080, 2400, 1080))
        assertEquals(VideoSize(1088, 2400), encodedSize(1080, 2400, 0))
        assertEquals(VideoSize(720, 1600), encodedSize(1080, 2400, 720))
        assertEquals(VideoSize(1600, 720), encodedSize(2400, 1080, 720)) // landscape
        assertEquals(VideoSize(1088, 2320), encodedSize(1440, 3088, 1080))
        assertEquals(VideoSize(1440, 3088), encodedSize(1440, 3088, 0))
        assertEquals(VideoSize(720, 1280), encodedSize(720, 1280, 1080)) // never scaled up
        assertEquals(VideoSize(16, 16), encodedSize(1, 5, 0))
    }

    @Test
    fun defaultsAreAmongTheOfferedChoices() {
        val defaults = StreamSettings()
        assertEquals(47800, defaults.port)
        assert(defaults.maxShortSide in StreamSettings.SHORT_SIDES)
        assert(defaults.bitrate in StreamSettings.BITRATES)
        assert(defaults.fps in StreamSettings.FRAME_RATES)
    }
}
