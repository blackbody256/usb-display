#!/usr/bin/env python3
"""USB Display host: stream a GNOME virtual monitor to the tablet app over adb.

    python3 host/streamer.py                  # 2560x1600, H.264 at 20 Mbps
    python3 host/streamer.py --codec hevc     # sharper text per bit
    python3 host/streamer.py --size 1920x1200 --kbps 15000

Creates the virtual monitor, sets up `adb reverse`, launches the tablet app and
streams until Ctrl+C (the virtual monitor disappears when it stops).
"""
import argparse
import collections
import json
import os
import signal
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gio, GLib, Gst, GstVideo  # noqa: E402

try:
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import GLibUnix  # noqa: E402
    signal_add = GLibUnix.signal_add
except (ValueError, ImportError):
    signal_add = GLib.unix_signal_add

sys.path.insert(0, str(Path(__file__).resolve().parent))
import displays  # noqa: E402
import pointer  # noqa: E402
from portal import CURSOR_METADATA, PortalError, VirtualMonitorSession  # noqa: E402

ADB = os.environ.get("ADB", str(Path.home() / "Android/Sdk/platform-tools/adb"))
APP_PACKAGE = "dev.usbdisplay"
APP_ACTIVITY = f"{APP_PACKAGE}/.MainActivity"
SOCKET_NAME = "usbdisplay"
PORT = 27183

# Wire format (see protocol.md): [type u8][flags u8][reserved u16][length u32][pts_us u64]
HEADER = struct.Struct(">BBHIQ")
MSG_CONFIG, MSG_FRAME, MSG_PING, MSG_PONG, MSG_STATS, MSG_KEYFRAME_REQUEST = 1, 2, 3, 4, 5, 6
MSG_CURSOR = 7
FLAG_KEY = 1
CODEC_H264, CODEC_HEVC = 0, 1

# Intel low-power encoders, tuned for latency: CBR, no B-frames, one reference.
# The parser repeats SPS/PPS before every keyframe so the tablet can join any time.
CODECS = {
    "h264": (
        "vah264lpenc bitrate={kbps} rate-control=cbr b-frames=0 key-int-max={gop} "
        "ref-frames=1 target-usage=7",
        "h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au",
        CODEC_H264,
    ),
    "hevc": (
        "vah265lpenc bitrate={kbps} rate-control=cbr b-frames=0 key-int-max={gop} "
        "ref-frames=1 target-usage=7",
        "h265parse config-interval=-1 ! video/x-h265,stream-format=byte-stream,alignment=au",
        CODEC_HEVC,
    ),
}


def adb(*args, check=True):
    return subprocess.run([ADB, *args], capture_output=True, text=True, check=check)


def recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("tablet closed the connection")
        data += chunk
    return bytes(data)


