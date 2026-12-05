package dev.usbdisplay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.view.View

/**
 * Draws the laptop's mouse cursor over the video. The laptop sends the position
 * separately (GNOME 50 doesn't draw the cursor into virtual monitors), which also
 * means the cursor moves without waiting for video encode/decode.
 */
class CursorView(context: Context) : View(context) {
    private var streamWidth = 0
    private var streamHeight = 0
    private var cursorX = 0
    private var cursorY = 0
    private var cursorSize = 24
    private var cursorVisible = false

    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        style = Paint.Style.FILL
    }
    private val outline = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.BLACK
        style = Paint.Style.STROKE
        strokeJoin = Paint.Join.ROUND
        strokeWidth = 1.4f  // in the 24-unit design space below
    }

    // Classic arrow, tip (the hotspot) at 0,0, designed on a 24-unit grid.
    private val arrow = Path().apply {
        moveTo(0f, 0f)
        lineTo(0f, 17f)
        lineTo(4.2f, 13.2f)
        lineTo(7f, 19.5f)
        lineTo(10f, 18.2f)
        lineTo(7.3f, 12f)
        lineTo(12.5f, 12f)
        close()
    }

    init {
        isClickable = false
        isFocusable = false
    }

    fun setStreamSize(width: Int, height: Int) {
        streamWidth = width
        streamHeight = height
        invalidate()
    }

    fun update(x: Int, y: Int, size: Int, visible: Boolean) {
        if (x == cursorX && y == cursorY && size == cursorSize && visible == cursorVisible) return
        cursorX = x
        cursorY = y
        if (size > 0) cursorSize = size
        cursorVisible = visible
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        if (!cursorVisible || streamWidth == 0 || streamHeight == 0) return
        val sx = width.toFloat() / streamWidth
        val sy = height.toFloat() / streamHeight
        val k = cursorSize * sx / 24f
        canvas.save()
        canvas.translate(cursorX * sx, cursorY * sy)
        canvas.scale(k, k)
        canvas.drawPath(arrow, fill)
        canvas.drawPath(arrow, outline)
        canvas.restore()
    }
}
