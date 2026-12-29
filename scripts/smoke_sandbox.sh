#!/bin/bash
# Isolated sandbox smoke test for capture -> validate -> cursor -> query -> FTS5.
#
# Runs real or synthetic source data through the full ingestion and retrieval
# pipeline inside a disposable temporary vault without touching any live vault.
#
# Usage:
#   scripts/smoke_sandbox.sh --adapter NAME --src PATH [OPTIONS]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ADAPTER=""
SRC_PATH=""
TMP_PARENT="${TMPDIR:-/tmp}"
PATHS_LOCAL=""
SOURCE_LABEL=""
KEEP_SANDBOX=0
PYTHON_BIN="${PYTHON:-python3}"

usage() {
  cat <<'EOF'
Usage: scripts/smoke_sandbox.sh --adapter NAME --src PATH [OPTIONS]

Options:
  --adapter NAME      Registered capture adapter (e.g. agy, codex, dsh)
  --src PATH          Read-only source file or directory to test against
  --repo DIR          Code repository containing lever_secondbrain/ (default: script's repo)
  --tmp-parent DIR    Parent directory for disposable sandbox (default: $TMPDIR or /tmp)
  --paths-local FILE  Optional paths.local.toml to exercise localized vault layout
  --source LABEL      Optional --source label override
  --keep              Keep sandbox directory on exit for inspection
  --python BIN        Python interpreter (default: python3)
  -h, --help          Show this help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --adapter) ADAPTER="$2"; shift 2 ;;
    --src) SRC_PATH="$2"; shift 2 ;;
    --repo) REPO_DIR="$2"; shift 2 ;;
    --tmp-parent) TMP_PARENT="$2"; shift 2 ;;
    --paths-local) PATHS_LOCAL="$2"; shift 2 ;;
    --source) SOURCE_LABEL="$2"; shift 2 ;;
    --keep) KEEP_SANDBOX=1; shift ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "${ADAPTER}" ] || [ -z "${SRC_PATH}" ]; then
  echo "ERROR: --adapter and --src are required" >&2
  usage >&2
  exit 2
fi

if [ ! -e "${SRC_PATH}" ]; then
  echo "ERROR: source path not found: ${SRC_PATH}" >&2
  exit 2
fi

if [ ! -d "${TMP_PARENT}" ]; then
  echo "ERROR: tmp parent directory not found: ${TMP_PARENT}" >&2
  exit 2
fi

if [ -n "${PATHS_LOCAL}" ] && [ ! -f "${PATHS_LOCAL}" ]; then
  echo "ERROR: paths-local file not found: ${PATHS_LOCAL}" >&2
  exit 2
fi

REPO_DIR="$(cd "${REPO_DIR}" && pwd)"
TMP_PARENT="$(cd "${TMP_PARENT}" && pwd)"
SANDBOX="$(mktemp -d "${TMP_PARENT}/sb-smoke-XXXXXX")"

cleanup() {
  if [ "${KEEP_SANDBOX}" -eq 0 ] && [ -n "${SANDBOX:-}" ] && [ -d "${SANDBOX}" ]; then
    rm -rf "${SANDBOX}"
  fi
}
trap cleanup EXIT

mkdir -p "${SANDBOX}/lever_secondbrain" "${SANDBOX}/.runtime"
cp "${REPO_DIR}/lever_secondbrain/paths.toml" "${SANDBOX}/lever_secondbrain/paths.toml"
if [ -n "${PATHS_LOCAL}" ]; then
  cp "${PATHS_LOCAL}" "${SANDBOX}/.runtime/paths.local.toml"
fi

PYTHONPATH="${REPO_DIR}" "${PYTHON_BIN}" - \
  "${REPO_DIR}" "${SANDBOX}" "${ADAPTER}" "${SRC_PATH}" "${SOURCE_LABEL}" "${KEEP_SANDBOX}" <<'PY'
import json
import sqlite3
import sys
from pathlib import Path

from lever_secondbrain.capture.cli import run_adapter
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.query import reader
from lever_secondbrain.state import fts as F

repo_dir = Path(sys.argv[1]).resolve()
sandbox = Path(sys.argv[2]).resolve()
adapter = sys.argv[3]
src_path = Path(sys.argv[4]).expanduser().resolve()
source_label = sys.argv[5] or None
keep_sandbox = sys.argv[6] == "1"

# 1. Initial capture into isolated sandbox
first = run_adapter(adapter, src_path, sink="local", source=source_label, repo_root=sandbox, use_cursor=True)
if not first["ok"]:
    print(json.dumps({"stage": "initial_capture", "report": first}, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)

# 2. Second run must skip all files via incremental cursor
second = run_adapter(adapter, src_path, sink="local", source=source_label, repo_root=sandbox, use_cursor=True)
if not second["ok"] or second["files_scanned"] != 0 or second["written"] != 0:
    print(json.dumps({"stage": "cursor_skip", "report": second}, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)
if first["files_scanned"] > 0 and second["files_skipped"] < first["files_scanned"]:
    print(json.dumps({"stage": "cursor_skip_count", "first": first, "second": second}, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)

# 3. Full rescan (--no-cursor) must be strictly idempotent
rescan = run_adapter(adapter, src_path, sink="local", source=source_label, repo_root=sandbox, use_cursor=False)
if not rescan["ok"] or rescan["written"] != 0 or rescan["duplicates"] != rescan["parsed"]:
    print(json.dumps({"stage": "idempotent_rescan", "report": rescan}, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)

# 4. Validate sb-mem-v2 files and spot-check coordinate reads
memory_dir = load_paths(sandbox)["memory"]
validation = validate_memory_dir(memory_dir)
if not validation.ok:
    print(json.dumps({"stage": "validate_memory_dir", "errors": validation.errors}, ensure_ascii=False, indent=2), file=sys.stderr)
    sys.exit(1)

hits = [
    hit
    for md in sorted(memory_dir.rglob("*.md"))
    for hit in reader._parse_file(md, memory_dir)
] if memory_dir.is_dir() else []

coord_checks = 0
for sample in ([hits[0], hits[-1]] if len(hits) >= 2 else hits):
    fetched = reader.get_by_coordinate(sample.coordinate, repo_root=sandbox)
    if fetched is None or fetched.content.encode("utf-8") != sample.content.encode("utf-8"):
        print(f"ERROR: coordinate roundtrip mismatch for {sample.coordinate}", file=sys.stderr)
        sys.exit(1)
    coord_checks += 1

sessions = reader.list_sessions(repo_root=sandbox)

# 5. Index into sandbox FTS5 and verify stored entry count
fts_indexed = F.index_memory(repo_root=sandbox)
conn = sqlite3.connect(str(F.db_path(sandbox)))
try:
    fts_rows = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
finally:
    conn.close()

if fts_rows != len(hits):
    print(f"ERROR: FTS5 row count {fts_rows} != memory entry count {len(hits)}", file=sys.stderr)
    sys.exit(1)

summary = {
    "status": "SMOKE_OK",
    "adapter": adapter,
    "repo": str(repo_dir),
    "sandbox": str(sandbox),
    "kept": keep_sandbox,
    "files_scanned": first["files_scanned"],
    "written": first["written"],
    "cursor_skipped": second["files_skipped"],
    "rescan_duplicates": rescan["duplicates"],
    "validated_files": validation.files_checked,
    "validated_entries": validation.entries_checked,
    "sessions": len(sessions),
    "coord_checks": coord_checks,
    "fts_indexed": fts_indexed["entries_indexed"],
    "fts_rows": fts_rows,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
PY
