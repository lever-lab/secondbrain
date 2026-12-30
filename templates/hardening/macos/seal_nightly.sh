#!/usr/bin/env bash
set -euo pipefail

# Nightly hard-seal wrapper for macOS root LaunchDaemon.
# Must be installed into a root:wheel 0755 location outside user-writable checkouts
# (for example /usr/local/libexec/secondbrain-seal/seal_nightly.sh), executing a
# root-owned read-only copy of lever_secondbrain under SECONDBRAIN_CODE_DIR.

REPO_ROOT="${SECONDBRAIN_ROOT:-__REPO_ROOT__}"
CODE_DIR="${SECONDBRAIN_CODE_DIR:-/usr/local/libexec/secondbrain-seal/code}"
PYTHON_BIN="${PYTHON_BIN:-__PYTHON_BIN__}"

if [ ! -d "$CODE_DIR/lever_secondbrain" ]; then
  echo "ERROR: missing staged code directory: $CODE_DIR/lever_secondbrain" >&2
  exit 2
fi

cd "$CODE_DIR"
exec "$PYTHON_BIN" -s -m lever_secondbrain.runtime.seal seal --root "$REPO_ROOT" --mode hard --apply --json
