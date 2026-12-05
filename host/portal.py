"""Minimal client for the xdg-desktop-portal ScreenCast API.

Asks GNOME for a *virtual* monitor (a real extra display in Settings → Displays)
and returns a PipeWire fd + node id that GStreamer's pipewiresrc can read from.
The monitor exists for as long as the session is open.
"""
import os
from pathlib import Path

from gi.repository import Gio, GLib

BUS_NAME = "org.freedesktop.portal.Desktop"
OBJ_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"

SOURCE_VIRTUAL = 4
CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 1, 2, 4
PERSIST_PERMANENT = 2  # remember the user's consent until revoked

TOKEN_FILE = Path(GLib.get_user_config_dir()) / "usb-display" / "restore_token"

# Response codes from org.freedesktop.portal.Request::Response
_CANCELLED = 1


class PortalError(RuntimeError):
    pass


class VirtualMonitorSession:
    """Context manager: `with VirtualMonitorSession() as (fd, node_id, props):`"""

    def __init__(self, cursor_mode=CURSOR_EMBEDDED, timeout_s=120):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.cursor_mode = cursor_mode
        self.timeout_s = timeout_s
        self.session = None
        self._n = 0

    # -- portal request/response plumbing ---------------------------------

    def _request(self, method, signature, args, options):
        """Call a portal method and block until its Response signal arrives."""
        self._n += 1
        token = f"usbdisplay_{os.getpid()}_{self._n}"
        path = f"{OBJ_PATH}/request/{self.sender}/{token}"
        options = {**options, "handle_token": GLib.Variant("s", token)}

        loop = GLib.MainLoop()
        out = {}

        def on_response(_conn, _sender, _path, _iface, _signal, params):
            out["code"], out["results"] = params.unpack()
            loop.quit()

        def on_timeout():
            loop.quit()
            return False

        # Subscribe before calling so a fast response can't be missed.
        sub = self.bus.signal_subscribe(None, REQUEST, "Response", path, None,
                                        Gio.DBusSignalFlags.NONE, on_response)
        timer = None
        try:
            self.bus.call_sync(BUS_NAME, OBJ_PATH, SCREENCAST, method,
                               GLib.Variant(signature, (*args, options)),
                               GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, -1, None)
            timer = GLib.timeout_add_seconds(self.timeout_s, on_timeout)
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
            if timer is not None and "code" in out:
                GLib.source_remove(timer)

        code = out.get("code")
        if code is None:
            raise PortalError(f"{method}: no answer within {self.timeout_s}s")
        if code == _CANCELLED:
            raise PortalError(f"{method}: cancelled in the permission dialog")
        if code != 0:
            raise PortalError(f"{method}: failed (response code {code})")
        return out["results"]

    # -- public API -------------------------------------------------------

    def open(self):
        """Create the virtual monitor. Returns (pipewire_fd, node_id, stream_props)."""
        res = self._request("CreateSession", "(a{sv})", (), {
            "session_handle_token": GLib.Variant("s", f"usbdisplay_s{os.getpid()}"),
        })
        self.session = res["session_handle"]

        opts = {
            "types": GLib.Variant("u", SOURCE_VIRTUAL),
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", self.cursor_mode),
            "persist_mode": GLib.Variant("u", PERSIST_PERMANENT),
        }
        token = self._load_token()
        if token:
            opts["restore_token"] = GLib.Variant("s", token)
        self._request("SelectSources", "(oa{sv})", (self.session,), opts)

        res = self._request("Start", "(osa{sv})", (self.session, ""), {})
        if res.get("restore_token"):
            self._save_token(res["restore_token"])
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("Start returned no streams")
        node_id, props = streams[0]

        ret, fds = self.bus.call_with_unix_fd_list_sync(
            BUS_NAME, OBJ_PATH, SCREENCAST, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})),
            GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fds.get(ret.unpack()[0])
        return fd, node_id, props

    def close(self):
        """Close the session; GNOME removes the virtual monitor."""
        if not self.session:
            return
        try:
            self.bus.call_sync(BUS_NAME, self.session, SESSION, "Close", None, None,
                               Gio.DBusCallFlags.NONE, -1, None)
        except GLib.Error:
            pass
        self.session = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # -- consent persistence ------------------------------------------------

    @staticmethod
    def _load_token():
        try:
            return TOKEN_FILE.read_text().strip() or None
        except OSError:
            return None

    @staticmethod
    def _save_token(token):
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token)
        TOKEN_FILE.chmod(0o600)
