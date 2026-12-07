#!/usr/bin/env bash
set -euo pipefail

ROOT="/home/leo-kim/astra-workspace/02_mcu_rtos/sr200-ws7"
PY="$ROOT/github-main/.venv/bin/python3"
PORT_WS="$ROOT/video-call-demo-ov5647-ws7-main48"
BUILD_BASE="$PORT_WS/build/video_call_demo_ov5647_ws7_v9_main48_dcache_flush"

# Verified non-ROMK SR257 Rev C APBL bundle (same pattern as run-sr200-ram.py)
REF_HOSTTOOL="/home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-ws/build/cm85/out/apbl/hosttool"

MODE="${1:-gui}"
case "$MODE" in
  gui)
    BUILD_DIR="${BUILD_BASE}_media_trace_display_sink_local_au_gui"
    ;;
  video)
    BUILD_DIR="${BUILD_BASE}_media_trace_display_sink_local_au"
    ;;
  call)
    BUILD_DIR="${BUILD_BASE}"
    ;;
  live-rx-restart)
    BUILD_DIR="${BUILD_BASE}_media_trace_accept_trace_tcp_stack_wifi_pool_display_sink_live_rx_stall_vdec_restart"
    ;;
  full-isp)
    BUILD_DIR="${PORT_WS}/build/video_call_demo_ov5647_ws7_full_isp"
    ;;
  *)
    echo "Usage: $0 [gui|video|call|live-rx-restart|full-isp]" >&2
    exit 2
    ;;
esac

HOSTTOOL_DIR="${BUILD_DIR}/out/apbl/hosttool"
if [[ ! -d "$HOSTTOOL_DIR" ]]; then
  echo "Build output not found: $HOSTTOOL_DIR" >&2
  echo "Run: $ROOT/build_ws7.sh $MODE" >&2
  exit 1
fi

if [[ ! -f "$REF_HOSTTOOL/keys.bin" || ! -f "$REF_HOSTTOOL/spk.bin" || ! -f "$REF_HOSTTOOL/bootloader.bin" ]]; then
  echo "Missing non-ROMK Rev C APBL bundle in: $REF_HOSTTOOL" >&2
  exit 1
fi

echo "[1/3] Loading non-ROMK Rev C APBL over USB..."
(
  cd "$REF_HOSTTOOL"
  "$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op apbl
)

echo "Waiting for APBL USB CDC re-enumeration..."
sleep 2

cd "$HOSTTOOL_DIR"

echo "[2/3] Booting CM52 (ulpcore.subimg.bin) over USB..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op bootm52 "$HOSTTOOL_DIR/ulpcore.subimg.bin"

echo "[3/3] Booting CM85 (hpcore.subimg.bin) over USB..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op bootm85 "$HOSTTOOL_DIR/hpcore.subimg.bin"

echo "Done! RAM boot images ($MODE) loaded over USB."
