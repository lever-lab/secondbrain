#!/bin/bash
# Tracked weekly cognition extraction job (Loop 3).
# Runs Monday against the completed 7-day window ending yesterday, via run_locked_job.sh.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-${SECONDBRAIN_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}}"
export SB_REPO_ROOT="${REPO_ROOT}"
cd "${REPO_ROOT}" || exit 1

if [ -n "${SB_REQUIRE_MOUNT:-}" ] && [ ! -d "${SB_REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount ${SB_REQUIRE_MOUNT} is not available; aborting weekly job" >&2
  exit 1
fi

PYTHON_BIN="${SB_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

LOG_DIR="${SB_LOG_DIR:-.runtime/logs}"
LOG_FILE="${LOG_DIR}/scheduled_weekly.log"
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

RUN_LOCKED_JOB="${REPO_ROOT}/scripts/run_locked_job.sh" # fallback when REPO_ROOT is a separate workspace
if [ ! -x "${RUN_LOCKED_JOB}" ]; then
  RUN_LOCKED_JOB="${SCRIPT_DIR}/../run_locked_job.sh" # script-dir fallback
fi

run_step() {
  local task="$1"
  shift
  "${RUN_LOCKED_JOB}" "${task}" -- "$@" 2>&1
}

YESTERDAY="${SB_END_DATE:-$("${PYTHON_BIN}" -c 'import datetime as dt; print((dt.date.today() - dt.timedelta(days=1)).isoformat())')}"
OUT="$(run_step "weekly-extract" "${PYTHON_BIN}" -m lever_secondbrain.knowledge.cli --root "${REPO_ROOT}" extract --end "${YESTERDAY}" --days 7)"
STATUS=$?
TS="$(date '+%Y-%m-%d %H:%M:%S')"
{
  printf '[%s] job=weekly-extract end=%s exit=%s\n' "${TS}" "${YESTERDAY}" "${STATUS}"
  printf '%s\n' "${OUT}"
} >> "${LOG_FILE}"
printf '%s\n' "${OUT}"
exit "${STATUS}"
