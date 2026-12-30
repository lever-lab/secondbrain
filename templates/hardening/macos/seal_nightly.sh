#!/usr/bin/env bash
set -euo pipefail

# Nightly hard-seal wrapper for macOS root LaunchDaemon.
# Copy outside untrusted writable locations or enforce root:wheel 0755 before enabling.

REPO_ROOT="${SECONDBRAIN_ROOT:-__REPO_ROOT__}"
PYTHON_BIN="${PYTHON_BIN:-__PYTHON_BIN__}"

cd "$REPO_ROOT"
exec "$PYTHON_BIN" -m lever_secondbrain.runtime.seal seal --root "$REPO_ROOT" --mode hard --apply --json
