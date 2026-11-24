#!/usr/bin/env bash
# ==============================================================================
# Fork Core Synaptics Astra & Torq Repositories to LeoKim12 and Sync Remotes
# Target Repositories:
#   1. synaptics-astra/sdk            -> LeoKim12/sdk
#   2. synaptics-astra/meta-synaptics -> LeoKim12/meta-synaptics
#   3. synaptics-torq/torq-examples   -> LeoKim12/torq-examples
#   4. synaptics-torq/torq-tools      -> LeoKim12/torq-tools
# ==============================================================================
set -euo pipefail

WORKSPACE_ROOT="/home/leo-kim/astra-workspace"
GH_BIN="${WORKSPACE_ROOT}/04_tools/bin/gh"
GH_USER="LeoKim12"

if [ ! -x "${GH_BIN}" ]; then
    GH_BIN="$(command -v gh || true)"
fi

if [ -z "${GH_BIN}" ]; then
    echo "ERROR: GitHub CLI (gh) not found."
    exit 1
fi

echo "=================================================================="
echo " [1/3] Checking GitHub CLI Authentication (${GH_USER})"
echo "=================================================================="
if ! "${GH_BIN}" auth status >/dev/null 2>&1; then
    echo "You are not logged in to GitHub CLI yet. Starting interactive login..."
    "${GH_BIN}" auth login --hostname github.com --git-protocol https --web
fi

"${GH_BIN}" auth setup-git --hostname github.com

echo "=================================================================="
echo " [2/3] Creating Forks under https://github.com/${GH_USER}"
echo "=================================================================="
REPOS=(
    "synaptics-astra/sdk"
    "synaptics-astra/meta-synaptics"
    "synaptics-torq/torq-examples"
    "synaptics-torq/torq-tools"
)

for repo in "${REPOS[@]}"; do
    repo_name="${repo##*/}"
    if "${GH_BIN}" repo view "${GH_USER}/${repo_name}" >/dev/null 2>&1; then
        echo "  ✔ Fork already exists: ${GH_USER}/${repo_name}"
    else
        echo "  + Forking ${repo} -> ${GH_USER}/${repo_name} ..."
        "${GH_BIN}" repo fork "${repo}" --clone=false --default-branch-only=false
    fi
done

echo "=================================================================="
echo " [3/3] Verifying Local Remotes (origin -> ${GH_USER}, upstream -> official)"
echo "=================================================================="
configure_remotes() {
    local dir="$1"
    local upstream_url="$2"
    local origin_url="$3"

    echo "  -> ${dir}"
    git -C "${dir}" remote set-url origin "${origin_url}" 2>/dev/null || git -C "${dir}" remote add origin "${origin_url}"
    git -C "${dir}" remote set-url upstream "${upstream_url}" 2>/dev/null || git -C "${dir}" remote add upstream "${upstream_url}"
    git -C "${dir}" remote -v | sed 's/^/     /'
}

configure_remotes \
    "${WORKSPACE_ROOT}/01_mpu_yocto/sdk" \
    "https://github.com/synaptics-astra/sdk.git" \
    "https://github.com/${GH_USER}/sdk.git"

configure_remotes \
    "${WORKSPACE_ROOT}/01_mpu_yocto/sdk/meta-synaptics" \
    "https://github.com/synaptics-astra/meta-synaptics.git" \
    "https://github.com/${GH_USER}/meta-synaptics.git"

configure_remotes \
    "${WORKSPACE_ROOT}/03_npu_torq/torq-examples" \
    "https://github.com/synaptics-torq/torq-examples.git" \
    "https://github.com/${GH_USER}/torq-examples.git"

configure_remotes \
    "${WORKSPACE_ROOT}/03_npu_torq/torq-tools" \
    "https://github.com/synaptics-torq/torq-tools.git" \
    "https://github.com/${GH_USER}/torq-tools.git"

echo "=================================================================="
echo " All 4 repositories are forked to ${GH_USER} and remotes are configured!"
echo "=================================================================="
