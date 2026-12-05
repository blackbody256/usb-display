# USB Display wire protocol

The laptop (`host/streamer.py`) and the tablet app (`android/…/Protocol.kt`) exchange
messages over one stream. On the tablet it's adbd's abstract Unix socket `usbdisplay`, with
TCP port 27183 as a fallback. adb carries it to `127.0.0.1:27183` on the laptop:

```
adb reverse localabstract:usbdisplay tcp:27183
adb reverse tcp:27183 tcp:27183
```

Every message is a 16-byte big-endian header followed by `length` bytes of payload:

| Offset | Size | Field    |
|-------:|-----:|----------|
| 0      | 1    | type     |
| 1      | 1    | flags    |
| 2      | 2    | reserved (0) |
| 4      | 4    | length (payload bytes) |
| 8      | 8    | pts_us   |

## Laptop → tablet

| Type | Name   | Payload | Notes |
|-----:|--------|---------|-------|
| 1 | CONFIG | width u32, height u32, codec u8 (0 = H.264, 1 = HEVC) | Sent first on every connection. The tablet (re)creates its decoder. |
| 2 | FRAME  | one encoded access unit, Annex-B | `flags & 1` = keyframe. Every keyframe carries its SPS/PPS (and VPS for HEVC). `pts_us` is unique and increasing. |
| 3 | PING   | 8 bytes (laptop monotonic ns) | Echoed back as PONG, for round-trip time. |
| 7 | CURSOR | x i32, y i32 (stream pixels), size u16 (px), visible u8 | The pointer position on the tablet's monitor. The tablet draws the cursor itself, because GNOME 50 doesn't draw it into virtual monitors. Sent on every change and on connect. |

## Tablet → laptop

| Type | Name | Payload | Notes |
|-----:|------|---------|-------|
| 4 | PONG | the PING payload, unchanged | |
| 5 | STATS | UTF-8 JSON | Once a second: `recv_fps`, `decoded_fps`, `mbps`, `dropped`, `decode_ms`, `decode_p95_ms`, `transport`, `decoder`, optional `unix_error`. |
| 6 | KEYFRAME_REQUEST | empty | The decoder lost sync or restarted. The laptop forces a keyframe. |

## Rules

- After CONFIG the laptop sends no delta frames until it has sent a keyframe.
- No B-frames, so frames arrive in display order and are shown as soon as they're decoded.
- Close the stream cleanly: adb drops data still in transit if a socket is cut abruptly.
