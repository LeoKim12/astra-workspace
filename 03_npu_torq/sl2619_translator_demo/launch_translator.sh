#!/bin/sh
# Desktop launcher for SL2619 4-Language Offline Speech Translator

# Prevent duplicate instances if the desktop icon is tapped twice
if ps | grep -v grep | grep -q "/home/root/sl2619_translator_demo/app.py"; then
    exit 0
fi

export LANG=en_US.utf8
export LC_ALL=en_US.utf8
export PYTHONUTF8=1
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}"
export QT_QPA_PLATFORM=wayland

exec python3 -u /home/root/sl2619_translator_demo/app.py --translator </dev/null >/tmp/sl2619_app.log 2>&1
