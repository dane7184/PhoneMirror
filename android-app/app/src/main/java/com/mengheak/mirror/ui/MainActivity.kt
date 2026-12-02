package com.mengheak.mirror.ui

import android.os.Bundle
import androidx.appcompat.app.AppCompatActivity
import com.mengheak.mirror.databinding.ActivityMainBinding

/**
 * Main screen. Phase 0 shows a placeholder.
 *
 * Phase 3 adds the laptop address field, stream settings, the Start/Stop button and the
 * status line, and asks for screen-capture consent before every session.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
    }
}
