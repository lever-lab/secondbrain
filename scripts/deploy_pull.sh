#!/bin/bash
# Safe, lock-aware, fast-forward-only deployment update and verification script.
#
# Defaults to read-only --plan mode so it never mutates a checkout by accident.
# Pass --apply to pull fast-forward commits under .runtime/capture_tick.lock and
# run post-deploy verification (optional --auto-rollback on check failure).
#
# Usage:
#   scripts/deploy_pull.sh [--repo DIR] [--remote origin] [--branch main]
#                          [--require-mount DIR] [--plan | --apply]
#                          [--skip-tests] [--auto-rollback] [--lock-timeout SEC]
#                          [--python BIN]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REMOTE="origin"
BRANCH="main"
REQUIRE_MOUNT=""
MODE="plan"
SKIP_TESTS=0
AUTO_ROLLBACK=0
LOCK_TIMEOUT=30
PYTHON_BIN="${PYTHON:-python3}"

usage() {
  cat <<'EOF'
Usage: scripts/deploy_pull.sh [OPTIONS]

Options:
  --repo DIR          Target repository checkout (default: script's repo)
  --remote NAME       Git remote name (default: origin)
  --branch NAME       Branch to fast-forward (default: main)
  --require-mount DIR Abort if this mount/directory is missing
  --plan              Read-only pre-flight: fetch and show pending commits (default)
  --apply             Fast-forward pull under capture_tick.lock and verify
  --skip-tests        Skip full unittest discovery during post-pull verification
  --auto-rollback     Reset --hard to previous HEAD if verification fails
  --lock-timeout SEC  Seconds to wait for capture_tick.lock (default: 30)
  --python BIN        Python interpreter (default: python3)
  -h, --help          Show this help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --repo) REPO_DIR="$2"; shift 2 ;;
    --remote) REMOTE="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --require-mount) REQUIRE_MOUNT="$2"; shift 2 ;;
    --plan) MODE="plan"; shift ;;
    --apply) MODE="apply"; shift ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    --auto-rollback) AUTO_ROLLBACK=1; shift ;;
    --lock-timeout) LOCK_TIMEOUT="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -n "${REQUIRE_MOUNT}" ] && [ ! -d "${REQUIRE_MOUNT}" ]; then
  echo "ERROR: required mount is not available: ${REQUIRE_MOUNT}" >&2
  exit 2
fi

if [ ! -d "${REPO_DIR}" ]; then
  echo "ERROR: repository directory not found: ${REPO_DIR}" >&2
  exit 2
fi

REPO_DIR="$(cd "${REPO_DIR}" && pwd)"

if ! git -C "${REPO_DIR}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "ERROR: not a git repository: ${REPO_DIR}" >&2
  exit 2
fi

CURRENT_BRANCH="$(git -C "${REPO_DIR}" symbolic-ref --short HEAD 2>/dev/null || true)"
if [ "${CURRENT_BRANCH}" != "${BRANCH}" ]; then
  echo "ERROR: expected branch '${BRANCH}', found '${CURRENT_BRANCH:-DETACHED}' in ${REPO_DIR}" >&2
  exit 2
fi

DIRTY="$(git -C "${REPO_DIR}" status --porcelain)"
if [ -n "${DIRTY}" ]; then
  echo "ERROR: working tree is not clean in ${REPO_DIR}; refusing to pull:" >&2
  printf '%s\n' "${DIRTY}" >&2
  exit 2
fi

PREV_SHA="$(git -C "${REPO_DIR}" rev-parse HEAD)"

git -C "${REPO_DIR}" fetch --quiet "${REMOTE}" "${BRANCH}"
TARGET_SHA="$(git -C "${REPO_DIR}" rev-parse "${REMOTE}/${BRANCH}")"

if ! git -C "${REPO_DIR}" merge-base --is-ancestor "${PREV_SHA}" "${TARGET_SHA}"; then
  echo "ERROR: ${REMOTE}/${BRANCH} (${TARGET_SHA}) is not a fast-forward from HEAD (${PREV_SHA})" >&2
  exit 2
fi

AHEAD_COUNT="$(git -C "${REPO_DIR}" rev-list --count "${PREV_SHA}..${TARGET_SHA}")"

echo "repo=${REPO_DIR}"
echo "branch=${BRANCH} remote=${REMOTE}"
echo "prev_sha=${PREV_SHA}"
echo "target_sha=${TARGET_SHA}"
echo "pending_commits=${AHEAD_COUNT}"

if [ "${AHEAD_COUNT}" -gt 0 ]; then
  echo "--- pending commits ---"
  git -C "${REPO_DIR}" log --oneline "${PREV_SHA}..${TARGET_SHA}"
  echo "--- diff stat ---"
  git -C "${REPO_DIR}" diff --stat "${PREV_SHA}..${TARGET_SHA}"
else
  echo "status=already_up_to_date"
fi

if [ "${MODE}" = "plan" ]; then
  echo "mode=plan (no changes made; pass --apply to execute)"
  exit 0
fi

