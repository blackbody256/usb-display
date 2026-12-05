package dev.usbdisplay

import android.app.Activity
import android.graphics.Color
import android.os.Bundle
import android.view.Display
import android.view.Gravity
import android.view.Surface
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.TextView

/** Full-screen surface showing the laptop's virtual monitor, with cursor and status overlays. */
class MainActivity : Activity(), SurfaceHolder.Callback, Receiver.Listener {
    private lateinit var statusView: TextView
    private lateinit var cursorView: CursorView
    private var receiver: Receiver? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.attributes = window.attributes.apply {
            layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
            // Keep the panel at its fastest refresh (120 Hz on the Tab S8) instead of letting
            // adaptive refresh drop it, so the cursor and video update as often as they arrive.
            fastestDisplayMode()?.let { preferredDisplayModeId = it.modeId }
        }

        val surfaceView = SurfaceView(this)
        cursorView = CursorView(this)
        statusView = TextView(this).apply {
            setTextColor(Color.WHITE)
            setBackgroundColor(0xB0000000.toInt())
            textSize = 15f
            setPadding(24, 16, 24, 16)
        }
        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.BLACK)
            addView(surfaceView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(cursorView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            addView(statusView, FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.TOP or Gravity.START))
            // Temporary until touch input exists: a tap toggles the status overlay.
            setOnClickListener {
                statusView.visibility = if (statusView.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            }
        }
        setContentView(root)
        surfaceView.holder.addCallback(this)
    }

    private fun fastestDisplayMode(): Display.Mode? {
        val d = display ?: return null
        val current = d.mode
        return d.supportedModes
            .filter { it.physicalWidth == current.physicalWidth && it.physicalHeight == current.physicalHeight }
            .maxByOrNull { it.refreshRate }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemBars()
    }

    private fun hideSystemBars() {
        window.insetsController?.apply {
            hide(WindowInsets.Type.systemBars())
            systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        holder.surface.setFrameRate(120f, Surface.FRAME_RATE_COMPATIBILITY_DEFAULT)
        receiver = Receiver(holder.surface, this).also { it.start() }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        receiver?.stop()
        receiver = null
    }

    // Receiver.Listener (called on the receiver thread)
    override fun onStatus(text: String) = runOnUiThread { statusView.text = text }

    override fun onStreamSize(width: Int, height: Int) =
        runOnUiThread { cursorView.setStreamSize(width, height) }

    override fun onCursor(x: Int, y: Int, size: Int, visible: Boolean) =
        cursorView.postOnAnimation { cursorView.update(x, y, size, visible) }
}
