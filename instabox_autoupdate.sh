#!/usr/bin/env bash
# Backward-compatible entry point for the unified safe InstaBox updater.
set -Eeuo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UPDATER="$SCRIPT_DIR/instabox_autodeploy.sh"
if [[ ! -f "$UPDATER" ]]; then
  echo "ERROR: $UPDATER is missing; refusing to run the legacy updater." >&2
  exit 1
fi
case "${1:-}" in
  install|now|status|update)
    exec /bin/bash "$UPDATER" "$1"
    ;;
  *)
    echo "Usage: bash instabox_autoupdate.sh <install|now|status|update>" >&2
    exit 2
    ;;
esac
