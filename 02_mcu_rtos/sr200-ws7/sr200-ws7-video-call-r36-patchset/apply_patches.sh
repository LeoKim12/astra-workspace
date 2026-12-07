#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<EOF
Usage: $0 [--check] <sr200_workspace_dir>

Applies the SR200 video-call patch set (0001..0007 in 'series') onto a
prepared sr200-ws7-video-call workspace (r36 / r38) containing both
'synaptics/' and 'astra_sr/sr22x/'.

Options:
  --check   Dry-run only (verifies all patches apply cleanly without modifying files)
  -h,--help Show this help
EOF
}

DRY_RUN=0
TARGET=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      if [[ -z "$TARGET" ]]; then
        TARGET="$1"
        shift
      else
        echo "Unexpected argument: $1" >&2
        usage >&2
        exit 2
      fi
      ;;
  esac
done

if [[ -z "$TARGET" ]]; then
  usage >&2
  exit 2
fi

if [[ ! -d "$TARGET/synaptics" || ! -d "$TARGET/astra_sr/sr22x" ]]; then
  echo "Error: '$TARGET' must contain both 'synaptics/' and 'astra_sr/sr22x/'." >&2
  exit 1
fi

PATCH_FLAGS=(-p1 --forward --batch --fuzz=3)
if [[ "$DRY_RUN" -eq 1 ]]; then
  PATCH_FLAGS+=(--dry-run)
  echo "=== DRY-RUN CHECK on $TARGET ==="
else
  echo "=== APPLYING PATCH SET to $TARGET ==="
fi

while IFS= read -r patch_name; do
  [[ -z "$patch_name" || "$patch_name" == \#* ]] && continue
  patch_path="$SCRIPT_DIR/$patch_name"
  if [[ ! -f "$patch_path" ]]; then
    echo "Missing patch file: $patch_path" >&2
    exit 1
  fi
  echo "--> $patch_name"
  patch -d "$TARGET" "${PATCH_FLAGS[@]}" < "$patch_path"
done < "$SCRIPT_DIR/series"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "All patches passed dry-run cleanly!"
else
  echo "All patches applied successfully!"
fi
