#!/usr/bin/env bash
set -euo pipefail

WS="/home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-2.1.2"
PY="$WS/.venv/bin/python3"
TARGET="${1:-rtp_video_call_lvgl_ws7}"
HOSTTOOL_DIR="$WS/build/$TARGET/out/apbl/hosttool"

if [[ ! -d "$HOSTTOOL_DIR" ]]; then
  echo "Hosttool directory not found: $HOSTTOOL_DIR" >&2
  echo "Available builds:" >&2
  ls -1 "$WS/build" 2>/dev/null >&2 || true
  exit 1
fi

cd "$HOSTTOOL_DIR"

echo "[1/4] Loading 2.1.2 non-ROMK APBL over USB (SR257 Rev C strap 000)..."
"$PY" "$HOSTTOOL_DIR/syna_mcu_host_tool.py" --transport usb --op apbl

echo "Waiting for APBL USB CDC re-enumeration..."
sleep 2

echo "[2/4] Booting CM52 (ulpcore.subimg.bin) over USB..."
"$PY" "$HOSTTOOL_DIR/syna_mcu_host_tool.py" --transport usb --op bootm52 "$HOSTTOOL_DIR/ulpcore.subimg.bin"

if [[ -f "$HOSTTOOL_DIR/hifi5.subimg.bin" ]]; then
  echo "[3/4] Loading HiFi5 DSP image (hifi5.subimg.bin) into RAM (CM85 will release reset)..."
  "$PY" "$HOSTTOOL_DIR/syna_mcu_host_tool.py" --transport usb --op loadimg "$HOSTTOOL_DIR/hifi5.subimg.bin"
fi

echo "[4/4] Booting CM85 (hpcore.subimg.bin) over USB..."
"$PY" "$HOSTTOOL_DIR/syna_mcu_host_tool.py" --transport usb --op bootm85 "$HOSTTOOL_DIR/hpcore.subimg.bin"

echo "Done! RAM boot ($TARGET) loaded over USB."
