"""Smooth pointer position from the USB Display GNOME Shell extension.

GNOME 50 doesn't draw the cursor into virtual monitors, and the cursor metadata
that does come with the screen cast reaches us at only ~20 updates/s (pipewiresrc
drops the cursor-only buffers). The extension in host/gnome-extension reports the
pointer at full rate over D-Bus instead. Without it, the streamer falls back to
the screen-cast metadata.
"""
from gi.repository import Gio, GLib

UUID = "usb-display@usbdisplay.dev"
SHELL = "org.gnome.Shell"
PATH = "/dev/usbdisplay/Pointer"
IFACE = "dev.usbdisplay.Pointer"
EXTENSION_ACTIVE = 1  # org.gnome.Shell.Extensions state: ENABLED/ACTIVE


def extension_state():
    """'active', 'installed' (needs log out/in or enabling), or 'missing'."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        (info,) = bus.call_sync(SHELL, "/org/gnome/Shell", "org.gnome.Shell.Extensions",
                                "GetExtensionInfo", GLib.Variant("(s)", (UUID,)),
                                GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, -1,
                                None).unpack()
    except GLib.Error:
        return "missing"
    if not info:
        return "missing"
    return "active" if info.get("state") == EXTENSION_ACTIVE else "installed"


class ShellPointer:
    """Calls `on_move(x, y)` (global logical coordinates) on the GLib main loop."""

    def __init__(self, on_move, interval_ms=5):
        self.on_move = on_move
        self.interval_ms = interval_ms
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sub = 0

    def start(self):
        self.sub = self.bus.signal_subscribe(
            None, IFACE, "Moved", PATH, None, Gio.DBusSignalFlags.NONE,
            lambda _c, _s, _p, _i, _sig, params: self.on_move(*params.unpack()))
        try:
            self.bus.call_sync(SHELL, PATH, IFACE, "Start", GLib.Variant("(u)", (self.interval_ms,)),
                               None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error:
            self.stop()
            return False
        return True

    def stop(self):
        if self.sub:
            self.bus.signal_unsubscribe(self.sub)
            self.sub = 0
            try:
                self.bus.call_sync(SHELL, PATH, IFACE, "Stop", None, None,
                                   Gio.DBusCallFlags.NONE, 1000, None)
            except GLib.Error:
                pass
