#!/usr/bin/env python3
"""Spike 0b: benchmark H.264 encoders at tablet resolution.

Feeds a moving test pattern (BGRx, the format GNOME screen capture produces)
through each encoder and reports achieved fps, per-frame encode latency,
process CPU usage and output bitrate.

    python3 spike_encode.py --encoders none,intel,nvidia,x264
"""
import argparse
import collections
import resource
import statistics
import sys
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

# Each entry turns raw BGRx frames into an H.264 byte-stream. {kbps} and {gop}
# are filled in at runtime. All are tuned for latency: no B-frames, CBR.
ENCODERS = {
    # Baseline: no encoder, measures what the test source itself costs.
    "none": "identity",
    "intel": (
        "vapostproc ! video/x-raw(memory:VAMemory),format=NV12 ! "
        "vah264lpenc bitrate={kbps} rate-control=cbr b-frames=0 "
        "key-int-max={gop} ref-frames=1 target-usage=7"
    ),
    "intel-hevc": (
        "vapostproc ! video/x-raw(memory:VAMemory),format=NV12 ! "
        "vah265lpenc bitrate={kbps} rate-control=cbr b-frames=0 "
        "key-int-max={gop} ref-frames=1 target-usage=7"
    ),
    "nvidia": (
        "cudaupload ! "
        "nvh264enc bitrate={kbps} rc-mode=cbr bframes=0 gop-size={gop} "
        "zerolatency=true preset=p1 tune=ultra-low-latency"
    ),
    "x264": (
        "videoconvert ! video/x-raw,format=I420 ! "
        "x264enc bitrate={kbps} tune=zerolatency speed-preset=ultrafast "
        "key-int-max={gop} bframes=0"
    ),
}


def cpu_seconds():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def bench(name, width, height, fps, kbps, seconds, warmup=1.0):
    mid = ENCODERS[name].format(kbps=kbps, gop=fps * 2)
    desc = (
        "videotestsrc is-live=true pattern=ball ! "
        f"video/x-raw,format=BGRx,width={width},height={height},framerate={fps}/1 ! "
        f"queue max-size-buffers=3 ! identity name=tap_in ! {mid} ! identity name=tap_out ! fakesink sync=false"
    )
    try:
        pipeline = Gst.parse_launch(desc)
    except GLib.Error as e:
        return {"name": name, "error": str(e)}

    # Encoders rewrite timestamps, but with no B-frames output order equals
    # input order, so match frames first-in-first-out.
    t_in = collections.deque()
    state = {"lat": [], "bytes": 0, "frames": 0, "in_frames": 0,
             "t_start": None, "cpu_start": None}

    def on_in(_pad, info):
        t_in.append(time.monotonic_ns())
        if state["t_start"] is not None:
            state["in_frames"] += 1
        return Gst.PadProbeReturn.OK

    def on_out(_pad, info):
        buf = info.get_buffer()
        now = time.monotonic_ns()
        t0 = t_in.popleft() if t_in else None
        if state["t_start"] is None:
            return Gst.PadProbeReturn.OK  # still warming up
        if t0 is not None:
            state["lat"].append((now - t0) / 1e6)
        state["bytes"] += buf.get_size()
        state["frames"] += 1
        return Gst.PadProbeReturn.OK

    pipeline.get_by_name("tap_in").get_static_pad("src").add_probe(
        Gst.PadProbeType.BUFFER, on_in)
    pipeline.get_by_name("tap_out").get_static_pad("src").add_probe(
        Gst.PadProbeType.BUFFER, on_out)

    loop = GLib.MainLoop()
    err = {}

    def on_message(_bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            e, dbg = msg.parse_error()
            err["msg"] = f"{e.message} ({dbg.splitlines()[0] if dbg else ''})"
            loop.quit()

    bus = pipeline.get_bus()
    bus.add_signal_watch()
    bus.connect("message", on_message)

    def start_measuring():
        state["t_start"] = time.monotonic()
        state["cpu_start"] = cpu_seconds()
        return False

    def stop():
        loop.quit()
        return False

    pipeline.set_state(Gst.State.PLAYING)
    GLib.timeout_add(int(warmup * 1000), start_measuring)
    GLib.timeout_add(int((warmup + seconds) * 1000), stop)
    loop.run()

    wall = time.monotonic() - state["t_start"] if state["t_start"] else 0
    cpu = cpu_seconds() - state["cpu_start"] if state["cpu_start"] else 0
    pipeline.set_state(Gst.State.NULL)
    bus.remove_signal_watch()

    if err:
        return {"name": name, "error": err["msg"]}
    lat = sorted(state["lat"])
    return {
        "name": name,
        "fps": state["frames"] / wall if wall else 0,
        "in_fps": state["in_frames"] / wall if wall else 0,
        "p50": statistics.median(lat) if lat else float("nan"),
        "p95": lat[int(len(lat) * 0.95) - 1] if lat else float("nan"),
        "max": lat[-1] if lat else float("nan"),
        "cpu": 100 * cpu / wall if wall else 0,
        "mbps": state["bytes"] * 8 / wall / 1e6 if wall else 0,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--width", type=int, default=2560)
    ap.add_argument("--height", type=int, default=1600)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--kbps", type=int, default=20000)
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--encoders", default="none,intel,intel-hevc,nvidia,x264")
    args = ap.parse_args()

    Gst.init(None)
    print(f"{args.width}x{args.height} @ {args.fps} fps, target {args.kbps} kbps, "
          f"{args.seconds:.0f}s each (CPU: 100% = one core, includes the test source)\n")
    print(f"{'encoder':<11} {'out fps':>7} {'lat p50':>8} {'p95':>7} {'max':>7} "
          f"{'CPU %':>6} {'Mbps':>6}")
    for name in args.encoders.split(","):
        r = bench(name, args.width, args.height, args.fps, args.kbps, args.seconds)
        if "error" in r:
            print(f"{name:<11} ERROR: {r['error']}")
            continue
        print(f"{r['name']:<11} {r['fps']:7.1f} {r['p50']:6.1f}ms {r['p95']:5.1f}ms "
              f"{r['max']:5.1f}ms {r['cpu']:6.0f} {r['mbps']:6.1f}")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
