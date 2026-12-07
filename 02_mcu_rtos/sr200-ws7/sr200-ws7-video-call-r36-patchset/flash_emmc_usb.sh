#!/usr/bin/env bash
set -euo pipefail

ROOT="/home/leo-kim/astra-workspace/02_mcu_rtos/sr200-ws7"
PY="$ROOT/github-main/.venv/bin/python3"
PORT_WS="$ROOT/video-call-demo-ov5647-ws7-main48"
BUILD_BASE="$PORT_WS/build/video_call_demo_ov5647_ws7_v9_main48_dcache_flush"

# Verified non-ROMK SR257 Rev C APBL & preboot bundle (matches this board's keys)
REF_OUT="/home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-ws/build/cm85/out"
REF_HOSTTOOL="$REF_OUT/apbl/hosttool"
REF_PREBOOT="$REF_OUT/mcuboot/eMMC/preboot.subimg.bin"

MODE="${1:-live-rx-restart}"
case "$MODE" in
  live-rx-restart)
    BUILD_DIR="${BUILD_BASE}_media_trace_accept_trace_tcp_stack_wifi_pool_display_sink_live_rx_stall_vdec_restart"
    ;;
  gui)
    BUILD_DIR="${BUILD_BASE}_media_trace_display_sink_local_au_gui"
    ;;
  video)
    BUILD_DIR="${BUILD_BASE}_media_trace_display_sink_local_au"
    ;;
  call)
    BUILD_DIR="${BUILD_BASE}"
    ;;
  full-isp)
    BUILD_DIR="${PORT_WS}/build/video_call_demo_ov5647_ws7_full_isp"
    ;;
  *)
    echo "Usage: $0 [live-rx-restart|full-isp|gui|video|call]" >&2
    exit 2
    ;;
esac

EMMC_DIR="${BUILD_DIR}/out/mcuboot/eMMC"
HPCORE="$EMMC_DIR/hpcore.subimg.bin"
ULPCORE="$EMMC_DIR/ulpcore.subimg.bin"

for f in "$REF_HOSTTOOL/keys.bin" "$REF_HOSTTOOL/spk.bin" "$REF_HOSTTOOL/bootloader.bin" "$REF_PREBOOT" "$HPCORE" "$ULPCORE"; do
  if [[ ! -f "$f" ]]; then
    echo "Missing required file: $f" >&2
    exit 1
  fi
done

echo "[1/5] Loading non-ROMK Rev C APBL over USB..."
(
  cd "$REF_HOSTTOOL"
  "$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op apbl
)

echo "Waiting for APBL USB CDC re-enumeration..."
sleep 2

echo "[2/5] Configuring eMMC boot partition (Boot Partition 1)..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_part_cfg \
  --partition 1 --boot-ack 1 --boot-mode 1 --boot-bus-width 2

echo "[3/5] Flashing non-ROMK preboot.subimg.bin -> eMMC partition 1 @ 0x0..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 1 --offset 0x0 --img "$REF_PREBOOT"

echo "[4/5] Flashing hpcore.subimg.bin -> eMMC partition 0 @ byte 0x85000 (sector 0x428)..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 0 --offset 0x428 --img "$HPCORE"

echo "[5/5] Flashing ulpcore.subimg.bin -> eMMC partition 0 @ byte 0x885000 (sector 0x4428)..."
"$PY" "$REF_HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 0 --offset 0x4428 --img "$ULPCORE"

echo "Done! eMMC flashing ($MODE) completed."
echo "Next: set SR257 Rev C bootstrap to eMMC boot (100: SW3 2-3 ON, SW3 1-4 OFF, JP1 open at reset) and reset/power-cycle."
