#!/usr/bin/env python3
"""Fullscreen a constantly changing test scene on one monitor.

Helper for spike 0a: GNOME only sends screen-capture frames when something
changes, so this keeps the virtual monitor busy at its full refresh rate.
Shows scrolling code-like text (realistic for text sharpness), a moving block,
and a large millisecond clock (useful later for glass-to-glass latency photos).
Drawn with GTK's GPU renderer, like real apps.

    python3 test_scene.py --connector Meta-0 --seconds 30
"""
import argparse
import math
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gtk, Pango  # noqa: E402

LINES = [
    f"{i:4d}  def handle_frame(self, buf): return self.encoder.push(buf)  # line {i}"
    for i in range(400)
]


def rgba(spec):
    c = Gdk.RGBA()
    c.parse(spec)
    return c


WHITE, DARK, RED = rgba("white"), rgba("#1a1a1a"), rgba("#d91a1a")
PANEL, GREEN = rgba("rgba(0,0,0,0.85)"), rgba("#33ff33")


def rect(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


class Scene(Gtk.Widget):
    def __init__(self):
        super().__init__(hexpand=True, vexpand=True)
        self.frame = 0
        self.text_font = Pango.FontDescription.from_string("Monospace 16")
        self.clock_font = Pango.FontDescription.from_string("Monospace Bold 48")
        self.add_tick_callback(self._tick)

    def _tick(self, _widget, _clock):
        self.frame += 1
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _text(self, snap, text, font, color, x, y):
        layout = self.create_pango_layout(text)
        layout.set_font_description(font)
        snap.save()
        snap.translate(Graphene.Point().init(x, y))
        snap.append_layout(layout, color)
        snap.restore()

    def do_snapshot(self, snap):
        w, h, f = self.get_width(), self.get_height(), self.frame
        snap.append_color(WHITE, rect(0, 0, w, h))
        rows = h // 28 + 1
        self._text(snap, "\n".join(LINES[(f + r) % len(LINES)] for r in range(rows)),
                   self.text_font, DARK, 20, 10)
        x = (math.sin(f / 30) * 0.5 + 0.5) * (w - 200)
        snap.append_color(RED, rect(x, h / 2 - 100, 200, 200))
        snap.append_color(PANEL, rect(w - 540, 20, 520, 110))
        self._text(snap, f"{time.monotonic() * 1000 % 100000:08.1f}",
                   self.clock_font, GREEN, w - 520, 35)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--connector", required=True, help="monitor connector, e.g. Meta-0")
    ap.add_argument("--seconds", type=float, default=60)
    args = ap.parse_args()

    def activate(app):
        monitors = Gdk.Display.get_default().get_monitors()
        target = None
        for i in range(monitors.get_n_items()):
            m = monitors.get_item(i)
            if m.get_connector() == args.connector:
                target = m
        if target is None:
            print(f"test_scene: monitor {args.connector} not found", file=sys.stderr)
            app.quit()
            return
        win = Gtk.ApplicationWindow(application=app, title="usb-display test scene")
        win.set_child(Scene())
        win.fullscreen_on_monitor(target)
        win.present()
        GLib.timeout_add(int(args.seconds * 1000), app.quit)

    app = Gtk.Application(application_id="dev.usbdisplay.TestScene",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", activate)
    app.run([])


if __name__ == "__main__":
    main()
