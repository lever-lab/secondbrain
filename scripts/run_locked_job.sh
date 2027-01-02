#!/bin/bash
# Repository-internal idempotent wrapper for launchd-style background jobs.
#
# Usage: scripts/run_locked_job.sh <task-name> -- <command> [args...]
#
# Delegates to lever_secondbrain.runtime.jobs, which takes a non-blocking exclusive flock
# on .runtime/locks/<task>.lock, records status in .runtime/state/jobs_status.json,
# and detects stale lock metadata left by a crashed holder. Overlapping firings
# skip cleanly with status skipped_locked and exit 0.
set -euo pipefail

if [ "$#" -lt 3 ] || [ "$2" != "--" ]; then
  echo "usage: $0 <task-name> -- <command> [args...]" >&2
  exit 2
fi

TASK="$1"
shift 2
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-${SECONDBRAIN_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}}"
export SB_REPO_ROOT="${REPO_ROOT}"
cd "${REPO_ROOT}"

PYTHON_BIN="${SB_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

exec "${PYTHON_BIN}" -m lever_secondbrain.runtime.jobs run "${TASK}" -- "$@"
