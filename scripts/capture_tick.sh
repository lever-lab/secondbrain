#!/bin/bash
# Near-real-time capture tick wrapper for launchd (every 2 minutes).
# Runs the incremental cursor tick for all sources in .runtime/capture_sources.toml,
# refreshes the local SQLite FTS5 index incrementally whenever new entries are written,
# and rotates capture_tick.log once it exceeds SB_LOG_MAX_BYTES.
#
# Machine-specific settings are NOT hardcoded here. Put them in the optional,
# gitignored file .runtime/capture_tick.env (see templates/runtime/capture_tick.example.env):
#   SB_REQUIRE_MOUNT=/path/that/must/exist   abort when this path is missing (e.g. unmounted volume)
#   SB_EXTRA_PATH=/path/to/extra/bin         prepended to PATH (e.g. for the optional zstd tool)
#   SB_LOG_DIR=/path/to/log/dir              log directory (default: <repo>/.runtime/logs)
#   SB_LOG_MAX_BYTES=5242880                 rotate capture_tick.log above this size (default: 5 MiB)
#   SB_LOG_ROTATIONS=3                       rotated log generations to keep (default: 3)
#   SB_SKIP_FTS_INDEX=1                      optional: skip automatic post-capture FTS5 indexing
#   SB_CAPTURE_QUIET=1                       optional: suppress stdout dump (already written to capture_tick.log)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${SB_REPO_ROOT:-${SECONDBRAIN_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}}"
export SB_REPO_ROOT="${REPO_ROOT}"
cd "${REPO_ROOT}" || exit 1

ENV_FILE="${SB_CAPTURE_ENV:-.runtime/capture_tick.env}"
if [ -f "${ENV_FILE}" ]; then
  # Export every assignment so the Python capture process inherits it.
  set -a
  # shellcheck disable=SC1090
  . "${ENV_FILE}"
  set +a
fi

# Ensure optional tools (for example zstd) are found on macOS.
if [ -n "${SB_EXTRA_PATH:-}" ]; then
  export PATH="${SB_EXTRA_PATH}:/opt/homebrew/bin:${PATH}"
else
  export PATH="/opt/homebrew/bin:${PATH}"
fi

PYTHON_BIN="${SB_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

# Abort early when a required mount point (for example an external volume) is missing.
if [ -n "${SB_REQUIRE_MOUNT:-}" ] && [ ! -d "${SB_REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount ${SB_REQUIRE_MOUNT} is not available; aborting capture tick" >&2
  exit 1
fi

# Optional scheduled-job dispatch. macOS privacy controls can stop a plain launchd
# /bin/bash job from reading an external volume, while a launcher app that already
# has Full Disk Access can. When such a launcher runs this script with
# SB_SCHEDULED_JOB set, run that job instead of the capture tick:
#   - If SB_SCHEDULED_JOB_DIR is set, run ${SB_SCHEDULED_JOB_DIR}/<name>.sh.
#   - Otherwise prefer tracked scripts/jobs/<name>.sh, falling back to .runtime/bin/<name>.sh.
if [ -n "${SB_SCHEDULED_JOB:-}" ]; then
  case "${SB_SCHEDULED_JOB}" in
    *[!A-Za-z0-9_-]*|"") echo "ERROR: invalid SB_SCHEDULED_JOB name" >&2; exit 2 ;;
  esac
  if [ -n "${SB_SCHEDULED_JOB_DIR:-}" ]; then
    JOB_SCRIPT="${SB_SCHEDULED_JOB_DIR}/${SB_SCHEDULED_JOB}.sh"
  elif [ -f "${REPO_ROOT}/scripts/jobs/${SB_SCHEDULED_JOB}.sh" ]; then
    JOB_SCRIPT="${REPO_ROOT}/scripts/jobs/${SB_SCHEDULED_JOB}.sh"
  else
    JOB_SCRIPT="${REPO_ROOT}/.runtime/bin/${SB_SCHEDULED_JOB}.sh"
  fi
  if [ ! -f "${JOB_SCRIPT}" ]; then
    echo "ERROR: scheduled job script not found: ${JOB_SCRIPT}" >&2
    exit 1
  fi
  exec /bin/bash "${JOB_SCRIPT}"
fi

LOG_DIR="${SB_LOG_DIR:-.runtime/logs}"
LOG_FILE="${LOG_DIR}/capture_tick.log"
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

OUTPUT="$("${PYTHON_BIN}" -m lever_secondbrain.capture.cli --root "${REPO_ROOT}" tick --json 2>&1)"
STATUS=$?

FTS_NOTE=""
if [ "${SB_SKIP_FTS_INDEX:-0}" != "1" ]; then
  SHOULD_INDEX="$("${PYTHON_BIN}" -c '
import json, os, sys
raw = sys.stdin.read()
try:
    data = json.loads(raw)
except Exception:
    print("0")
    raise SystemExit(0)
if not isinstance(data, dict):
    print("0")
    raise SystemExit(0)
written = int(data.get("written") or 0)
db_missing = not os.path.isfile(".runtime/state/fts5.sqlite")
print("1" if (written > 0 or db_missing) else "0")
' <<< "${OUTPUT}" 2>/dev/null || echo "0")"
  if [ "${SHOULD_INDEX}" = "1" ]; then
    FTS_OUT="$("${PYTHON_BIN}" -m lever_secondbrain.state.cli --root "${REPO_ROOT}" index 2>&1)"
    FTS_STATUS=$?
    FTS_COMPACT="${FTS_OUT//$'\n'/ }"
    FTS_NOTE=" fts_exit=${FTS_STATUS} fts=${FTS_COMPACT}"
    if [ "${FTS_STATUS}" -ne 0 ] && [ "${STATUS}" -eq 0 ]; then
      STATUS="${FTS_STATUS}"
    fi
  fi
fi

TIMESTAMP="$(date '+%Y-%m-%d %H:%M:%S')"
COMPACT_OUTPUT="${OUTPUT//$'\n'/ }"
printf '[%s] exit=%s %s%s\n' "${TIMESTAMP}" "${STATUS}" "${COMPACT_OUTPUT}" "${FTS_NOTE}" >> "${LOG_FILE}"

if [ "${SB_CAPTURE_QUIET:-0}" != "1" ]; then
  printf '%s\n' "${OUTPUT}"
fi
exit "${STATUS}"
