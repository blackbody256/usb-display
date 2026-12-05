#!/bin/sh
# Install and enable the USB Display pointer helper (GNOME Shell extension).
# GNOME on Wayland loads new extensions at login, so log out and back in once afterwards.
set -e
UUID=usb-display@usbdisplay.dev
SRC="$(dirname "$(readlink -f "$0")")/gnome-extension/$UUID"
DEST="$HOME/.local/share/gnome-shell/extensions/$UUID"
mkdir -p "$DEST"
cp "$SRC/metadata.json" "$SRC/extension.js" "$DEST/"
# Enable it now if GNOME already knows it, otherwise mark it enabled for the next login.
if ! gnome-extensions enable "$UUID" 2>/dev/null; then
    python3 - "$UUID" <<'PY'
import sys
from gi.repository import Gio
s = Gio.Settings.new("org.gnome.shell")
uuid = sys.argv[1]
enabled = s.get_strv("enabled-extensions")
if uuid not in enabled:
    s.set_strv("enabled-extensions", enabled + [uuid])
PY
    echo "Installed. Log out and back in once to activate it."
else
    echo "Installed and enabled."
fi
