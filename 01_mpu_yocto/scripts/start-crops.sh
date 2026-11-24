#!/usr/bin/env bash
# ==============================================================================
# Synaptics Astra Yocto CROPS Build Container Launcher
# Mounts the entire 01_mpu_yocto directory so that sdk/ and shared-cache/
# (downloads & sstate-cache) are both accessible inside the container.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YOCTO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SDK_DIR="${YOCTO_ROOT}/sdk"
CROPS_IMAGE="${CROPS_IMAGE:-ghcr.io/synaptics-astra/crops:1.1.0}"

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: 'docker' is not installed on the host."
    echo "Install Docker first:"
    echo "  sudo apt update && sudo apt install -y docker.io"
    echo "  sudo usermod -aG docker \$USER && newgrp docker"
    exit 1
fi

mkdir -p "${YOCTO_ROOT}/shared-cache/downloads" "${YOCTO_ROOT}/shared-cache/sstate-cache"

echo "=================================================================="
echo " Starting Synaptics Astra Yocto Build Container (CROPS)"
echo "  - Image      : ${CROPS_IMAGE}"
echo "  - Mount Root : ${YOCTO_ROOT}"
echo "  - Workdir    : ${SDK_DIR}"
echo "=================================================================="
echo "Inside the container, run:"
echo "  MACHINE=sl2619 ACCEPT_SYNA_EULA=1 source meta-synaptics/setup/setup-environment build-sl2619"
echo "  bitbake astra-media"
echo "=================================================================="

if [ ! -w /var/run/docker.sock ]; then
    echo "Notice: Current login session does not have active 'docker' group permissions yet."
    echo "Granting current user (${USER}) access to /var/run/docker.sock..."
    sudo setfacl -m "u:${USER}:rw" /var/run/docker.sock 2>/dev/null || sudo chmod 666 /var/run/docker.sock
fi

exec docker run --rm -it \
    --security-opt "seccomp=unconfined" \
    -v "${YOCTO_ROOT}:${YOCTO_ROOT}" \
    "${CROPS_IMAGE}" \
    --workdir="${SDK_DIR}"
