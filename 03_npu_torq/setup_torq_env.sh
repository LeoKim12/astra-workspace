#!/usr/bin/env bash
# ==============================================================================
# Synaptics Torq NPU Environment Setup Script (SL2619 / Torq T1 + Coral NPU)
# NOTE: torq-compiler and torq-runtime wheels require Python 3.12 (cp312).
# On Ubuntu 24.04/26.04 (where system python3 may be 3.14), this script uses
# 'uv' or 'python3.12' to create a Python 3.12 virtual environment in .venv.
# ==============================================================================
set -euo pipefail

TORQ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE_ROOT="$(cd "${TORQ_ROOT}/.." && pwd)"
export PATH="${WORKSPACE_ROOT}/04_tools/bin:${HOME}/.local/bin:${PATH}"
export UV_PYTHON_INSTALL_DIR="${TORQ_ROOT}/.uv-python"
export UV_CACHE_DIR="${TORQ_ROOT}/.uv-cache"
VENV_DIR="${TORQ_ROOT}/.venv-py312"

echo "=================================================================="
echo " Setting up Synaptics Torq NPU Python 3.12 Environment"
echo "  - Torq Root : ${TORQ_ROOT}"
echo "  - Venv Path : ${VENV_DIR}"
echo "=================================================================="

if [ -x "${VENV_DIR}/bin/python" ]; then
    echo "[1/3] Reusing existing Python 3.12 venv at ${VENV_DIR}..."
elif command -v uv >/dev/null 2>&1; then
    echo "[1/3] Creating Python 3.12 venv via uv..."
    uv venv --python 3.12 --seed --clear "${VENV_DIR}"
elif command -v python3.12 >/dev/null 2>&1; then
    echo "[1/3] Creating Python 3.12 venv via python3.12..."
    python3.12 -m venv "${VENV_DIR}"
else
    echo "WARNING: Neither 'uv' nor 'python3.12' was found on the host."
    echo "Because Ubuntu 26.04 defaults to Python 3.14 and torq-compiler/torq-runtime"
    echo "wheels are built for Python 3.12 (cp312), please install uv first:"
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo "and then re-run: bash ${BASH_SOURCE[0]}"
    exit 1
fi

# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"

echo "[2/3] Installing torq-tools (with torq-compiler==2.3.0)..."
if command -v uv >/dev/null 2>&1; then
    uv pip install --python "${VENV_DIR}/bin/python" --index-strategy unsafe-best-match -e "${TORQ_ROOT}/torq-tools" --extra-index-url https://download.pytorch.org/whl/cpu
    echo "[3/3] Installing torq-examples requirements (torq-runtime==2.3.0)..."
    uv pip install --python "${VENV_DIR}/bin/python" --index-strategy unsafe-best-match -r "${TORQ_ROOT}/torq-examples/requirements.txt"
else
    pip install --no-cache-dir --upgrade pip
    pip install --no-cache-dir -e "${TORQ_ROOT}/torq-tools" --extra-index-url https://download.pytorch.org/whl/cpu
    echo "[3/3] Installing torq-examples requirements (torq-runtime==2.3.0)..."
    pip install --no-cache-dir -r "${TORQ_ROOT}/torq-examples/requirements.txt"
fi

echo "=================================================================="
echo " Torq Python 3.12 Environment is ready!"
echo " Activate with: source ${VENV_DIR}/bin/activate"
echo "=================================================================="
