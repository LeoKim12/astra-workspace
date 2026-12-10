#!/usr/bin/env bash
# Source this file before building HiFi5/HiFi1 sysbuild images:
#   source env_hifi.sh

export XT_INSTALL_BASE="/home/leo-kim/astra-workspace/02_mcu_rtos/xtensa/RI-2022.10-linux"
export XTENSA_TOOLCHAIN_PATH="$XT_INSTALL_BASE/XtDevTools/install/tools/RJ-2024.4-linux"
export XTENSA_TOOLS_BIN="$XTENSA_TOOLCHAIN_PATH/XtensaTools/bin"
export XTENSA_ROOT="$XT_INSTALL_BASE"
export XTENSA_CORE_HIFI5="Indus_HiFi5_rev3p0_swup"
export XTENSA_CORE_HIFI1="Indus_HiFi1_rev4p0_swup"
export HIFI5_XTENSA_SYSTEM="$XTENSA_TOOLCHAIN_PATH/XtensaTools/config"
export HIFI1_XTENSA_SYSTEM="$XTENSA_TOOLCHAIN_PATH/XtensaTools/config"

case ":$PATH:" in
  *":$XTENSA_TOOLS_BIN:"*) ;;
  *) export PATH="$XTENSA_TOOLS_BIN:$PATH" ;;
esac

# Cadence floating license server (override if using a local license file)
export LM_LICENSE_FILE="${LM_LICENSE_FILE:-5283@sjc1uvp-edalic15.synaptics.com}"

echo "XTENSA_TOOLCHAIN_PATH = $XTENSA_TOOLCHAIN_PATH"
echo "XTENSA_CORE_HIFI5     = $XTENSA_CORE_HIFI5"
echo "XTENSA_CORE_HIFI1     = $XTENSA_CORE_HIFI1"
echo "HIFI5_XTENSA_SYSTEM   = $HIFI5_XTENSA_SYSTEM"
echo "LM_LICENSE_FILE       = $LM_LICENSE_FILE"
