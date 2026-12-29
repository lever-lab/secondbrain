#!/bin/bash
# Tracked weekly cognition extraction job (Loop 3).
# Runs Monday against the completed 7-day window ending yesterday, via run_locked_job.sh.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}"
cd "${REPO_ROOT}" || exit 1

if [ -n "${SB_REQUIRE_MOUNT:-}" ] && [ ! -d "${SB_REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount ${SB_REQUIRE_MOUNT} is not available; aborting weekly job" >&2
  exit 1
fi

PYTHON_BIN="${SB_PYTHON:-/usr/bin/python3}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

LOG_DIR="${SB_LOG_DIR:-.runtime/logs}"
LOG_FILE="${LOG_DIR}/scheduled_weekly.log"
MAX_BYTES="${SB_LOG_MAX_BYTES:-5242880}"
mkdir -p "${LOG_DIR}"

if [ -f "${LOG_FILE}" ]; then
  CUR_BYTES="$(wc -c < "${LOG_FILE}" | tr -d ' ')"
  if [ -n "${CUR_BYTES}" ] && [ "${CUR_BYTES}" -ge "${MAX_BYTES}" ]; then
    mv -f "${LOG_FILE}" "${LOG_FILE}.1"
  fi
fi

YESTERDAY="${SB_END_DATE:-$("${PYTHON_BIN}" -c 'import datetime as dt; print((dt.date.today() - dt.timedelta(days=1)).isoformat())')}"
OUT="$("${REPO_ROOT}/scripts/run_locked_job.sh" weekly-extract -- "${PYTHON_BIN}" -m lever_secondbrain.knowledge.cli extract --end "${YESTERDAY}" --days 7 2>&1)"
STATUS=$?
TS="$(date '+%Y-%m-%d %H:%M:%S')"
{
  printf '[%s] job=weekly-extract end=%s exit=%s\n' "${TS}" "${YESTERDAY}" "${STATUS}"
  printf '%s\n' "${OUT}"
} >> "${LOG_FILE}"
printf '%s\n' "${OUT}"
exit "${STATUS}"
