#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Use bundled emmc_image/ by default, or pass a build/out directory as $1
if [[ -n "${1:-}" && -d "${1}/mcuboot/eMMC" ]]; then
  HOSTTOOL="${1}/apbl/hosttool"
  EMMC_DIR="${1}/mcuboot/eMMC"
else
  HOSTTOOL="$SCRIPT_DIR/emmc_image/hosttool"
  EMMC_DIR="$SCRIPT_DIR/emmc_image/eMMC"
fi

# Prefer Zephyr venv python if available, otherwise system python3 (requires pyserial)
if [[ -x "/home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-2.1.2/.venv/bin/python3" ]]; then
  PY="/home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-2.1.2/.venv/bin/python3"
else
  PY="$(command -v python3)"
fi

PREBOOT="$EMMC_DIR/preboot.subimg.bin"
HPCORE="$EMMC_DIR/hpcore.subimg.bin"
ULPCORE="$EMMC_DIR/ulpcore.subimg.bin"

for f in "$HOSTTOOL/keys.bin" "$HOSTTOOL/spk.bin" "$HOSTTOOL/bootloader.bin" "$HOSTTOOL/syna_mcu_host_tool.py" "$PREBOOT" "$HPCORE" "$ULPCORE"; do
  if [[ ! -f "$f" ]]; then
    echo "Missing required file: $f" >&2
    exit 1
  fi
done

echo "[1/5] Loading 2.1.2 non-ROMK Rev C APBL over USB (strap 000)..."
(
  cd "$HOSTTOOL"
  "$PY" "$HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op apbl
)

echo "Waiting for APBL USB CDC re-enumeration..."
sleep 2

echo "[2/5] Configuring eMMC boot partition (Boot Partition 1)..."
"$PY" "$HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_part_cfg \
  --partition 1 --boot-ack 1 --boot-mode 1 --boot-bus-width 2

echo "[3/5] Flashing preboot.subimg.bin -> eMMC partition 1 @ 0x0..."
"$PY" "$HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 1 --offset 0x0 --img "$PREBOOT"

echo "[4/5] Flashing hpcore.subimg.bin -> eMMC partition 0 @ byte 0x85000 (sector 0x428)..."
"$PY" "$HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 0 --offset 0x428 --img "$HPCORE"

echo "[5/5] Flashing ulpcore.subimg.bin -> eMMC partition 0 @ byte 0x885000 (sector 0x4428)..."
"$PY" "$HOSTTOOL/syna_mcu_host_tool.py" --transport usb --op emmc_update \
  --partition 0 --offset 0x4428 --img "$ULPCORE"

echo "Done! 2.1.2 eMMC flashing completed."
echo "Next: set SR257 Rev C bootstrap to eMMC boot (100: SW3 2-3 ON, SW3 1-4 OFF, JP1 open at reset) and reset/power-cycle."
