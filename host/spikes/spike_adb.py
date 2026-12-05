#!/usr/bin/env python3
"""Spike 0c: measure the USB link to the tablet through adb.

1. Throughput laptop → tablet over `adb reverse` (the transport the app will
   use): the tablet connects back to us with toybox `nc` and discards data.
2. Round-trip time over `adb forward` to a `cat` echo server on the tablet,
   for a tiny message and for a frame-sized one. One-way ≈ RTT / 2.

    python3 spike_adb.py
"""
import argparse
import os
import socket
import statistics
import subprocess
import time
from pathlib import Path

ADB = os.environ.get("ADB", str(Path.home() / "Android/Sdk/platform-tools/adb"))
PORT_REVERSE = 27183
PORT_ECHO = 27184


def adb(*args, check=True):
    return subprocess.run([ADB, *args], capture_output=True, text=True, check=check)


def throughput(megabytes):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT_REVERSE))
    srv.listen(1)
    srv.settimeout(10)
    adb("reverse", f"tcp:{PORT_REVERSE}", f"tcp:{PORT_REVERSE}")
    # The tablet counts what it really received and finishes once it has all
    # of it. We keep our socket open until then: closing early makes adb drop
    # data still in flight. stdin stays open (PIPE) so nc doesn't quit on EOF.
    total = megabytes << 20
    sink = subprocess.Popen(
        [ADB, "shell", f"nc 127.0.0.1 {PORT_REVERSE} | head -c {total} | wc -c"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        conn, _ = srv.accept()
        chunk = os.urandom(1 << 20)  # incompressible, like video
        t0 = time.monotonic()
        for _ in range(megabytes):
            conn.sendall(chunk)
        # Don't use communicate(): it closes stdin, and nc quits on stdin EOF
        # before draining what's still in flight. wc prints once head has it all.
        out = sink.stdout.readline()
        dt = time.monotonic() - t0
        conn.close()
        received = int(out.strip() or 0)
        if received != megabytes << 20:
            raise RuntimeError(f"tablet received {received} of {megabytes << 20} bytes")
        return megabytes / dt
    finally:
        sink.kill()
        srv.close()
        adb("reverse", "--remove", f"tcp:{PORT_REVERSE}", check=False)


def rtt(sizes, rounds):
    adb("forward", f"tcp:{PORT_ECHO}", f"tcp:{PORT_ECHO}")
    echo = subprocess.Popen([ADB, "shell", f"nc -L -p {PORT_ECHO} cat"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    results = {}
    try:
        time.sleep(1.0)  # let the echo server start listening
        for size in sizes:
            s = socket.create_connection(("127.0.0.1", PORT_ECHO), timeout=5)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            payload = os.urandom(size)
            samples = []
            for i in range(rounds + 5):
                t0 = time.monotonic_ns()
                s.sendall(payload)
                got = 0
                while got < size:
                    data = s.recv(size - got)
                    if not data:
                        raise RuntimeError("echo server closed the connection")
                    got += len(data)
                if i >= 5:  # skip warm-up rounds
                    samples.append((time.monotonic_ns() - t0) / 1e6)
                time.sleep(0.005)
            s.close()
            samples.sort()
            results[size] = (statistics.median(samples),
                             samples[int(len(samples) * 0.95) - 1], samples[-1])
    finally:
        echo.kill()
        adb("shell", f"pkill -f 'nc -L -p {PORT_ECHO}'", check=False)
        adb("forward", "--remove", f"tcp:{PORT_ECHO}", check=False)
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--megabytes", type=int, default=100)
    ap.add_argument("--rounds", type=int, default=200)
    args = ap.parse_args()

    state = adb("get-state", check=False).stdout.strip()
    if state != "device":
        raise SystemExit(f"Tablet not ready (adb state: {state or 'none'})")

    mbs = throughput(args.megabytes)
    print(f"Throughput laptop → tablet (adb reverse): {mbs:.1f} MB/s = {mbs * 8:.0f} Mbps "
          f"(video needs ~2.5 MB/s at 20 Mbps)")

    print(f"Round trip over adb ({args.rounds} rounds each):")
    sizes = [64, 1024, 4096, 16384, 65536, 262144]
    for size, (p50, p95, mx) in rtt(sizes, args.rounds).items():
        label = f"{size} B" if size < 1024 else f"{size // 1024} KB"
        print(f"  {label:<26} p50 {p50:5.2f} ms  p95 {p95:5.2f} ms  max {mx:5.2f} ms  "
              f"→ one-way ≈ {p50 / 2:.2f} ms")


if __name__ == "__main__":
    main()
