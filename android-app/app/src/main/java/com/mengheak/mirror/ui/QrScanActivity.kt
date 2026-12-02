package com.mengheak.mirror.ui

import com.journeyapps.barcodescanner.CaptureActivity

/**
 * The camera screen that scans the pairing code shown by the desktop app.
 *
 * The scanner itself comes from zxing-android-embedded. This subclass exists so the manifest
 * can let it follow the phone's orientation: the library's own activity is fixed to landscape.
 */
class QrScanActivity : CaptureActivity()