class Client:
    """The connected tablet app."""

    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.alive = True
        self.need_key = True  # don't send delta frames until it has a keyframe
        self.stats = {}
        self.rtt_ms = None

    def send(self, type_, payload=b"", flags=0, pts=0):
        if not self.alive:
            return
        try:
            with self.lock:
                self.sock.sendall(HEADER.pack(type_, flags, 0, len(payload), pts) + payload)
        except OSError:
            self.alive = False

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Streamer:
    def __init__(self, args):
        self.args = args
        self.width, self.height = (int(n) for n in args.size.lower().split("x"))
        self.encode_el, self.parse_el, self.codec_id = CODECS[args.codec]
        self.client = None
        self.loop = GLib.MainLoop()
        self.session = None
        self.capture = self.pipeline = self.encoded_sink = None
        self.server = None
        self.t_in = collections.deque()
        self.window = {"frames": 0, "bytes": 0, "lat": [], "start": time.monotonic()}
        self.error = None
        self.last_info = None
        self.stopping = False
        self.cursor = None  # (x, y) in stream pixels while the pointer is on the tablet
        self.connector = None
        self.monitor_rect = None  # (x, y, w, h, scale) of the tablet monitor in the desktop layout
        self.shell_pointer = None  # smooth pointer feed from the GNOME Shell extension, if active
        self.scale = 1.0
        self.cursor_size = Gio.Settings.new("org.gnome.desktop.interface").get_int("cursor-size")

    def say(self, event, text, **data):
        """Report progress: readable text, or one JSON object per line with --json
        (that's how the USB Display laptop app follows the streamer)."""
        if self.args.json:
            print(json.dumps({"event": event, "text": text, **data}), flush=True)
        else:
            print(text, file=sys.stderr if event in ("error", "warning") else sys.stdout, flush=True)

    def fail(self, text, **data):
        self.say("error", text, **data)
        sys.exit(1)

    # -- setup -----------------------------------------------------------------

    def setup_adb(self):
        state = adb("get-state", check=False).stdout.strip()
        if state != "device":
            self.fail(f"Tablet not ready (adb state: {state or 'not connected'}). "
                      "Plug it in and allow USB debugging.", reason="no-tablet")
        if not adb("shell", "pm", "path", APP_PACKAGE, check=False).stdout.strip():
            self.fail("Tablet app not installed. Install it from the USB Display app, or run: "
                      "cd android && ./gradlew installDebug", reason="no-app")
        # Unix socket first (app prefers it), TCP as a fallback.
        adb("reverse", f"localabstract:{SOCKET_NAME}", f"tcp:{PORT}")
        adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")

    def cleanup_adb(self):
        adb("reverse", "--remove", f"localabstract:{SOCKET_NAME}", check=False)
        adb("reverse", "--remove", f"tcp:{PORT}", check=False)

    def build_pipelines(self, fd, node_id):
        # Capture and encode are separate pipelines bridged by appsink → appsrc:
        # pipewiresrc reports itself as not live, which makes the VA encoder hold
        # 2 frames (+33 ms). A live appsrc keeps it in low-latency mode.
        self.capture = Gst.parse_launch(
            f"pipewiresrc name=src fd={fd} path={node_id} do-timestamp=true "
            f"keepalive-time={self.args.keepalive_ms} ! "
            "appsink name=frames sync=false max-buffers=1 drop=true emit-signals=true")
        encode = self.encode_el.format(kbps=self.args.kbps, gop=self.args.gop)
        self.pipeline = Gst.parse_launch(
            "appsrc name=feed is-live=true do-timestamp=true format=time "
            "max-buffers=2 leaky-type=downstream ! identity name=tap_in ! "
            "vapostproc ! video/x-raw(memory:VAMemory),format=NV12 ! "
            f"{encode} ! {self.parse_el} ! "
            "appsink name=encoded sync=false emit-signals=true max-buffers=8")

        feed = self.pipeline.get_by_name("feed")
        # appsink accepts anything, so tell pipewiresrc exactly which DMA-BUF
        # formats/modifiers the converter can import, at our size.
        accepted = self.pipeline.get_by_name("tap_in").get_static_pad("src").peer_query_caps(None)
        # The virtual monitor's refresh rate follows the negotiated max-framerate.
        wanted = Gst.Caps.from_string(
            f"video/x-raw(memory:DMABuf),width={self.width},height={self.height},"
            f"max-framerate=(fraction){self.args.fps}/1")
        caps = accepted.intersect(wanted)
        if caps.is_empty():
            raise RuntimeError("Intel converter can't import GNOME's DMA-BUF frames")
        frames = self.capture.get_by_name("frames")
        frames.set_property("caps", caps)

        def on_frame(sink):
            sample = sink.emit("pull-sample")
            if sample is not None:
                feed.emit("push-sample", sample)  # by reference, no copy
            return Gst.FlowReturn.OK

        frames.connect("new-sample", on_frame)
        self.capture.get_by_name("src").get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self.on_capture_buffer)
        self.pipeline.get_by_name("tap_in").get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self.on_encoder_input)
        self.encoded_sink = self.pipeline.get_by_name("encoded")
        self.encoded_sink.connect("new-sample", self.on_encoded)

        for p in (self.capture, self.pipeline):
            bus = p.get_bus()
            bus.add_signal_watch()
            bus.connect("message", self.on_bus_message)

    # -- media callbacks (streaming threads) ------------------------------------

    def on_capture_buffer(self, _pad, info):
        # GNOME 50 doesn't draw the cursor into virtual monitors, so the stream runs in
        # metadata cursor mode: pipewiresrc attaches the pointer position as a "cursor"
        # region on each buffer (none = pointer is elsewhere). The tablet draws it.
        if self.shell_pointer is not None:
            return Gst.PadProbeReturn.OK  # the extension's feed is smoother; use that
        roi = GstVideo.buffer_get_video_region_of_interest_meta_id(info.get_buffer(), 0)
        cursor = None
        if roi is not None and GLib.quark_to_string(roi.roi_type) == "cursor":
            cursor = (roi.x, roi.y)
        if cursor != self.cursor:
            self.cursor = cursor
            self.send_cursor(self.client)
        return Gst.PadProbeReturn.OK

    def on_pointer_moved(self, x, y):
        """Pointer position from the GNOME Shell extension, in desktop coordinates."""
        cursor = None
        r = self.monitor_rect
        if r and r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]:
            scale = self.width / r[2]  # desktop units → stream pixels
            cursor = (round((x - r[0]) * scale), round((y - r[1]) * scale))
        if cursor != self.cursor:
            self.cursor = cursor
            self.send_cursor(self.client)

    def refresh_monitor_rect(self):
        if self.connector:
            self.monitor_rect = displays.logical_rect(self.connector)

    def start_pointer_feed(self):
        state = pointer.extension_state()
        if state == "active":
            feed = pointer.ShellPointer(self.on_pointer_moved)
            if feed.start():
                self.shell_pointer = feed
                self.say("cursor", "Cursor: smooth (GNOME Shell helper active).", mode="smooth")
                return
        hint = {"missing": "install it with: host/install-extension.sh",
                "installed": "log out and back in to activate it"}.get(state, "it didn't start")
        self.say("cursor", f"Cursor: basic, about 20 updates/s. For a smooth cursor, use the GNOME "
                 f"Shell helper ({hint}).", mode="basic", helper=state)

    def send_cursor(self, client):
        if client and client.alive:
            x, y = self.cursor or (0, 0)
            size = round(self.cursor_size * self.scale)
            client.send(MSG_CURSOR, struct.pack(">iiHB", x, y, size, 1 if self.cursor else 0))

    def on_encoder_input(self, _pad, _info):
        self.t_in.append(time.monotonic_ns())
        return Gst.PadProbeReturn.OK

    def on_encoded(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        now = time.monotonic_ns()
        t0 = self.t_in.popleft() if self.t_in else None  # no B-frames → FIFO order
        buf = sample.get_buffer()
        key = not buf.has_flags(Gst.BufferFlags.DELTA_UNIT)
        data = buf.extract_dup(0, buf.get_size())

        client = self.client
        if client and client.alive and (key or not client.need_key):
            client.send(MSG_FRAME, data, FLAG_KEY if key else 0, now // 1000)
            if key:
                client.need_key = False
            w = self.window
            w["frames"] += 1
            w["bytes"] += len(data)
            if t0 is not None:
                w["lat"].append((now - t0) / 1e6)
        return Gst.FlowReturn.OK

    def force_keyframe(self):
        if self.encoded_sink is not None:
            ev = GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0)
            self.encoded_sink.send_event(ev)  # travels upstream to the encoder

    def on_bus_message(self, _bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            self.error = f"[{msg.src.get_name()}] {err.message}"
            self.say("error", f"Pipeline error: {self.error}", detail=dbg or "")
            self.loop.quit()

    # -- tablet connection --------------------------------------------------------

    def serve(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", PORT))
        srv.listen(1)
        self.server = srv
        threading.Thread(target=self.accept_loop, daemon=True).start()

    def accept_loop(self):
        while True:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return  # server closed on shutdown
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if self.client:
                self.client.close()
            client = Client(sock)
            self.client = client
            client.send(MSG_CONFIG, struct.pack(">IIB", self.width, self.height, self.codec_id))
            self.send_cursor(client)
            self.force_keyframe()
            self.say("connected", "Tablet connected.")
            threading.Thread(target=self.read_loop, args=(client,), daemon=True).start()

    def read_loop(self, client):
        try:
            while client.alive:
                type_, _flags, _r, length, _pts = HEADER.unpack(recv_exact(client.sock, HEADER.size))
                payload = recv_exact(client.sock, length) if length else b""
                if type_ == MSG_PONG and len(payload) >= 8:
                    client.rtt_ms = (time.monotonic_ns() - struct.unpack(">Q", payload[:8])[0]) / 1e6
                elif type_ == MSG_STATS:
                    client.stats = json.loads(payload)
                elif type_ == MSG_KEYFRAME_REQUEST:
                    self.force_keyframe()
        except (OSError, ConnectionError, ValueError):
            pass
        if client.alive:
            client.alive = False
        if self.client is client and not self.stopping:
            self.say("disconnected", "Tablet disconnected. Waiting for it to reconnect…")

    # -- periodic work (main loop) ------------------------------------------------

    def ping(self):
        c = self.client
        if c and c.alive:
            c.send(MSG_PING, struct.pack(">Q", time.monotonic_ns()))
        return GLib.SOURCE_CONTINUE

    def report(self):
        w, self.window = self.window, {"frames": 0, "bytes": 0, "lat": [],
                                       "start": time.monotonic()}
        c = self.client
        if not (c and c.alive):
            return GLib.SOURCE_CONTINUE
        secs = time.monotonic() - w["start"]
        enc = statistics.median(w["lat"]) if w["lat"] else None
        s = c.stats
        data = {"fps": round(w["frames"] / secs, 1), "mbps": round(w["bytes"] * 8 / secs / 1e6, 2)}
        line = f"sent {w['frames'] / secs:4.0f} fps {w['bytes'] * 8 / secs / 1e6:5.1f} Mbps"
        if enc is not None:
            line += f" | encode {enc:4.1f} ms"
            data["encode_ms"] = round(enc, 1)
        if c.rtt_ms is not None:
            line += f" | USB rtt {c.rtt_ms:4.1f} ms"
            data["rtt_ms"] = round(c.rtt_ms, 1)
        if s:
            dec = s.get("decode_ms", -1)
            line += (f" | tablet: {s.get('decoded_fps', 0):3.0f} fps, decode {dec:4.1f} ms"
                     f" (p95 {s.get('decode_p95_ms', -1):4.1f}), dropped {s.get('dropped', 0)}")
            data.update(tablet_fps=s.get("decoded_fps", 0), decode_ms=dec, dropped=s.get("dropped", 0))
            if enc is not None and c.rtt_ms is not None and dec >= 0:
                # + display: up to one 120 Hz refresh plus compositing, not measured
                line += f" | encode+USB+decode ≈ {enc + c.rtt_ms / 2 + dec:4.0f} ms"
                data["latency_ms"] = round(enc + c.rtt_ms / 2 + dec)
            info = (s.get("decoder"), s.get("transport"), s.get("unix_error"))
            if info != self.last_info:
                self.last_info = info
                self.say("tablet", f"Tablet: decoder {info[0]}, via {info[1]}"
                         + (f" (unix socket failed: {info[2]})" if info[2] else ""),
                         decoder=info[0], transport=info[1])
        self.say("stats", line, **data)
        return GLib.SOURCE_CONTINUE

    # -- run -----------------------------------------------------------------------

    def run(self):
        Gst.init(None)
        self.setup_adb()
        self.say("starting", "Requesting virtual monitor (approve the dialog if one appears)…")
        monitors_before = displays.connectors()
        self.session = VirtualMonitorSession(cursor_mode=CURSOR_METADATA)
        try:
            fd, node_id, _props = self.session.open()
        except PortalError as e:
            self.cleanup_adb()
            self.fail(f"Couldn't create the virtual monitor: {e}", reason="portal")
        try:
            self.build_pipelines(fd, node_id)
            self.pipeline.set_state(Gst.State.PLAYING)
            self.capture.set_state(Gst.State.PLAYING)
            self.place_monitor(monitors_before)
            self.refresh_monitor_rect()
            displays.on_monitors_changed(self.refresh_monitor_rect)
            self.start_pointer_feed()
            self.serve()
            if not self.args.no_launch:
                adb("shell", "am", "start", "-n", APP_ACTIVITY, check=False)
            self.say("streaming", f"Streaming {self.width}x{self.height} at {self.args.fps} Hz, "
                     f"{self.args.codec.upper()} {self.args.kbps / 1000:.0f} Mbps. Ctrl+C to stop.")
            GLib.timeout_add_seconds(1, self.ping)
            GLib.timeout_add_seconds(2, self.report)
            signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self.stop)
            signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.stop)
            self.loop.run()
        finally:
            self.stopping = True
            if self.shell_pointer:
                self.shell_pointer.stop()
            if self.client:
                self.client.close()
            if self.server:
                self.server.close()
            for p in (self.capture, self.pipeline):
                if p is not None:
                    p.set_state(Gst.State.NULL)
            self.session.close()
            self.cleanup_adb()
            self.say("stopped", "Stopped; virtual monitor removed.")
        if self.error:
            sys.exit(1)

    def stop(self):
        self.loop.quit()
        return GLib.SOURCE_REMOVE

    def place_monitor(self, monitors_before):
        """Scale the new virtual monitor and put it where the tablet physically is.
        GNOME Settings doesn't list virtual monitors, so this is the only place to do it."""
        connector = displays.wait_for_new_monitor(monitors_before)
        self.connector = connector
        if connector is None:
            self.say("warning", "The virtual monitor didn't appear in GNOME's display list.")
            return
        try:
            scale, (x, y), (w, h) = displays.arrange(connector, self.args.position, self.args.scale)
            self.scale = scale
            self.send_cursor(self.client)
            self.refresh_monitor_rect()
        except (GLib.Error, RuntimeError) as e:
            self.say("warning", f"Couldn't arrange the tablet's monitor ({e}); GNOME placed it "
                     "to the right at 100%.")
            return
        edge = {"right": "right", "left": "left", "above": "top", "below": "bottom"}[self.args.position]
        self.say("monitor", f"Tablet monitor {connector}: {self.args.position} of your screen at "
                 f"{scale:.0%} scale ({w}x{h} desktop space at {x},{y}). Move the mouse off the "
                 f"{edge} edge to reach it.", connector=connector, position=self.args.position,
                 scale=scale, edge=edge)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", default="2560x1600", help="virtual monitor size (tablet: 2560x1600)")
    ap.add_argument("--codec", choices=CODECS, default="h264")
    ap.add_argument("--fps", type=int, default=120,
                    help="refresh rate of the tablet monitor (the tablet's screen is 120 Hz)")
    ap.add_argument("--kbps", type=int, default=20000, help="video bitrate")
    ap.add_argument("--gop", type=int, default=240, help="max frames between keyframes")
    ap.add_argument("--keepalive-ms", type=int, default=100,
                    help="re-encode a still screen this often so its quality sharpens")
    ap.add_argument("--position", choices=displays.POSITIONS, default="right",
                    help="where the tablet sits relative to your laptop screen")
    ap.add_argument("--scale", type=float, default=2.0,
                    help="tablet UI scale; 2.0 makes things the same physical size as on the laptop")
    ap.add_argument("--no-launch", action="store_true", help="don't start the tablet app")
    ap.add_argument("--json", action="store_true",
                    help="report progress as JSON lines (used by the USB Display app)")
    Streamer(ap.parse_args()).run()


if __name__ == "__main__":
    main()
