#!/usr/bin/env python3
"""USB Display: use a Galaxy Tab as a second screen over USB (laptop app).

A small GNOME app around streamer.py: shows whether the tablet is ready, installs
the tablet app and the cursor helper, and starts/stops streaming with the chosen
position, size, refresh rate and quality.
"""
import json
import os
import shutil
import signal
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pointer  # noqa: E402

APP_ID = "dev.usbdisplay.UsbDisplay"
VERSION = "1.0"
TABLET_PACKAGE = "dev.usbdisplay"
SETTINGS_FILE = Path(GLib.get_user_config_dir()) / "usb-display" / "settings.json"

POSITIONS = [("right", "Right of the laptop"), ("left", "Left of the laptop"),
             ("above", "Above the laptop"), ("below", "Below the laptop")]
SIZES = [(2.0, "Like the laptop (200%)"), (1.5, "More space (150%)"),
         (1.0, "Most space (100%)")]
RATES = [(120, "120 Hz, smoothest"), (60, "60 Hz, lighter on the laptop")]
QUALITIES = [("balanced", "Balanced", ["--codec", "h264", "--kbps", "20000"]),
             ("sharp", "Sharper text", ["--codec", "hevc", "--kbps", "30000"])]
DEFAULTS = {"position": "right", "scale": 2.0, "fps": 120, "quality": "balanced"}


def find_adb():
    for candidate in (os.environ.get("ADB"), Path.home() / "Android/Sdk/platform-tools/adb",
                      shutil.which("adb")):
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def find_apk():
    for candidate in (HERE.parent / "usb-display.apk",  # installed layout
                      HERE.parent / "android/app/build/outputs/apk/release/app-release.apk",
                      HERE.parent / "android/app/build/outputs/apk/debug/app-debug.apk"):
        if candidate.exists():
            return str(candidate)
    return None


def load_settings():
    try:
        return {**DEFAULTS, **json.loads(SETTINGS_FILE.read_text())}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2))


