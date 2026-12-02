package com.mengheak.mirror.capture

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** What the streaming session is doing, for the UI. */
sealed interface SessionState {
    /** No session has run since the app started. */
    data object Idle : SessionState

    data class Connecting(val address: String) : SessionState

    data class Streaming(
        val address: String,
        val width: Int,
        val height: Int,
        val fps: Int,
        val mbps: Float,
        val framesDropped: Long,
    ) : SessionState

    /** The last session ended. [reason] is shown to the user. */
    data class Stopped(val reason: String, val isError: Boolean) : SessionState

    val isActive: Boolean get() = this is Connecting || this is Streaming
}

/** The service publishes the session state here and the activity observes it. */
object SessionStatus {
    private val mutableState = MutableStateFlow<SessionState>(SessionState.Idle)
    val state: StateFlow<SessionState> = mutableState.asStateFlow()

    internal fun set(state: SessionState) {
        mutableState.value = state
    }
}
