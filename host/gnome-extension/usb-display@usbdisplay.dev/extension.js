// USB Display pointer helper.
//
// GNOME 50 doesn't draw the cursor into virtual monitors, and its screen-cast
// cursor metadata reaches GStreamer at only ~20 updates/s (pipewiresrc drops the
// cursor-only buffers). This reports the pointer position over D-Bus instead, at
// full rate, and only while a USB Display streamer has asked for it.
//
// D-Bus (on org.gnome.Shell): /dev/usbdisplay/Pointer, interface dev.usbdisplay.Pointer
//   Start(u interval_ms)  begin reporting; stops automatically if the caller exits
//   Stop()
//   signal Moved(i x, i y)  pointer position in global (logical) desktop coordinates

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as PointerWatcher from 'resource:///org/gnome/shell/ui/pointerWatcher.js';

const IFACE = `
<node>
  <interface name="dev.usbdisplay.Pointer">
    <method name="Start"><arg type="u" direction="in" name="interval_ms"/></method>
    <method name="Stop"/>
    <signal name="Moved"><arg type="i" name="x"/><arg type="i" name="y"/></signal>
  </interface>
</node>`;

export default class UsbDisplayPointerExtension extends Extension {
    enable() {
        this._watch = null;
        this._nameWatchId = 0;
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/dev/usbdisplay/Pointer');
    }

    disable() {
        this._stopWatching();
        this._dbus?.unexport();
        this._dbus = null;
    }

    // D-Bus: Start(u). Async form so we can see (and watch) the caller.
    StartAsync([intervalMs], invocation) {
        this._stopWatching();
        this._nameWatchId = Gio.bus_watch_name_on_connection(
            invocation.get_connection(), invocation.get_sender(),
            Gio.BusNameWatcherFlags.NONE, null, () => this._stopWatching());
        this._watch = PointerWatcher.getPointerWatcher().addWatch(
            Math.max(2, intervalMs),
            (x, y) => this._dbus?.emit_signal('Moved', new GLib.Variant('(ii)', [x, y])));
        invocation.return_value(null);
    }

    // D-Bus: Stop()
    Stop() {
        this._stopWatching();
    }

    _stopWatching() {
        this._watch?.remove();
        this._watch = null;
        if (this._nameWatchId) {
            Gio.bus_unwatch_name(this._nameWatchId);
            this._nameWatchId = 0;
        }
    }
}
