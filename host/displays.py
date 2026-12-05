"""Place and scale the tablet's virtual monitor via Mutter's DisplayConfig D-Bus API.

GNOME Settings doesn't list the "virtual remote" monitors that screen casting
creates, so the streamer arranges it itself. Changes are applied as temporary
(no "Keep changes?" dialog, nothing saved) and disappear with the monitor.
"""
import time

from gi.repository import Gio, GLib

DEST = "org.gnome.Mutter.DisplayConfig"
PATH = "/org/gnome/Mutter/DisplayConfig"
METHOD_TEMPORARY = 1
LAYOUT_LOGICAL = 1
POSITIONS = ("right", "left", "above", "below")


def _call(method, args=None):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync(DEST, PATH, DEST, method, args, None, Gio.DBusCallFlags.NONE, -1, None)


def get_state():
    """(serial, monitors, logical_monitors, properties) from GetCurrentState."""
    return _call("GetCurrentState").unpack()


def connectors():
    return [spec[0] for spec, _modes, _props in get_state()[1]]


def wait_for_new_monitor(before, timeout_s=5.0):
    """Connector of a monitor that wasn't in `before`, or None after the timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        new = [c for c in connectors() if c not in before]
        if new:
            return new[0]
        time.sleep(0.1)
    return None


def arrange(connector, position="right", scale=2.0):
    """Put `connector` beside the existing monitors, centred on that edge, at `scale`.

    Returns (scale_used, (x, y), (width, height)) in layout coordinates.
    """
    if position not in POSITIONS:
        raise ValueError(f"position must be one of {POSITIONS}")
    serial, monitors, logical, props = get_state()
    layout_logical = props.get("layout-mode", LAYOUT_LOGICAL) == LAYOUT_LOGICAL

    # connector -> current mode tuple (id, width, height, refresh, preferred, supported, props)
    modes = {}
    for spec, mode_list, _mprops in monitors:
        current = next((m for m in mode_list if m[6].get("is-current")), None)
        if current:
            modes[spec[0]] = current
    if connector not in modes:
        raise RuntimeError(f"monitor {connector} not found")

    def size(conn, s):
        _id, w, h = modes[conn][:3]
        return (round(w / s), round(h / s)) if layout_logical else (w, h)

    vmode = modes[connector]
    vscale = min(list(vmode[5]) or [1.0], key=lambda s: abs(s - scale))
    vw, vh = size(connector, vscale)

    # Everything except our monitor keeps its place.
    others = []
    for x, y, s, transform, primary, mons, _lprops in logical:
        conns = [spec[0] for spec in mons]
        if connector in conns:
            continue
        w, h = size(conns[0], s)
        others.append({"x": x, "y": y, "w": w, "h": h, "scale": s,
                       "transform": transform, "primary": primary, "conns": conns})

    if not others:
        vx, vy = 0, 0
    elif position == "right":
        m = max(others, key=lambda o: o["x"] + o["w"])
        vx, vy = m["x"] + m["w"], m["y"] + (m["h"] - vh) // 2
    elif position == "left":
        m = min(others, key=lambda o: o["x"])
        vx, vy = m["x"] - vw, m["y"] + (m["h"] - vh) // 2
    elif position == "above":
        m = min(others, key=lambda o: o["y"])
        vx, vy = m["x"] + (m["w"] - vw) // 2, m["y"] - vh
    else:  # below
        m = max(others, key=lambda o: o["y"] + o["h"])
        vx, vy = m["x"] + (m["w"] - vw) // 2, m["y"] + m["h"]

    # Mutter wants the layout's top-left corner at (0, 0).
    dx = min([vx] + [o["x"] for o in others])
    dy = min([vy] + [o["y"] for o in others])
    config = [
        (o["x"] - dx, o["y"] - dy, o["scale"], o["transform"], o["primary"],
         [(c, modes[c][0], {}) for c in o["conns"]])
        for o in others
    ]
    config.append((vx - dx, vy - dy, vscale, 0, False, [(connector, vmode[0], {})]))
    _call("ApplyMonitorsConfig",
          GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, METHOD_TEMPORARY, config, {})))
    return vscale, (vx - dx, vy - dy), (vw, vh)


def logical_rect(connector):
    """(x, y, width, height, scale) of `connector` in desktop layout coordinates, or None."""
    _serial, monitors, logical, props = get_state()
    layout_logical = props.get("layout-mode", LAYOUT_LOGICAL) == LAYOUT_LOGICAL
    mode = None
    for spec, mode_list, _mprops in monitors:
        if spec[0] == connector:
            mode = next((m for m in mode_list if m[6].get("is-current")), None)
    if mode is None:
        return None
    for x, y, s, _transform, _primary, mons, _lprops in logical:
        if any(spec[0] == connector for spec in mons):
            w, h = (round(mode[1] / s), round(mode[2] / s)) if layout_logical else (mode[1], mode[2])
            return x, y, w, h, s
    return None


def on_monitors_changed(callback):
    """Call `callback()` whenever the display configuration changes. Returns the subscription id."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.signal_subscribe(DEST, DEST, "MonitorsChanged", PATH, None,
                                Gio.DBusSignalFlags.NONE, lambda *_: callback())
