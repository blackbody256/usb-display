"""Virtual touchscreen and pen on the laptop, fed by the tablet.

Creates two uinput devices (your account can use /dev/uinput) and tells GNOME
they belong to the tablet's virtual monitor, so touches and S Pen strokes land
there: fingers as a multi-touch screen, the S Pen as a pen display with
pressure, tilt, hover and the side button (drawing apps understand these).
"""
from evdev import AbsInfo, UInput, ecodes as e
from gi.repository import Gio

VENDOR = 0x5344
TOUCH_PRODUCT, PEN_PRODUCT = 0x0001, 0x0002
MAX_SLOTS = 10
PEN_SUBPIXELS = 8          # pen positions finer than a pixel
PRESSURE_MAX = 4095

# PEN message flags (protocol.md)
PEN_IN_RANGE, PEN_TOUCHING, PEN_BUTTON, PEN_ERASER = 1, 2, 4, 8


def _settings(schema, kind, product):
    return Gio.Settings.new_with_path(
        f"org.gnome.desktop.peripherals.{schema}",
        f"/org/gnome/desktop/peripherals/{kind}/{VENDOR:04x}:{product:04x}/")


class TabletInput:
    def __init__(self, width, height, monitor_spec, px_per_mm=10):
        """monitor_spec: (vendor, product, serial) of the virtual monitor from DisplayConfig."""
        self.w, self.h = width, height
        res = px_per_mm
        self.touch = UInput({
            e.EV_KEY: [e.BTN_TOUCH],
            e.EV_ABS: [
                (e.ABS_X, AbsInfo(0, 0, width - 1, 0, 0, res)),
                (e.ABS_Y, AbsInfo(0, 0, height - 1, 0, 0, res)),
                (e.ABS_MT_SLOT, AbsInfo(0, 0, MAX_SLOTS - 1, 0, 0, 0)),
                (e.ABS_MT_TRACKING_ID, AbsInfo(0, 0, 65535, 0, 0, 0)),
                (e.ABS_MT_POSITION_X, AbsInfo(0, 0, width - 1, 0, 0, res)),
                (e.ABS_MT_POSITION_Y, AbsInfo(0, 0, height - 1, 0, 0, res)),
            ]},
            name="USB Display touchscreen", vendor=VENDOR, product=TOUCH_PRODUCT,
            input_props=[e.INPUT_PROP_DIRECT])
        self.pen = UInput({
            e.EV_KEY: [e.BTN_TOOL_PEN, e.BTN_TOOL_RUBBER, e.BTN_TOUCH, e.BTN_STYLUS],
            e.EV_ABS: [
                (e.ABS_X, AbsInfo(0, 0, width * PEN_SUBPIXELS - 1, 0, 0, res * PEN_SUBPIXELS)),
                (e.ABS_Y, AbsInfo(0, 0, height * PEN_SUBPIXELS - 1, 0, 0, res * PEN_SUBPIXELS)),
                (e.ABS_PRESSURE, AbsInfo(0, 0, PRESSURE_MAX, 0, 0, 0)),
                (e.ABS_TILT_X, AbsInfo(0, -90, 90, 0, 0, 0)),
                (e.ABS_TILT_Y, AbsInfo(0, -90, 90, 0, 0, 0)),
            ]},
            name="USB Display pen", vendor=VENDOR, product=PEN_PRODUCT,
            input_props=[e.INPUT_PROP_DIRECT])
        self.map_to(monitor_spec)

        self.slots = {}         # touch id from the tablet → slot
        self.next_tracking_id = 1
        self.pen_flags = 0

    def map_to(self, monitor_spec):
        """Point both devices at the virtual monitor (GNOME applies this live)."""
        output = list(monitor_spec)
        _settings("touchscreen", "touchscreens", TOUCH_PRODUCT).set_strv("output", output)
        _settings("tablet", "tablets", PEN_PRODUCT).set_strv("output", output)

    # -- fingers ---------------------------------------------------------------

    def touches(self, points):
        """points: [(id, x, y)] with x, y normalised 0..1 over the tablet screen.
        A full snapshot of the fingers currently down (empty = all lifted)."""
        t = self.touch
        current = {pid for pid, _x, _y in points}
        for pid in [p for p in self.slots if p not in current]:  # lifted
            t.write(e.EV_ABS, e.ABS_MT_SLOT, self.slots.pop(pid))
            t.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, -1)
        for pid, x, y in points:
            if pid not in self.slots:  # new finger
                free = next((s for s in range(MAX_SLOTS) if s not in self.slots.values()), None)
                if free is None:
                    continue
                self.slots[pid] = free
                t.write(e.EV_ABS, e.ABS_MT_SLOT, free)
                t.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, self.next_tracking_id)
                self.next_tracking_id = self.next_tracking_id % 65535 + 1
            else:
                t.write(e.EV_ABS, e.ABS_MT_SLOT, self.slots[pid])
            px, py = self._px(x, self.w), self._px(y, self.h)
            t.write(e.EV_ABS, e.ABS_MT_POSITION_X, px)
            t.write(e.EV_ABS, e.ABS_MT_POSITION_Y, py)
        t.write(e.EV_KEY, e.BTN_TOUCH, 1 if self.slots else 0)
        if points:  # single-touch emulation follows the first finger
            t.write(e.EV_ABS, e.ABS_X, self._px(points[0][1], self.w))
            t.write(e.EV_ABS, e.ABS_Y, self._px(points[0][2], self.h))
        t.syn()

    # -- S Pen -----------------------------------------------------------------

    def pen_sample(self, flags, x, y, pressure, tilt_x, tilt_y):
        """flags: PEN_* bits; x, y, pressure normalised 0..1; tilt in degrees."""
        p = self.pen
        was = self.pen_flags
        eraser = bool(flags & PEN_ERASER)
        tool = e.BTN_TOOL_RUBBER if eraser else e.BTN_TOOL_PEN
        in_range = bool(flags & PEN_IN_RANGE)
        if was & PEN_IN_RANGE and (not in_range or bool(was & PEN_ERASER) != eraser):
            # leaving, or switching between pen and eraser: end the old tool first
            p.write(e.EV_KEY, e.BTN_TOUCH, 0)
            p.write(e.EV_ABS, e.ABS_PRESSURE, 0)
            p.write(e.EV_KEY, e.BTN_TOOL_RUBBER if was & PEN_ERASER else e.BTN_TOOL_PEN, 0)
            p.syn()
            was = 0
        if not in_range:
            self.pen_flags = 0
            return
        p.write(e.EV_ABS, e.ABS_X, self._px(x, self.w * PEN_SUBPIXELS))
        p.write(e.EV_ABS, e.ABS_Y, self._px(y, self.h * PEN_SUBPIXELS))
        p.write(e.EV_ABS, e.ABS_TILT_X, max(-90, min(90, tilt_x)))
        p.write(e.EV_ABS, e.ABS_TILT_Y, max(-90, min(90, tilt_y)))
        touching = bool(flags & PEN_TOUCHING)
        p.write(e.EV_ABS, e.ABS_PRESSURE, round(max(0.0, min(1.0, pressure)) * PRESSURE_MAX) if touching else 0)
        if not was & PEN_IN_RANGE:
            p.write(e.EV_KEY, tool, 1)
        p.write(e.EV_KEY, e.BTN_TOUCH, 1 if touching else 0)
        p.write(e.EV_KEY, e.BTN_STYLUS, 1 if flags & PEN_BUTTON else 0)
        p.syn()
        self.pen_flags = flags

    def release_all(self):
        """Lift every finger and take the pen out of range (e.g. when the tablet disconnects)."""
        if self.slots:
            self.touches([])
        if self.pen_flags:
            self.pen_sample(0, 0, 0, 0, 0, 0)

    def close(self):
        self.release_all()
        self.touch.close()
        self.pen.close()
        _settings("touchscreen", "touchscreens", TOUCH_PRODUCT).reset("output")
        _settings("tablet", "tablets", PEN_PRODUCT).reset("output")

    @staticmethod
    def _px(v, size):
        return max(0, min(size - 1, round(v * (size - 1))))
