#!/bin/sh
# Install USB Display for this user: app launcher with icon, laptop app, tablet app (APK).
#   ./install.sh            build the tablet app if needed, then install
#   ./install.sh --no-build use the APK that's already built
set -e
SRC="$(dirname "$(readlink -f "$0")")"
DEST="$HOME/.local/share/usb-display"
APP_ID=dev.usbdisplay.UsbDisplay
APK="$SRC/android/app/build/outputs/apk/release/app-release.apk"

if [ ! -f "$APK" ] && [ "$1" != "--no-build" ]; then
    echo "Building the tablet app…"
    (cd "$SRC/android" && ./gradlew assembleRelease -q)
fi

echo "Installing to $DEST"
rm -rf "$DEST/host"
mkdir -p "$DEST/host"
cp "$SRC"/host/app.py "$SRC"/host/streamer.py "$SRC"/host/portal.py "$SRC"/host/displays.py \
   "$SRC"/host/pointer.py "$SRC"/host/install-extension.sh "$DEST/host/"
cp -r "$SRC/host/gnome-extension" "$DEST/host/"
[ -f "$APK" ] && cp "$APK" "$DEST/usb-display.apk"

mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/usb-display" <<LAUNCHER
#!/bin/sh
exec python3 "$DEST/host/app.py" "\$@"
LAUNCHER
chmod +x "$HOME/.local/bin/usb-display"

mkdir -p "$HOME/.local/share/icons/hicolor/scalable/apps" "$HOME/.local/share/applications"
cp "$SRC/data/$APP_ID.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/"
sed "s|@EXEC@|$HOME/.local/bin/usb-display|" "$SRC/data/$APP_ID.desktop.in" \
    > "$HOME/.local/share/applications/$APP_ID.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$HOME/.local/share/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo "Done. Open “USB Display” from your apps."