run_with_tick_lock() {
  "${PYTHON_BIN}" - "${REPO_DIR}/.runtime/capture_tick.lock" "${LOCK_TIMEOUT}" "$@" <<'PY'
import errno
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

lock_path = Path(sys.argv[1])
timeout = float(sys.argv[2])
cmd = sys.argv[3:]

lock_path.parent.mkdir(parents=True, exist_ok=True)
deadline = time.monotonic() + max(timeout, 0.0)
fh = lock_path.open("a+", encoding="utf-8")
acquired = False
try:
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
            break
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            if time.monotonic() >= deadline:
                print(f"ERROR: timed out waiting for lock {lock_path}", file=sys.stderr)
                sys.exit(3)
            time.sleep(0.2)
    proc = subprocess.run(cmd)
    sys.exit(proc.returncode)
finally:
    if acquired:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
    fh.close()
PY
}

if [ "${AHEAD_COUNT}" -gt 0 ]; then
  echo "--- pulling fast-forward under capture_tick.lock ---"
  run_with_tick_lock git -C "${REPO_DIR}" pull --ff-only "${REMOTE}" "${BRANCH}"
fi

verify_repo() {
  (
    cd "${REPO_DIR}" || exit 1
    echo "--- verify: adapter registry ---"
    "${PYTHON_BIN}" -m lever_secondbrain.capture.cli list --json >/dev/null || exit 1
    echo "--- verify: jobs status ---"
    "${PYTHON_BIN}" -m lever_secondbrain.runtime.jobs status >/dev/null || exit 1
    echo "--- verify: health check ---"
    "${PYTHON_BIN}" -m lever_secondbrain.runtime.health --root "${REPO_DIR}" --json >/dev/null || exit 1
    echo "--- verify: boundary check ---"
    "${PYTHON_BIN}" lever_secondbrain/tests/check_boundaries.py || exit 1
    if [ "${SKIP_TESTS}" -eq 0 ]; then
      echo "--- verify: unit tests ---"
      "${PYTHON_BIN}" -m unittest discover -s lever_secondbrain/tests || exit 1
    else
      echo "--- verify: unit tests skipped (--skip-tests) ---"
    fi
  )
}

warn_legacy_engine_refs() {
  "${PYTHON_BIN}" - "${REPO_DIR}" <<'PY' || true
import re
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
home = Path.home().expanduser()
pat = re.compile(
    r"(?:\bengine\.(?:capture|mcp|state|knowledge|views|safeguards|recall|runtime|assets|media|backup|query)\b"
    r"|^\s*(?:from|import)\s+engine(?:\.|\b))",
    re.MULTILINE,
)

candidates: list[Path] = []
rt = repo / ".runtime"
if rt.is_dir():
    for rel in ("capture_tick.env", "capture_sources.toml"):
        p = rt / rel
        if p.is_file():
            candidates.append(p)
    for sub in ("bin", "adapters"):
        sdir = rt / sub
        if sdir.is_dir():
            candidates.extend(sorted(p for p in sdir.iterdir() if p.is_file()))

for rel in (
    ".workbuddy/mcp.json",
    ".dsh/mcp.json",
    ".codex/config.toml",
    ".claude.json",
    ".gemini/antigravity/mcp_config.json",
    ".qwen/settings.json",
    ".cursor/mcp.json",
    "Library/LaunchAgents/io.secondbrain.capture.plist",
):
    p = home / rel
    if p.is_file():
        candidates.append(p)

hits: list[str] = []
for p in candidates:
    try:
        if p.stat().st_size > 1024 * 1024:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        continue
    if pat.search(text):
        hits.append(str(p))

if hits:
    print(
        "WARNING: legacy 'engine.*' references detected (v0.1.0 -> v0.1.1+ migration needed):",
        file=sys.stderr,
    )
    for h in hits:
        print(f"  - {h}", file=sys.stderr)
    print(
        "  Run `python3 -m lever_secondbrain.runtime.init --install-mcp <host> --apply` and "
        "`python3 -m lever_secondbrain.runtime.init --install-scheduler --apply` (and update any .runtime/ adapters/scripts to `lever_secondbrain.*`).",
        file=sys.stderr,
    )
PY
}

if verify_repo; then
  warn_legacy_engine_refs
  FINAL_SHA="$(git -C "${REPO_DIR}" rev-parse HEAD)"
  echo "DEPLOY_OK prev=${PREV_SHA} current=${FINAL_SHA}"
  echo "rollback_cmd=git -C \"${REPO_DIR}\" reset --hard ${PREV_SHA}"
  exit 0
else
  echo "ERROR: post-deploy verification failed" >&2
  if [ "${AUTO_ROLLBACK}" -eq 1 ] && [ "${AHEAD_COUNT}" -gt 0 ]; then
    echo "--- auto-rollback to ${PREV_SHA} under capture_tick.lock ---" >&2
    run_with_tick_lock git -C "${REPO_DIR}" reset --hard "${PREV_SHA}"
    echo "ROLLED_BACK current=${PREV_SHA}" >&2
  else
    echo "rollback_cmd=git -C \"${REPO_DIR}\" reset --hard ${PREV_SHA}" >&2
  fi
  exit 1
fi
