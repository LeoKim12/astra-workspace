#!/usr/bin/env bash
# ==============================================================================
# Install Docker on Ubuntu Host & Pull Synaptics Astra CROPS Yocto Build Image
# ==============================================================================
set -euo pipefail

CROPS_IMAGE="${CROPS_IMAGE:-ghcr.io/synaptics-astra/crops:1.1.0}"

echo "=================================================================="
echo " [1/3] Installing Docker (docker.io)..."
echo "=================================================================="
if ! command -v docker >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y docker.io
    sudo systemctl enable --now docker
else
    echo "  ✔ Docker is already installed: $(docker --version)"
fi

echo "=================================================================="
echo " [2/3] Adding user '${USER}' to 'docker' group..."
echo "=================================================================="
if ! id -nG "${USER}" | grep -qw docker; then
    sudo usermod -aG docker "${USER}"
    echo "  ✔ Added '${USER}' to group 'docker'."
else
    echo "  ✔ User '${USER}' is already in group 'docker'."
fi
sudo setfacl -m "u:${USER}:rw" /var/run/docker.sock 2>/dev/null || true

echo "=================================================================="
echo " [3/3] Pulling Synaptics CROPS Yocto Image (${CROPS_IMAGE})..."
echo "=================================================================="
sudo docker pull "${CROPS_IMAGE}"

echo "=================================================================="
echo " ✔ Docker & CROPS Image Setup Complete!"
echo " Note: If your current terminal has not refreshed group membership yet,"
echo " run: newgrp docker"
echo "=================================================================="
