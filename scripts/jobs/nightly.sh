#!/bin/bash
# Tracked nightly closeout job (Loop 2).
# Chains capture-scan -> views build -> safeguards daily-review -> incremental FTS5 index,
# recording each step in .runtime/state/jobs_status.json via scripts/run_locked_job.sh.
#
# Normal safeguards "attention" findings (exit code 3) are preserved in the JSON log
# without raising a scheduler failure code.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-${SECONDBRAIN_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}}"
export SB_REPO_ROOT="${REPO_ROOT}"
cd "${REPO_ROOT}" || exit 1

if [ -n "${SB_REQUIRE_MOUNT:-}" ] && [ ! -d "${SB_REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount ${SB_REQUIRE_MOUNT} is not available; aborting nightly job" >&2
  exit 1
fi

PYTHON_BIN="${SB_PYTHON:-/usr/bin/python3}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

LOG_DIR="${SB_LOG_DIR:-.runtime/logs}"
LOG_FILE="${LOG_DIR}/scheduled_nightly.log"
MAX_BYTES="${SB_LOG_MAX_BYTES:-5242880}"
KEEP="${SB_LOG_ROTATIONS:-3}"
if ! [ "${KEEP}" -ge 1 ] 2>/dev/null; then
  KEEP=3
fi
mkdir -p "${LOG_DIR}"

if [ -f "${LOG_FILE}" ]; then
  CUR_BYTES="$(wc -c < "${LOG_FILE}" | tr -d ' ')"
  if [ -n "${CUR_BYTES}" ] && [ "${CUR_BYTES}" -ge "${MAX_BYTES}" ] 2>/dev/null; then
    i="${KEEP}"
    while [ "${i}" -gt 1 ]; do
      prev=$((i - 1))
      if [ -f "${LOG_FILE}.${prev}" ]; then
        mv -f "${LOG_FILE}.${prev}" "${LOG_FILE}.${i}"
      fi
      i="${prev}"
    done
    mv -f "${LOG_FILE}" "${LOG_FILE}.1"
  fi
fi

TODAY="${SB_DATE:-$(date '+%Y-%m-%d')}"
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
  if [ "${status}" -ne 0 ]; then
    OVERALL=1
  fi
}

run_step "capture-scan" "${PYTHON_BIN}" -m lever_secondbrain.knowledge.cli --root "${REPO_ROOT}" capture-scan --date "${TODAY}"

if [ "${SB_SKIP_VIEWS:-0}" != "1" ]; then
  run_step "daily-digest" "${PYTHON_BIN}" -m lever_secondbrain.views.cli --root "${REPO_ROOT}" build --date "${TODAY}" --json
fi

# daily-review returns exit 3 when open items require attention (not a process crash).
run_step "daily-review" "${PYTHON_BIN}" -c '
import subprocess, sys
proc = subprocess.run([sys.executable, "-m", "lever_secondbrain.safeguards.cli", "--root", sys.argv[1], "daily-review"])
sys.exit(0 if proc.returncode in (0, 3) else proc.returncode)
' "${REPO_ROOT}"

run_step "promote-scan" "${PYTHON_BIN}" -m lever_secondbrain.safeguards.cli --root "${REPO_ROOT}" promote-scan

run_step "fts-index" "${PYTHON_BIN}" -m lever_secondbrain.state.cli --root "${REPO_ROOT}" index

run_step "upper-index" "${PYTHON_BIN}" -m lever_secondbrain.recall.cli --root "${REPO_ROOT}" index

if [ -f "${REPO_ROOT}/.runtime/state/memory_integrity.json" ]; then
  run_step "integrity-check" "${PYTHON_BIN}" -m lever_secondbrain.safeguards.cli --root "${REPO_ROOT}" integrity checkpoint --json
fi

if [ "${SB_SKIP_BACKUP:-0}" != "1" ] && [ -f "${REPO_ROOT}/.runtime/backup.toml" ]; then
  run_step "backup" "${PYTHON_BIN}" -m lever_secondbrain.backup.cli --root "${REPO_ROOT}" run --json
fi

exit "${OVERALL}"
