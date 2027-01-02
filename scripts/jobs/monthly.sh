#!/bin/bash
# Tracked monthly closeout job (Loop 3).
# Runs quiet dry-run safeguards audit + deterministic timeline milestones rollup
# via run_locked_job.sh; exit 3 (attention) from monthly-audit is logged without failing launchd.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-${SECONDBRAIN_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}}"
export SB_REPO_ROOT="${REPO_ROOT}"
cd "${REPO_ROOT}" || exit 1

if [ -n "${SB_REQUIRE_MOUNT:-}" ] && [ ! -d "${SB_REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount ${SB_REQUIRE_MOUNT} is not available; aborting monthly job" >&2
  exit 1
fi

PYTHON_BIN="${SB_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

LOG_DIR="${SB_LOG_DIR:-.runtime/logs}"
LOG_FILE="${LOG_DIR}/scheduled_monthly.log"
MAX_BYTES="${SB_LOG_MAX_BYTES:-5242880}"
KEEP="${SB_LOG_ROTATIONS:-3}"
if ! [ "${KEEP}" -ge 1 ] 2>/dev/null; then
  KEEP=3
fi
mkdir -p "${LOG_DIR}"

if [ -f "${LOG_FILE}" ]; then
  "${PYTHON_BIN}" -m lever_secondbrain.runtime.gc --root "${REPO_ROOT}" rotate-logs \
    --file "${LOG_FILE}" --max-bytes "${MAX_BYTES}" --keep "${KEEP}" --apply >/dev/null \
    || echo "WARNING: log rotation failed for ${LOG_FILE}" >&2
fi

OVERALL=0

RUN_LOCKED_JOB="${REPO_ROOT}/scripts/run_locked_job.sh" # fallback when REPO_ROOT is a separate workspace
if [ ! -x "${RUN_LOCKED_JOB}" ]; then
  RUN_LOCKED_JOB="${SCRIPT_DIR}/../run_locked_job.sh" # script-dir fallback
fi

run_step() {
  local task="$1"
  shift
  local out status ts
  out="$("${RUN_LOCKED_JOB}" "${task}" -- "$@" 2>&1)"
  status=$?
  ts="$(date '+%Y-%m-%d %H:%M:%S')"
  {
    printf '[%s] job=%s exit=%s\n' "${ts}" "${task}" "${status}"
    printf '%s\n' "${out}"
  } >> "${LOG_FILE}"
  printf '%s\n' "${out}"
  if [ "${status}" -ne 0 ]; then
    OVERALL=1
  fi
}

run_step "monthly-audit" "${PYTHON_BIN}" -c '
import subprocess, sys
proc = subprocess.run([sys.executable, "-m", "lever_secondbrain.safeguards.cli", "--root", sys.argv[1], "monthly-audit"])
sys.exit(0 if proc.returncode in (0, 3) else proc.returncode)
' "${REPO_ROOT}"

run_step "rollup-milestones" "${PYTHON_BIN}" -m lever_secondbrain.views.cli --root "${REPO_ROOT}" rollup-milestones --json

run_step "assets-audit" "${PYTHON_BIN}" -c '
import subprocess, sys
proc = subprocess.run([sys.executable, "-m", "lever_secondbrain.assets.cli", "--root", sys.argv[1], "check", "--json"])
sys.exit(0 if proc.returncode in (0, 3) else proc.returncode)
' "${REPO_ROOT}"

run_step "media-audit" "${PYTHON_BIN}" -c '
import subprocess, sys
proc = subprocess.run([sys.executable, "-m", "lever_secondbrain.media.cli", "--root", sys.argv[1], "check", "--scan-memory", "--json"])
sys.exit(0 if proc.returncode in (0, 3) else proc.returncode)
' "${REPO_ROOT}"

exit "${OVERALL}"
