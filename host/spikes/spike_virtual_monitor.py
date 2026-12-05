#!/usr/bin/env python3
"""Spike 0a: create a GNOME virtual monitor at the tablet's resolution and
encode it in real time.

1. Asks the ScreenCast portal for a virtual monitor (a permission dialog may
   appear the first time).
2. Requests its size through the PipeWire caps and checks GNOME honoured it.
3. Fullscreens a moving test scene on it so frames keep coming.
4. Encodes for N seconds, then reports what was negotiated, frame rates,
   encode latency, our CPU and gnome-shell's CPU. Saves out/virtual_<enc>.mkv.

    python3 spike_virtual_monitor.py --encoder intel --memory dmabuf
"""
import argparse
import collections
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from portal import PortalError, VirtualMonitorSession  # noqa: E402

# (convert/upload stage, encode stage). Split so latency can be measured per stage.
ENCODERS = {
    "intel": (
        "vapostproc ! video/x-raw(memory:VAMemory),format=NV12",
        "vah264lpenc bitrate={kbps} rate-control=cbr b-frames=0 "
        "key-int-max={gop} ref-frames=1 target-usage=7",
    ),
    # Older gstreamer-vaapi plugin: same Intel hardware, different frame handling.
    "intel-vaapi": (
        "vaapipostproc ! video/x-raw(memory:VASurface),format=NV12",
        "vaapih264enc rate-control=cbr bitrate={kbps} max-bframes=0 "
        "keyframe-period={gop} refs=1 quality-level=7 tune=low-power",
    ),
    "nvidia": (
        "cudaupload",
        "nvh264enc bitrate={kbps} rc-mode=cbr bframes=0 gop-size={gop} "
        "zerolatency=true preset=p1 tune=ultra-low-latency",
    ),
    "x264": (
        "videoconvert ! video/x-raw,format=I420",
        "x264enc bitrate={kbps} tune=zerolatency speed-preset=ultrafast "
        "key-int-max={gop} bframes=0",
    ),
}


