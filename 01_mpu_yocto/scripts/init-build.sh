#!/usr/bin/env bash
# ==============================================================================
# Initialize or Enter a Machine-Specific Yocto Build Environment
# Usage:
#   source ../scripts/init-build.sh [sl2619|sl2619usb|sl2619-coralboard|sl1680|...]
# ==============================================================================

if [ "$0" = "${BASH_SOURCE[0]}" ]; then
    echo "ERROR: Please source this script:"
    echo "  source ${BASH_SOURCE[0]} [MACHINE]"
    exit 1
fi

TARGET_MACHINE="${1:-${MACHINE:-sl2619}}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YOCTO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SDK_DIR="${YOCTO_ROOT}/sdk"

mkdir -p "${YOCTO_ROOT}/shared-cache/downloads" "${YOCTO_ROOT}/shared-cache/sstate-cache"

cd "${SDK_DIR}" || return 1
export MACHINE="${TARGET_MACHINE}"
export ACCEPT_SYNA_EULA=1
export OOBE="${OOBE:-enabled}"

source meta-synaptics/setup/setup-environment "build-${TARGET_MACHINE}"
