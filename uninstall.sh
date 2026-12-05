#!/bin/sh
# Remove USB Display from this user's account (the tablet app stays on the tablet).
APP_ID=dev.usbdisplay.UsbDisplay
rm -rf "$HOME/.local/share/usb-display"
rm -f "$HOME/.local/bin/usb-display" \
      "$HOME/.local/share/applications/$APP_ID.desktop" \
      "$HOME/.local/share/icons/hicolor/scalable/apps/$APP_ID.svg"
rm -f "$HOME/.config/usb-display/settings.json"
echo "Removed. The cursor helper extension, if installed, is in"
echo "  ~/.local/share/gnome-shell/extensions/usb-display@usbdisplay.dev"