def list_monitors():
    """Return {connector: info} from Mutter's DisplayConfig."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    v = bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                      "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
                      Gio.DBusCallFlags.NONE, -1, None)
    _serial, monitors, logical, _props = v.unpack()
    out = {}
    for spec, modes, mprops in monitors:
        cur = next((m for m in modes if m[6].get("is-current")), None)
        out[spec[0]] = {
            "name": mprops.get("display-name", "?"),
            "mode": f"{cur[1]}x{cur[2]}@{cur[3]:.2f}" if cur else "off",
        }
    for x, y, scale, _transform, primary, mons, _lprops in logical:
        for spec in mons:
            if spec[0] in out:
                out[spec[0]].update(pos=(x, y), scale=scale, primary=primary)
    return out


def proc_cpu_ticks(pid):
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def gnome_shell_pid():
    try:
        out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "gnome-shell"],
                             capture_output=True, text=True).stdout.split()
        return int(out[0]) if out else None
    except (OSError, ValueError):
        return None


def cpu_seconds():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", default="2560x1600")
    ap.add_argument("--encoder", choices=ENCODERS, default="intel")
    ap.add_argument("--memory", choices=["dmabuf", "system"], default="dmabuf",
                    help="dmabuf = frames stay on the GPU; system = copied to RAM")
    ap.add_argument("--kbps", type=int, default=20000)
    ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--warmup", type=float, default=2)
    ap.add_argument("--no-scene", action="store_true", help="don't show the test scene")
    args = ap.parse_args()
    width, height = (int(n) for n in args.size.lower().split("x"))

    Gst.init(None)
    before = list_monitors()
    print(f"Monitors before: {', '.join(f'{c} {m['mode']}' for c, m in before.items())}")
    print("Requesting virtual monitor (approve the dialog if one appears)...", flush=True)

    session = VirtualMonitorSession()
    try:
        fd, node_id, props = session.open()
    except PortalError as e:
        sys.exit(f"Portal error: {e}")
    print(f"Portal stream: node {node_id}, props {dict(props)}")

    mem = "(memory:DMABuf)" if args.memory == "dmabuf" else ""
    out_dir = HERE / "out"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / f"virtual_{args.encoder}_{args.memory}.mkv"
    convert, encode = ENCODERS[args.encoder]
    encode = encode.format(kbps=args.kbps, gop=120)
    # Two pipelines bridged by appsink → appsrc. pipewiresrc reports itself as
    # NOT live, which makes the VA encoder hold 2 frames in flight for
    # throughput (+33 ms at 60 fps). Feeding the encoder from a live appsrc
    # puts it in low-latency mode. Buffers (DMA-BUFs) are passed by reference.
    capture_desc = (
        f"pipewiresrc name=src fd={fd} path={node_id} do-timestamp=true keepalive-time=1000 ! "
        "appsink name=sink sync=false max-buffers=1 drop=true emit-signals=true"
    )
    encode_desc = (
        "appsrc name=feed is-live=true do-timestamp=true format=time "
        "max-buffers=2 leaky-type=downstream ! identity name=tap_in ! "
        f"{convert} ! identity name=tap_mid ! {encode} ! "
        "identity name=tap_out ! h264parse ! matroskamux ! "
        f"filesink location={out_file}"
    )
    try:
        capture = Gst.parse_launch(capture_desc)
        pipeline = Gst.parse_launch(encode_desc)
    except GLib.Error as e:
        session.close()
        sys.exit(f"Pipeline build error: {e.message}")

    feed = pipeline.get_by_name("feed")

    # appsink accepts anything, so pipewiresrc can't tell which DMA-BUF
    # formats/modifiers the converter supports. Ask the converter and give
    # appsink exactly those caps, restricted to the size we want.
    accepted = pipeline.get_by_name("tap_in").get_static_pad("src").peer_query_caps(None)
    wanted = Gst.Caps.from_string(f"video/x-raw{mem},width={width},height={height}")
    sink_caps = accepted.intersect(wanted)
    if sink_caps.is_empty():
        session.close()
        sys.exit(f"Converter accepts nothing matching {wanted.to_string()}")
    capture.get_by_name("sink").set_property("caps", sink_caps)

    def on_sample(sink):
        sample = sink.emit("pull-sample")
        if sample is not None:
            feed.emit("push-sample", sample)  # also applies caps changes
        return Gst.FlowReturn.OK

    capture.get_by_name("sink").connect("new-sample", on_sample)

    # No B-frames, so frames leave each stage in the order they entered:
    # match timestamps first-in-first-out (encoders rewrite PTS).
    q_in_mid, q_in_out, q_mid_out = (collections.deque() for _ in range(3))
    st = {"measuring": False, "in": 0, "out": 0, "bytes": 0,
          "lat": [], "lat_convert": [], "lat_encode": []}

    def on_in(_pad, _info):
        now = time.monotonic_ns()
        q_in_mid.append(now)
        q_in_out.append(now)
        if st["measuring"]:
            st["in"] += 1
        return Gst.PadProbeReturn.OK

    def on_mid(_pad, _info):
        now = time.monotonic_ns()
        t0 = q_in_mid.popleft() if q_in_mid else None
        q_mid_out.append(now)
        if st["measuring"] and t0 is not None:
            st["lat_convert"].append((now - t0) / 1e6)
        return Gst.PadProbeReturn.OK

    def on_out(_pad, info):
        now = time.monotonic_ns()
        t0 = q_in_out.popleft() if q_in_out else None
        t1 = q_mid_out.popleft() if q_mid_out else None
        if st["measuring"]:
            st["out"] += 1
            st["bytes"] += info.get_buffer().get_size()
            if t0 is not None:
                st["lat"].append((now - t0) / 1e6)
            if t1 is not None:
                st["lat_encode"].append((now - t1) / 1e6)
        return Gst.PadProbeReturn.OK

    for name, cb in (("tap_in", on_in), ("tap_mid", on_mid), ("tap_out", on_out)):
        pipeline.get_by_name(name).get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, cb)

    loop = GLib.MainLoop()
    result = {"error": None}
    scene = {"proc": None}
    shell_pid = gnome_shell_pid()
    clk = os.sysconf("SC_CLK_TCK")
    marks = {}

    def on_message(_bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            e, dbg = msg.parse_error()
            result["error"] = (f"[{msg.src.get_name()}] {e.message}\n"
                               f"  {dbg.splitlines()[-1] if dbg else ''}")
            loop.quit()
        elif msg.type == Gst.MessageType.EOS:
            loop.quit()

    buses = [capture.get_bus(), pipeline.get_bus()]
    for bus in buses:
        bus.add_signal_watch()
        bus.connect("message", on_message)

    def after_negotiation():
        caps = capture.get_by_name("src").get_static_pad("src").get_current_caps()
        print(f"Negotiated caps: {caps.to_string() if caps else 'NOT NEGOTIATED'}")
        now = list_monitors()
        new = {c: m for c, m in now.items() if c not in before}
        for c, m in new.items():
            print(f"Virtual monitor: {c} {m['mode']} at {m.get('pos')} scale {m.get('scale')}")
        if new and not args.no_scene:
            connector = next(iter(new))
            scene["proc"] = subprocess.Popen(
                [sys.executable, str(HERE / "test_scene.py"), "--connector", connector,
                 "--seconds", str(args.warmup + args.seconds + 5)])
        GLib.timeout_add(int(args.warmup * 1000), start_measuring)
        return False

    def start_measuring():
        marks["t"] = time.monotonic()
        marks["cpu"] = cpu_seconds()
        marks["shell"] = proc_cpu_ticks(shell_pid) if shell_pid else None
        st["measuring"] = True
        GLib.timeout_add(int(args.seconds * 1000), stop)
        return False

    def stop():
        st["measuring"] = False
        marks["wall"] = time.monotonic() - marks["t"]
        marks["cpu"] = cpu_seconds() - marks["cpu"]
        if marks["shell"] is not None:
            marks["shell"] = (proc_cpu_ticks(shell_pid) - marks["shell"]) / clk
        pipeline.send_event(Gst.Event.new_eos())
        GLib.timeout_add_seconds(5, lambda: (loop.quit(), False)[1])
        return False

    pipeline.set_state(Gst.State.PLAYING)
    capture.set_state(Gst.State.PLAYING)
    GLib.timeout_add(1500, after_negotiation)
    try:
        loop.run()
    finally:
        capture.set_state(Gst.State.NULL)
        pipeline.set_state(Gst.State.NULL)
        for bus in buses:
            bus.remove_signal_watch()
        if scene["proc"]:
            scene["proc"].terminate()
        session.close()

    if result["error"]:
        sys.exit(f"Pipeline error: {result['error']}")
    if "wall" not in marks:
        sys.exit("Stopped before measuring finished")

    wall = marks["wall"]

    def pct(samples):
        s = sorted(samples)
        if not s:
            return "n/a"
        return (f"p50 {statistics.median(s):5.1f} ms, p95 {s[int(len(s) * 0.95) - 1]:5.1f} ms, "
                f"max {s[-1]:5.1f} ms")

    print(f"\nResults over {wall:.1f}s ({args.encoder}, {args.memory}):")
    print(f"  frames from GNOME : {st['in'] / wall:5.1f} fps")
    print(f"  frames encoded    : {st['out'] / wall:5.1f} fps")
    print(f"  latency convert   : {pct(st['lat_convert'])}")
    print(f"  latency encode    : {pct(st['lat_encode'])}")
    print(f"  latency total     : {pct(st['lat'])}")
    print(f"  bitrate           : {st['bytes'] * 8 / wall / 1e6:5.1f} Mbps")
    print(f"  our CPU           : {100 * marks['cpu'] / wall:5.0f} % of one core")
    if marks["shell"] is not None:
        print(f"  gnome-shell CPU   : {100 * marks['shell'] / wall:5.0f} % of one core")
    print(f"  saved             : {out_file}")
    after = list_monitors()
    print(f"Monitors after: {', '.join(f'{c} {m['mode']}' for c, m in after.items())}")


if __name__ == "__main__":
    main()
