#!/usr/bin/env bash
set -euo pipefail

# SRW1500 MCU SDK (v2.1.0-beta) Linux Build Environment Setup Script
# Based on NR-163176-AN-1 (SRW1500 MCU SDK Getting Started Guide - Linux)
# and verified against mcu_sdk-2.1.0-beta/CMakeLists.txt (GCC_TOOLCHAIN_14_2_1).

SDK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/mcu_sdk-2.1.0-beta" && pwd)"

echo "=== [1/5] Installing base apt packages ==="
sudo apt-get update
sudo apt-get install -y \
    git wget make python3 zip unzip python-is-python3 xz-utils tar \
    python3-pip python3-venv

echo "=== [2/5] Installing CMake 3.29.6 ==="
if ! command -v cmake >/dev/null 2>&1 || ! cmake --version | grep -q "3.29.6"; then
    TMP_CMAKE="/tmp/cmake-3.29.6-linux-x86_64.sh"
    wget -q --show-progress -O "${TMP_CMAKE}" \
        "https://github.com/Kitware/CMake/releases/download/v3.29.6/cmake-3.29.6-linux-x86_64.sh"
    sudo bash "${TMP_CMAKE}" --skip-license --exclude-subdir --prefix=/usr/local
    rm -f "${TMP_CMAKE}"
else
    echo "CMake 3.29.6 already installed."
fi

echo "=== [3/5] Installing Ninja 1.11.1 ==="
if [ ! -x /opt/cmsis-toolbox-linux-amd64/bin/ninja ]; then
    TMP_NINJA="/tmp/ninja-linux.zip"
    wget -q --show-progress -O "${TMP_NINJA}" \
        "https://github.com/ninja-build/ninja/releases/download/v1.11.1/ninja-linux.zip"
    unzip -o "${TMP_NINJA}" ninja -d /tmp/
    sudo mkdir -p /opt/cmsis-toolbox-linux-amd64/bin
    sudo mv /tmp/ninja /opt/cmsis-toolbox-linux-amd64/bin/ninja
    sudo chmod a+x /opt/cmsis-toolbox-linux-amd64/bin/ninja
    rm -f "${TMP_NINJA}"
else
    echo "Ninja already installed at /opt/cmsis-toolbox-linux-amd64/bin/ninja."
fi

echo "=== [4/5] Installing ARM GNU Toolchain 14.2.rel1 ==="
if [ ! -x /opt/gcc-arm-none-eabi/bin/arm-none-eabi-gcc ]; then
    TMP_GCC="/tmp/gcc-arm-none-eabi-14.2.rel1.tar.xz"
    wget -q --show-progress -O "${TMP_GCC}" \
        "https://developer.arm.com/-/media/Files/downloads/gnu/14.2.rel1/binrel/arm-gnu-toolchain-14.2.rel1-x86_64-arm-none-eabi.tar.xz"
    sudo mkdir -p /opt/gcc-arm-none-eabi
    sudo tar -xf "${TMP_GCC}" --strip-components=1 -C /opt/gcc-arm-none-eabi
    rm -f "${TMP_GCC}"
else
    echo "ARM GNU Toolchain already installed at /opt/gcc-arm-none-eabi."
fi

echo "=== [5/5] Configuring ~/.bashrc environment variables ==="
if ! grep -q "GCC_TOOLCHAIN_14_2_1" ~/.bashrc; then
    cat >> ~/.bashrc << 'EOF'

# SRW1500 MCU SDK Toolchain & Ninja
export PATH="$PATH:/opt/gcc-arm-none-eabi/bin:/opt/cmsis-toolbox-linux-amd64/bin"
export GCC_TOOLCHAIN_14_2_1="/opt/gcc-arm-none-eabi/bin"
EOF
    echo "Added PATH and GCC_TOOLCHAIN_14_2_1 to ~/.bashrc"
else
    echo "GCC_TOOLCHAIN_14_2_1 already configured in ~/.bashrc"
fi

echo ""
echo "Setup complete! Run the following to restore submodules and test a build:"
echo "  source ~/.bashrc"
echo "  cd ${SDK_DIR}"
echo "  bash clone_submodule.sh"
echo "  make wifi_test_app_defconfig && make build"
