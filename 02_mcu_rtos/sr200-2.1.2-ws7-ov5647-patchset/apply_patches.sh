#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="apply"

if [[ "${1:-}" == "--check" ]]; then
    MODE="check"
    shift
fi

WS_DIR="${1:-}"
if [[ -z "$WS_DIR" ]]; then
    echo "Usage: $0 [--check] /path/to/zephyr-sr200-2.1.2" >&2
    exit 1
fi

SYNAPTICS_DIR="$WS_DIR/synaptics"
SRSDK_DIR="$WS_DIR/astra_sr/sr22x"

if [[ ! -d "$SYNAPTICS_DIR" || ! -d "$SRSDK_DIR" ]]; then
    echo "Expected west workspace with synaptics/ and astra_sr/sr22x/: $WS_DIR" >&2
    exit 1
fi

apply_dir() {
    local target_repo="$1"
    local patch_dir="$2"
    local label="$3"

    echo "=== [$MODE] $label -> $target_repo ==="
    for p in "$patch_dir"/*.patch; do
        [[ -e "$p" ]] || continue
        echo "  -> $(basename "$p")"
        if [[ "$MODE" == "check" ]]; then
            git -C "$target_repo" apply --check "$p"
        else
            git -C "$target_repo" am --3way "$p"
        fi
    done
}

apply_dir "$SYNAPTICS_DIR" "$SCRIPT_DIR/patches/synaptics" "synaptics (syna_zephyr_sr2)"
apply_dir "$SRSDK_DIR" "$SCRIPT_DIR/patches/srsdk" "astra_sr/sr22x (srsdk_sr2)"

echo ""
if [[ "$MODE" == "check" ]]; then
    echo "Dry-run check passed for all patches."
else
    echo "All patches applied cleanly."
    echo "Next step: run 'west syna-patch apply' inside $WS_DIR so"
    echo "  synaptics/patches/input/input_ft5336_single_transfer.patch"
    echo "  is applied to zephyr/drivers/input/input_ft5336.c."
fi
