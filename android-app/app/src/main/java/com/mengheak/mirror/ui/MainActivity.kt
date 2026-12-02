package com.mengheak.mirror.ui

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.widget.ArrayAdapter
import android.widget.Spinner
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.widget.doAfterTextChanged
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.google.android.material.color.MaterialColors
import com.google.zxing.BarcodeFormat
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import com.mengheak.mirror.R
import com.mengheak.mirror.capture.ScreenCaptureService
import com.mengheak.mirror.capture.SessionState
import com.mengheak.mirror.capture.SessionStatus
import com.mengheak.mirror.databinding.ActivityMainBinding
import com.mengheak.mirror.protocol.Protocol
import com.mengheak.mirror.settings.SettingsStore
import com.mengheak.mirror.settings.StreamSettings
import com.mengheak.mirror.settings.parseEndpoint
import kotlinx.coroutines.launch

/**
 * Main screen: laptop address, stream settings, the Start/Stop button and a status line.
 *
 * Android requires the screen capture consent dialog before every session, so Start always
 * shows it. The session itself runs in [ScreenCaptureService] and keeps going when this
 * screen is closed.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var store: SettingsStore
    private var pending: StreamSettings? = null
    private lateinit var statusColors: ColorStateList

    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) {
            // Mirroring works without it; only the "Stop" notification would be hidden.
            askForScreenCapture()
        }

    private val screenCapture =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            // The settings were saved just before asking, which covers this screen having
            // been recreated (e.g. rotated) while the consent dialog was open.
            val settings = pending ?: store.load()
            val data = result.data
            pending = null
            if (result.resultCode == Activity.RESULT_OK && data != null) {
                ScreenCaptureService.start(this, result.resultCode, data, settings)
            } else {
                binding.statusText.setText(R.string.status_consent_denied)
            }
        }

    private val qrScan = registerForActivityResult(ScanContract()) { result ->
        val text = result.contents ?: return@registerForActivityResult // cancelled
        val endpoint = parseEndpoint(text)
        if (endpoint == null) {
            binding.addressLayout.error = getString(R.string.scan_not_ours)
        } else {
            binding.addressInput.setText(displayAddress(endpoint.host, endpoint.port))
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        store = SettingsStore(this)
        statusColors = binding.statusText.textColors

        val saved = store.load()
        fill(binding.resolutionSpinner, StreamSettings.SHORT_SIDES, saved.maxShortSide) {
            if (it == 0) getString(R.string.resolution_native) else getString(R.string.resolution_capped, it)
        }
        fill(binding.bitrateSpinner, StreamSettings.BITRATES, saved.bitrate) {
            getString(R.string.bitrate_value, it / 1_000_000)
        }
        fill(binding.fpsSpinner, StreamSettings.FRAME_RATES, saved.fps) { getString(R.string.fps_value, it) }
        if (savedInstanceState == null && saved.host.isNotEmpty()) {
            binding.addressInput.setText(displayAddress(saved.host, saved.port))
        }
        binding.scanButton.setOnClickListener { scanCode() }
        binding.addressInput.doAfterTextChanged { binding.addressLayout.error = null }
        binding.startButton.setOnClickListener { onButtonClicked() }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                SessionStatus.state.collect { render(it) }
            }
        }
    }

    private fun fill(spinner: Spinner, values: List<Int>, selected: Int, label: (Int) -> String) {
        spinner.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, values.map(label))
        spinner.setSelection(values.indexOf(selected).coerceAtLeast(0))
    }

    private fun displayAddress(host: String, port: Int): String =
        if (port == Protocol.DEFAULT_PORT) host else "$host:$port"

    /** Opens the camera to read `phonemirror://ip:port` from the laptop's screen. */
    private fun scanCode() {
        val options = ScanOptions()
            .setCaptureActivity(QrScanActivity::class.java)
            .setDesiredBarcodeFormats(BarcodeFormat.QR_CODE.name)
            .setPrompt(getString(R.string.scan_prompt))
            .setBeepEnabled(false)
            .setOrientationLocked(false)
        qrScan.launch(options)
    }

    private fun onButtonClicked() {
        if (SessionStatus.state.value.isActive) {
            ScreenCaptureService.stop(this)
            return
        }
        val endpoint = parseEndpoint(binding.addressInput.text?.toString().orEmpty())
        if (endpoint == null) {
            binding.addressLayout.error = getString(R.string.address_invalid)
            return
        }
        val settings = StreamSettings(
            host = endpoint.host,
            port = endpoint.port,
            maxShortSide = StreamSettings.SHORT_SIDES[binding.resolutionSpinner.selectedItemPosition],
            bitrate = StreamSettings.BITRATES[binding.bitrateSpinner.selectedItemPosition],
            fps = StreamSettings.FRAME_RATES[binding.fpsSpinner.selectedItemPosition],
        )
        store.save(settings)
        pending = settings

        val needsNotificationPermission = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        if (needsNotificationPermission) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            askForScreenCapture()
        }
    }

    private fun askForScreenCapture() {
        val manager = getSystemService(MediaProjectionManager::class.java)
        val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            // Offer the whole screen only. "A single app" would give a picture whose size
            // changes with the app, which the stream does not follow.
            manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else {
            manager.createScreenCaptureIntent()
        }
        screenCapture.launch(intent)
    }

    private fun render(state: SessionState) {
        val active = state.isActive
        binding.startButton.setText(if (active) R.string.action_stop else R.string.action_start)
        for (view in listOf(
            binding.addressLayout, binding.scanButton, binding.resolutionSpinner, binding.bitrateSpinner, binding.fpsSpinner,
        )) {
            view.isEnabled = !active
        }
        val isError = state is SessionState.Stopped && state.isError
        if (isError) {
            binding.statusText.setTextColor(MaterialColors.getColor(binding.statusText, android.R.attr.colorError))
        } else {
            binding.statusText.setTextColor(statusColors)
        }
        binding.statusText.text = when (state) {
            SessionState.Idle -> getString(R.string.status_idle)
            is SessionState.Connecting -> getString(R.string.status_connecting, state.address)
            is SessionState.Streaming -> buildString {
                append(getString(R.string.status_streaming, state.address, state.width, state.height, state.fps, state.mbps))
                if (state.framesDropped > 0) {
                    append('\n').append(getString(R.string.status_dropped, state.framesDropped))
                }
            }
            is SessionState.Stopped -> state.reason
        }
    }
}