def run_async(argv, callback):
    """Run a command; callback(ok, stdout, stderr) on the main loop."""
    try:
        proc = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as e:
        callback(False, "", e.message)
        return

    def done(p, result):
        try:
            _ok, out, err = p.communicate_utf8_finish(result)
            callback(p.get_successful(), out or "", err or "")
        except GLib.Error as e:
            callback(False, "", e.message)

    proc.communicate_utf8_async(None, None, done)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="USB Display", default_width=460, default_height=820)
        self.settings = load_settings()
        self.adb = find_adb()
        self.tablet = "unknown"      # absent | unauthorized | no-app | ready
        self.proc = None             # running streamer
        self.stream_state = None     # starting | waiting | streaming | disconnected
        self.edge = "right"
        self.busy = False            # installing something
        self.close_after_stop = False
        self.last_error = None
        self.stats_text = None

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("About USB Display", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main menu"))
        view.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_top=12, margin_bottom=24, margin_start=18, margin_end=18)

        # status
        self.icon = Gtk.Image(icon_name=APP_ID, pixel_size=112)
        self.title = Gtk.Label(css_classes=["title-1"], wrap=True, justify=Gtk.Justification.CENTER)
        self.subtitle = Gtk.Label(css_classes=["dim-label"], wrap=True,
                                  justify=Gtk.Justification.CENTER)
        status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6)
        for w in (self.icon, self.title, self.subtitle):
            status.append(w)
        box.append(status)

        self.button = Gtk.Button(halign=Gtk.Align.CENTER, width_request=220, height_request=46,
                                 css_classes=["pill"])
        self.button.connect("clicked", self.on_button)
        box.append(self.button)

        # display settings
        display = Adw.PreferencesGroup(title="Display",
                                       description="Changes apply the next time you press Start.")
        self.position_row = self.combo(display, "Tablet position", POSITIONS, "position",
                                       "preferences-desktop-display-symbolic")
        self.size_row = self.combo(display, "Size", SIZES, "scale",
                                   "zoom-in-symbolic")
        self.rate_row = self.combo(display, "Refresh rate", RATES, "fps",
                                   "media-playback-start-symbolic")
        self.quality_row = self.combo(display, "Picture quality",
                                      [(k, label) for k, label, _ in QUALITIES], "quality",
                                      "image-x-generic-symbolic")
        box.append(display)

        # setup
        setup = Adw.PreferencesGroup(title="Setup")
        self.tablet_row = Adw.ActionRow(title="Tablet")
        self.tablet_row.add_prefix(Gtk.Image(icon_name="phone-symbolic"))
        self.install_app_btn = Gtk.Button(label="Install App", valign=Gtk.Align.CENTER)
        self.install_app_btn.connect("clicked", self.on_install_app)
        self.tablet_row.add_suffix(self.install_app_btn)
        setup.add(self.tablet_row)

        self.cursor_row = Adw.ActionRow(title="Smooth cursor")
        self.cursor_row.add_prefix(Gtk.Image(icon_name="input-mouse-symbolic"))
        self.install_helper_btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
        self.install_helper_btn.connect("clicked", self.on_install_helper)
        self.cursor_row.add_suffix(self.install_helper_btn)
        setup.add(self.cursor_row)
        box.append(setup)

        clamp = Adw.Clamp(maximum_size=440, child=box)
        view.set_content(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        self.connect("close-request", self.on_close_request)
        self.refresh_helper()
        self.update_ui()
        self.poll_tablet()
        GLib.timeout_add_seconds(2, self.poll_tablet)

    # -- building blocks ---------------------------------------------------------

    def combo(self, group, title, options, key, icon):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([label for _, label in options]))
        row.add_prefix(Gtk.Image(icon_name=icon))
        values = [v for v, _ in options]
        current = self.settings.get(key, DEFAULTS[key])
        row.set_selected(values.index(current) if current in values else 0)

        def changed(r, _pspec):
            self.settings[key] = values[r.get_selected()]
            save_settings(self.settings)

        row.connect("notify::selected", changed)
        group.add(row)
        return row

    def toast(self, text, timeout=4):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=timeout))

    # -- state → UI --------------------------------------------------------------

    def update_ui(self):
        streaming = self.proc is not None
        for row in (self.position_row, self.size_row, self.rate_row, self.quality_row):
            row.set_sensitive(not streaming)

        if streaming:
            self.button.set_label("Stop")
            self.button.set_css_classes(["pill", "destructive-action"])
            self.button.set_sensitive(self.stream_state != "stopping")
            title, sub = {
                "starting": ("Starting…", "Creating the tablet's display."),
                "waiting": ("Opening the tablet app…", "It should appear on the tablet in a moment."),
                "streaming": ("Streaming", f"Move the mouse off the {self.edge} edge of your screen."),
                "disconnected": ("Tablet disconnected", "Plug the cable back in; it reconnects by itself."),
                "stopping": ("Stopping…", ""),
            }.get(self.stream_state, ("Starting…", ""))
            if self.stream_state == "streaming" and self.stats_text:
                sub = f"{self.stats_text}\n{sub}"
        else:
            self.button.set_label("Start")
            self.button.set_css_classes(["pill", "suggested-action"])
            self.button.set_sensitive(self.tablet == "ready" and not self.busy)
            title, sub = {
                "absent": ("Connect your tablet",
                           "Plug the tablet in with a USB cable and turn on USB debugging "
                           "(Settings → Developer options)."),
                "unauthorized": ("Allow USB debugging", "Tap “Allow” on the tablet."),
                "no-app": ("Install the tablet app", "Use “Install App” below."),
                "ready": ("Ready", "Press Start to use the tablet as a second screen."),
                "no-adb": ("adb not found", "Install Android platform tools (adb)."),
            }.get(self.tablet, ("Looking for the tablet…", ""))
            if self.last_error:
                sub = f"{self.last_error}\n\n{sub}"
        self.title.set_label(title)
        self.subtitle.set_label(sub)

        tablet_text = {
            "absent": "Not connected", "unauthorized": "Waiting for you to allow USB debugging",
            "no-app": "Connected, app not installed", "ready": "Connected, app installed",
            "no-adb": "adb not found",
        }.get(self.tablet, "Checking…")
        self.tablet_row.set_subtitle(tablet_text)
        self.install_app_btn.set_label("Reinstall" if self.tablet == "ready" else "Install App")
        self.install_app_btn.set_visible(self.tablet in ("no-app", "ready"))
        self.install_app_btn.set_sensitive(not self.busy and not streaming and find_apk() is not None)

    def refresh_helper(self):
        state = pointer.extension_state()
        self.cursor_row.set_subtitle({
            "active": "On (GNOME Shell helper active)",
            "installed": "Installed; log out and back in to turn it on",
            "missing": "Off; the cursor updates about 20 times a second",
        }[state])
        self.install_helper_btn.set_visible(state == "missing")

    # -- tablet detection ----------------------------------------------------------

    def poll_tablet(self):
        if self.proc is not None or self.busy:
            return GLib.SOURCE_CONTINUE
        if not self.adb:
            self.tablet = "no-adb"
            self.update_ui()
            return GLib.SOURCE_CONTINUE

        def got_devices(ok, out, _err):
            states = [line.split("\t")[1] for line in out.splitlines()[1:] if "\t" in line]
            if "device" in states:
                run_async([self.adb, "shell", "pm", "path", TABLET_PACKAGE], got_package)
            else:
                self.tablet = "unauthorized" if "unauthorized" in states else "absent"
                self.update_ui()

        def got_package(ok, out, _err):
            self.tablet = "ready" if out.strip().startswith("package:") else "no-app"
            self.update_ui()

        run_async([self.adb, "devices"], got_devices)
        return GLib.SOURCE_CONTINUE

    # -- installing ----------------------------------------------------------------

    def on_install_app(self, _btn):
        apk = find_apk()
        if not apk:
            self.toast("The tablet app (APK) wasn't found next to this app.")
            return
        self.busy = True
        self.install_app_btn.set_label("Installing…")
        self.update_ui()

        def done(ok, out, err):
            self.busy = False
            if ok and "Success" in out:
                self.toast("Tablet app installed.")
                self.last_error = None
            else:
                self.toast("Couldn't install the tablet app.")
                lines = (err or out).strip().splitlines()
                self.last_error = lines[-1] if lines else "adb install failed."
            self.poll_tablet()

        run_async([self.adb, "install", "-r", apk], done)

    def on_install_helper(self, _btn):
        script = HERE / "install-extension.sh"

        def done(ok, out, err):
            self.refresh_helper()
            if ok:
                self.toast("Cursor helper installed. Log out and back in to turn it on.", timeout=8)
            else:
                self.toast("Couldn't install the cursor helper.")

        run_async(["sh", str(script)], done)

    # -- streaming -------------------------------------------------------------------

    def on_button(self, _btn):
        if self.proc is None:
            self.start()
        else:
            self.stop()

    def start(self):
        s = self.settings
        quality = next(args for key, _label, args in QUALITIES if key == s["quality"])
        argv = [sys.executable, str(HERE / "streamer.py"), "--json",
                "--position", s["position"], "--scale", str(s["scale"]), "--fps", str(s["fps"]),
                *quality]
        launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
        if self.adb:
            launcher.setenv("ADB", self.adb, True)
        try:
            self.proc = launcher.spawnv(argv)
        except GLib.Error as e:
            self.toast(f"Couldn't start streaming: {e.message}")
            return
        self.stream_state = "starting"
        self.stats_text = None
        self.last_error = None
        self.reader = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        self.reader.read_line_async(GLib.PRIORITY_DEFAULT, None, self.on_line)
        self.proc.wait_async(None, self.on_exit)
        self.update_ui()

    def stop(self):
        if self.proc is None:
            return
        self.stream_state = "stopping"
        self.proc.send_signal(signal.SIGINT)  # streamer cleans up the display and adb
        proc = self.proc
        GLib.timeout_add_seconds(8, lambda: (proc.force_exit() if self.proc is proc else None, False)[1])
        self.update_ui()

    def on_line(self, stream, result):
        try:
            line, _length = stream.read_line_finish_utf8(result)
        except GLib.Error:
            return
        if line is None:
            return  # end of output
        line = line.strip()
        if line.startswith("{"):
            try:
                self.on_event(json.loads(line))
            except ValueError:
                pass
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.on_line)

    def on_event(self, ev):
        kind = ev.get("event")
        if self.stream_state == "stopping" and kind not in ("stopped", "error"):
            return
        if kind == "monitor":
            self.edge = ev.get("edge", "right")
        elif kind == "streaming":
            self.stream_state = "waiting"
        elif kind == "connected":
            self.stream_state = "streaming"
        elif kind == "disconnected":
            self.stream_state = "disconnected"
        elif kind == "stats":
            parts = [f"{ev.get('tablet_fps', ev.get('fps', 0)):.0f} fps"]
            if "latency_ms" in ev:
                parts.append(f"about {ev['latency_ms']} ms behind")
            self.stats_text = " · ".join(parts)
            if self.stream_state in ("waiting", "disconnected"):
                self.stream_state = "streaming"
        elif kind == "error":
            self.last_error = ev.get("text", "Something went wrong.")
            self.toast(self.last_error, timeout=8)
        self.update_ui()

    def on_exit(self, proc, result):
        try:
            proc.wait_finish(result)
        except GLib.Error:
            pass
        failed = not proc.get_successful() and self.stream_state != "stopping"
        self.proc = None
        self.stream_state = None
        if failed and not self.last_error:
            self.last_error = "Streaming stopped unexpectedly."
        self.update_ui()
        self.poll_tablet()
        if self.close_after_stop:
            self.close()

    def on_close_request(self, _win):
        if self.proc is not None:
            self.close_after_stop = True
            self.stop()
            return True  # close once the streamer has cleaned up
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self.on_about)
        self.add_action(about)

    def do_startup(self):
        Adw.Application.do_startup(self)
        # Running from the source tree: find the icon next to the code.
        data = HERE.parent / "data"
        if data.is_dir():
            from gi.repository import Gdk
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(data))

    def do_activate(self):
        win = self.props.active_window or Window(self)
        win.present()
        shot = os.environ.get("USB_DISPLAY_SCREENSHOT")  # for testing: save the window as PNG
        if shot:
            GLib.timeout_add(1500, lambda: (save_screenshot(win, shot), self.quit(), False)[2])

    def on_about(self, *_):
        Adw.AboutDialog(application_name="USB Display", application_icon=APP_ID, version=VERSION,
                        comments="Use your Galaxy Tab as a second screen over USB.",
                        developer_name="Andrew").present(self.props.active_window)


def save_screenshot(widget, path):
    gi.require_version("Graphene", "1.0")
    from gi.repository import Graphene
    w, h = widget.get_width(), widget.get_height()
    snap = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(widget).snapshot(snap, w, h)
    texture = widget.get_native().get_renderer().render_texture(
        snap.to_node(), Graphene.Rect().init(0, 0, w, h))
    texture.save_to_png(path)


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
