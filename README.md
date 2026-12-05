<p align="center">
  <img src="data/dev.usbdisplay.UsbDisplay.svg" width="112" alt="USB Display icon">
</p>

<h1 align="center">USB Display</h1>

<p align="center">
  Use a Samsung Galaxy Tab as a low-latency second monitor for your Linux laptop, over a USB cable.
</p>

<p align="center">
  <img src="docs/images/app-window.png" width="360" alt="The USB Display app on the laptop">
</p>

---

## Contents

- [Why](#why)
- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [Development](#development)
- [Roadmap](#roadmap)
- [Known limitations](#known-limitations)
- [License](#license)

## Why

Samsung's *Second Screen* feature only works with Windows. Wi-Fi remote desktop runs on Linux,
but it typically lags 60–120 ms and depends on the network. USB Display gives GNOME a real
extended monitor and streams it to the tablet over USB. Encoding, transfer and decoding take
about 20 ms in total.

## Features

- **A real extended desktop.** GNOME gets an extra monitor: move the mouse onto the tablet and
  drag windows across, just as with a physical screen.
- **Low latency.** Frames stay on the GPU from capture to encoder, with Intel VA-API hardware
  encoding on the laptop and hardware decoding on the tablet.
- **120 Hz,** matching the Tab S8's display.
- **A smooth cursor.** A small GNOME Shell helper reports the pointer about 190 times a
  second, and the tablet draws the cursor on top of the video.
- **A native GNOME app.** One-click Start/Stop, plus position, size, refresh-rate and quality
  settings. It also installs the tablet app for you.
- **No Wi-Fi or extra hardware.** It runs over `adb` on a plain USB cable, and USB 2.0 is enough.

Measured on a Raptor Lake laptop with a Tab S8 at 2560×1600:

| Stage | Time |
|---|---|
| Capture → encoded frame (laptop) | ~8 ms |
| USB transfer (one way) | ~1.5 ms |
| Hardware decode (tablet) | ~10 ms |
| **Total before display** | **~20 ms** |

## How it works

```
 LAPTOP (GNOME, Wayland)                                   TABLET (Android)
 ┌──────────────────────────────────────────┐             ┌────────────────────────────┐
 │ ScreenCast portal → virtual monitor      │             │                            │
 │        │ (DMA-BUF, zero copy)            │             │  MediaCodec decoder        │
 │        ▼                                 │   USB       │  (Qualcomm decode-order,   │
 │ VA-API H.264 / HEVC encoder (Intel GPU)  │ ── adb ───▶ │   low-latency mode)        │
 │        │                                 │  reverse    │        │                   │
 │        ▼                                 │             │        ▼                   │
 │ streamer.py ── frames + cursor position ─┼─────────────┼▶ SurfaceView + cursor      │
 │        ▲                                 │             │   overlay, full screen     │
 │ GNOME Shell helper (pointer position)    │             │                            │
 └──────────────────────────────────────────┘             └────────────────────────────┘
```

- **Virtual monitor:** the [ScreenCast portal](https://flatpak.github.io/xdg-desktop-portal/)
  creates the monitor at the tablet's resolution and refresh rate. GNOME's DisplayConfig API
  sets its position and scale.
- **Encoding:** a live `appsrc` sits between capture and encoder, which keeps the VA encoder
  in low-latency mode (no frames held back).
- **Transport:** `adb reverse` over a Unix socket on the tablet, which avoids TCP delayed-ACK
  stalls. The message format is in [`protocol.md`](protocol.md).
- **Cursor:** GNOME 50 doesn't draw the cursor into virtual monitors. The laptop sends the
  pointer position separately and the tablet draws it.

## Requirements

**Laptop**

- Ubuntu 26.04 (GNOME 50, Wayland). Other GNOME 50 distributions should work.
- An Intel GPU with VA-API low-power encoding (Gen 12+, e.g. Tiger Lake, Alder Lake, Raptor Lake).
- Packages:
  ```
  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gst-plugins-base-1.0 \
                   gstreamer1.0-pipewire gstreamer1.0-plugins-extra intel-media-va-driver adb
  ```
- To build the tablet app from source: the Android SDK and JDK 21.

**Tablet**

- Android 11 or newer with USB debugging enabled. It was built and tuned on a
  **Galaxy Tab S8** (2560×1600, 120 Hz).

## Installation

1. **Turn on USB debugging on the tablet.** Go to *Settings → About tablet → Software
   information* and tap *Build number* seven times. Then turn on *Developer options → USB
   debugging*. Plug the tablet in and tap **Allow**.

2. **Install the laptop app:**
   ```
   git clone https://github.com/blackbody256/usb-display.git
   cd usb-display
   ./install.sh
   ```
   This builds the tablet app if needed and adds **USB Display** to your applications.

3. **Open USB Display**, then:
   - press **Install App** to put the tablet app on the tablet;
   - press **Install** next to *Smooth cursor*, then log out and back in once (GNOME only loads
     new Shell extensions at login).

To remove it, run `./uninstall.sh`.

## Usage

Open **USB Display** and press **Start**. The tablet app opens by itself, and the tablet
becomes a screen next to your laptop's. Press **Stop**, or close the window, to remove it.

| Setting | Options | Notes |
|---|---|---|
| Tablet position | Right, left, above, below | Move the mouse off that edge of your laptop screen to reach the tablet. |
| Size | 200%, 150%, 100% | 200% makes things the same physical size as on the laptop. |
| Refresh rate | 120 Hz, 60 Hz | 60 Hz halves the encoding work. |
| Picture quality | Balanced (H.264, 20 Mbps), Sharper text (HEVC, 30 Mbps) | |

GNOME's *Settings → Displays* doesn't list this kind of virtual monitor, so set its position
and size in USB Display.

On the tablet, tap the screen to show or hide the status overlay (fps, bitrate, decode time).

### From a terminal

```
python3 host/streamer.py [--position left] [--scale 1.5] [--fps 60] [--codec hevc] [--kbps 30000]
```

Press Ctrl+C to stop. `--help` lists every option.

## Troubleshooting

| Problem | What to try |
|---|---|
| *"Connect your tablet"* although it's plugged in | Check that USB debugging is on and that you tapped **Allow** on the tablet. `adb devices` should list it as `device`. |
| *"Allow USB debugging"* | Unlock the tablet and accept the prompt. Tick *Always allow from this computer*. |
| Can't find the mouse on the tablet | Check the *Tablet position* setting: the mouse crosses at that edge of your laptop screen. |
| The cursor is jerky | Turn on *Smooth cursor* in Setup, then log out and back in. |
| Text looks soft | Choose *Sharper text*, or use the 200% size. |
| The tablet shows *"Waiting for the laptop…"* | Press **Start** in USB Display. |

## Project structure

| Path | Contents |
|---|---|
| `host/app.py` | The laptop app (GTK 4 / libadwaita). |
| `host/streamer.py` | Virtual monitor, capture, encoding and the adb connection (`--json` for the app). |
| `host/portal.py` | ScreenCast portal client that creates the virtual monitor. |
| `host/displays.py` | Places and scales the virtual monitor (Mutter DisplayConfig). |
| `host/pointer.py`, `host/gnome-extension/` | Smooth pointer position from a GNOME Shell helper. |
| `host/spikes/` | Measurement scripts used during development (encoders, virtual monitor, USB link). |
| `android/` | Tablet app (Kotlin, no third-party dependencies). |
| `data/` | App icon (generated by `make_icons.py`) and desktop entry. |
| `protocol.md` | The messages exchanged between laptop and tablet. |

## Development

```
# Run the laptop app or the streamer straight from the source tree
python3 host/app.py
python3 host/streamer.py --help

# Build the tablet app (JDK 21 is set in android/gradle.properties)
cd android && ./gradlew assembleRelease     # or: ./gradlew installDebug

# Regenerate the icons (laptop SVG and Android adaptive icon) after changing the design
python3 data/make_icons.py
```

Some details that shaped the design, and that you'll run into if you change it:

- `pipewiresrc` reports itself as not live, so a VA encoder fed directly from it holds two
  frames (+33 ms). The live `appsrc` bridge avoids that.
- The Tab S8's Qualcomm decoder only outputs frames immediately with
  `vendor.qti-ext-dec-picture-order.enable`. Without it, decoding takes about 29 ms instead of 10.
- `pipewiresrc` drops cursor-only buffers, so screen-cast cursor metadata arrives at only
  about 20 updates a second. That's why the GNOME Shell helper exists.

## Roadmap

- [ ] Touch and S Pen input (pressure, tilt, hover). In progress on the
      [`pen-touch-input`](../../tree/pen-touch-input) branch.
- [ ] Start automatically when the tablet is plugged in.
- [ ] Show cursor shapes (text, resize) on the tablet.

## Known limitations

- The cursor on the tablet is always an arrow, because GNOME 50 only reports the cursor's
  position for virtual monitors.
- Encoding uses Intel VA-API. NVIDIA (NVENC) and AMD aren't wired up yet.
- The tablet app is signed with a local debug key: fine for sideloading, not for app stores.

## License

[MIT](LICENSE) © 2026 Andrew
