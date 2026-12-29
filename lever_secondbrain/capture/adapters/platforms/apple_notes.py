"""Apple Notes read-only snapshot-diff adapter (pure Python 3.9+ stdlib).

Supports two strictly read-only input modes:
  1. macOS live read-only mode when ``src`` is ``apple-notes://local``:
     queries ``Notes.app`` via read-only JXA (``osascript -l JavaScript``),
     never modifying Apple Notes and never touching ``NoteStore.sqlite``.
  2. Deterministic offline fixture mode when ``src`` is a ``.json`` file or
     directory containing ``.json`` files (list of note dicts or ``{"notes": [...]}``).

Non-disableable privacy and protected-zone guardrails always skip:
  - password-protected / locked notes
  - system trash folders (``Recently Deleted`` / ``\u6700\u8fd1\u5220\u9664``)
  - protected folders (personal/sealed/export/backup zones)
  - any note whose folder, title, raw body, plaintext, or attachment name
    contains ``ai-stop`` (case-insensitive) or ``\u7981\u6b62\u8bfb\u53d6``
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.base import SourceKind
from lever_secondbrain.capture.writer import CaptureEntry, load_paths
from lever_secondbrain.runtime.filelock import file_lock

from .common import ParseResult, clean_session, iter_files, read_json

APPLE_NOTES_LOCAL_URI = "apple-notes://local"
SNAPSHOT_CURSOR_FILENAME = "apple_notes_snapshots.json"
SNAPSHOT_LOCK_FILENAME = ".apple_notes_snapshots.lock"
SNAPSHOT_SCHEMA_VERSION = 2
DEFAULT_OSASCRIPT_TIMEOUT = 60.0

# Non-disableable trash & protected folder names (normalized lowercase).
SYSTEM_TRASH_FOLDERS: frozenset[str] = frozenset({
    "recently deleted",
    "\u6700\u8fd1\u5220\u9664",
})
PROTECTED_FOLDERS: frozenset[str] = frozenset({
    "\u6211\u7684\u8bb0\u5f55",
    "\u53d7\u4fdd\u62a4\u8d44\u6599",
    "\u5bc6\u5c01\u5e95\u7a3f",
    "\u65e7\u9605\u8bfb\u526f\u672c",
    "\u5bfc\u51fa",
    "\u5907\u4efd",
})
STOP_MARKER_ASCII = "ai-stop"
STOP_MARKER_CJK = "\u7981\u6b62\u8bfb\u53d6"
HARD_DENY_FOLDERS: frozenset[str] = SYSTEM_TRASH_FOLDERS | PROTECTED_FOLDERS | frozenset({
    STOP_MARKER_ASCII,
    STOP_MARKER_CJK,
})

_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section", "table", "tr", "ul",
})
_SKIP_TAGS = frozenset({"script", "style", "head", "noscript", "template"})
_MULTI_BLANK_RE = re.compile(r"\n{3,}")

# Strictly read-only JXA script for macOS Notes.app.
# Walks container() upward to build full folder paths ("Parent/Child/..."),
# skips smart/virtual/denied/excluded folders, bulk-fetches id/modificationDate/passwordProtected
# before reading note content, and verifies each note's own real container().
_JXA_READ_NOTES_SCRIPT = r"""
function run(argv) {
  var cfg = {};
  if (argv && argv.length > 0 && argv[0]) {
    try {
      cfg = JSON.parse(String(argv[0]));
    } catch (e) {
      cfg = {};
    }
  }
  var sinceCutoffMs = null;
  if (cfg.since_cutoff_iso) {
    var parsedMs = Date.parse(String(cfg.since_cutoff_iso));
    if (!isNaN(parsedMs)) {
      sinceCutoffMs = parsedMs;
    }
  }

  var denySegments = {
    "recently deleted": true,
    "\u6700\u8fd1\u5220\u9664": true,
    "\u6211\u7684\u8bb0\u5f55": true,
    "\u53d7\u4fdd\u62a4\u8d44\u6599": true,
    "\u5bc6\u5c01\u5e95\u7a3f": true,
    "\u65e7\u9605\u8bfb\u526f\u672c": true,
    "\u5bfc\u51fa": true,
    "\u5907\u4efd": true,
    "ai-stop": true,
    "\u7981\u6b62\u8bfb\u53d6": true
  };

  function normSeg(s) {
    return String(s || "").trim().toLowerCase();
  }

  function normPathList(list) {
    var out = [];
    if (!Array.isArray(list)) return out;
    for (var i = 0; i < list.length; i++) {
      var raw = String(list[i] || "");
      var rawSegs = raw.split(/[\/\\]+/);
      var cleaned = [];
      for (var j = 0; j < rawSegs.length; j++) {
        var seg = normSeg(rawSegs[j]);
        if (seg) cleaned.push(seg);
      }
      if (cleaned.length > 0) out.push(cleaned.join("/"));
    }
    return out;
  }

  var excludePatterns = normPathList(cfg.exclude_folders);
  var includePatterns = normPathList(cfg.include_folders);

  function pathMatchesAny(normPath, patterns) {
    for (var i = 0; i < patterns.length; i++) {
      var p = patterns[i];
      if (normPath === p || normPath.indexOf(p + "/") === 0) {
        return true;
      }
    }
    return false;
  }

  function isPathDenied(fullPath) {
    var rawSegs = String(fullPath || "").split(/[\/\\]+/);
    var segs = [];
    for (var i = 0; i < rawSegs.length; i++) {
      var seg = normSeg(rawSegs[i]);
      if (!seg) continue;
      if (
        denySegments[seg] ||
        seg.indexOf("ai-stop") !== -1 ||
        seg.indexOf("\u7981\u6b62\u8bfb\u53d6") !== -1
      ) {
        return true;
      }
      segs.push(seg);
    }
    if (segs.length === 0) return true;
    var normPath = segs.join("/");
    if (excludePatterns.length > 0 && pathMatchesAny(normPath, excludePatterns)) {
      return true;
    }
    if (includePatterns.length > 0 && !pathMatchesAny(normPath, includePatterns)) {
      return true;
    }
    return false;
  }

  var notesApp = Application("Notes");
  var accountIds = {};
  try {
    var accts = notesApp.accounts();
    for (var aIdx = 0; aIdx < accts.length; aIdx++) {
      try {
        var aid = String(accts[aIdx].id() || "");
        if (aid) accountIds[aid] = true;
      } catch (e) {}
    }
  } catch (e) {}

  var folderPathCache = {};
  function resolveFolderPath(startFolder) {
    if (!startFolder) return null;
    var startId = "";
    try { startId = String(startFolder.id() || ""); } catch (e) { return null; }
    if (!startId) return null;
    if (Object.prototype.hasOwnProperty.call(folderPathCache, startId)) {
      return folderPathCache[startId];
    }
    var parts = [];
    var visited = {};
    var cur = startFolder;
    var reachedAccount = false;
    for (var depth = 0; depth < 32 && cur; depth++) {
      var cid = "";
      try { cid = String(cur.id() || ""); } catch (e) { break; }
      if (!cid || visited[cid]) break;
      visited[cid] = true;
      if (accountIds[cid]) {
        reachedAccount = true;
        break;
      }
      try {
        if (ObjectSpecifier.classOf(cur) === "account") {
          reachedAccount = true;
          break;
        }
      } catch (e) {}
      var cname = "";
      try { cname = String(cur.name() || "").trim(); } catch (e) {
        folderPathCache[startId] = null;
        return null;
      }
      if (!cname) {
        folderPathCache[startId] = null;
        return null;
      }
      parts.unshift(cname);
      var parent = null;
      try {
        parent = cur.container();
      } catch (e) {
        folderPathCache[startId] = null;
        return null;
      }
      if (!parent) break;
      cur = parent;
    }
    var resolved = (reachedAccount && parts.length > 0) ? parts.join("/") : null;
    folderPathCache[startId] = resolved;
    return resolved;
  }

  var folders = notesApp.folders();
  var seen = {};
  var out = [];

  for (var i = 0; i < folders.length; i++) {
    var folder = folders[i];
    var folderPath = resolveFolderPath(folder);
    if (!folderPath || isPathDenied(folderPath)) {
      continue;
    }

    var noteIds = [];
    var modDates = [];
    var lockedFlags = [];
    try {
      noteIds = folder.notes.id();
      if (!Array.isArray(noteIds) || noteIds.length === 0) {
        continue;
      }
      modDates = folder.notes.modificationDate();
      lockedFlags = folder.notes.passwordProtected();
    } catch (e) {
      continue;
    }

    var candidateIndices = [];
    for (var j = 0; j < noteIds.length; j++) {
      var nid = String(noteIds[j] || "");
      if (!nid || seen[nid]) {
        continue;
      }
      var isLocked = (!Array.isArray(lockedFlags) || j >= lockedFlags.length) ? true : Boolean(lockedFlags[j]);
      if (isLocked) {
        continue;
      }
      var md = (Array.isArray(modDates) && j < modDates.length) ? modDates[j] : null;
      if (sinceCutoffMs !== null && md && typeof md.getTime === "function") {
        if (md.getTime() < sinceCutoffMs) {
          continue;
        }
      }
      candidateIndices.push(j);
    }
    if (candidateIndices.length === 0) {
      continue;
    }

    var folderNotes = [];
    try {
      folderNotes = folder.notes();
    } catch (e) {
      continue;
    }

    for (var cIdx = 0; cIdx < candidateIndices.length; cIdx++) {
      var idx = candidateIndices[cIdx];
      if (idx >= folderNotes.length) continue;
      var note = folderNotes[idx];
      var noteId = String(noteIds[idx] || "");
      var actualId = "";
      try { actualId = String(note.id() || ""); } catch (e) { continue; }
      if (!actualId || actualId !== noteId || seen[actualId]) {
        continue;
      }

      var lockedBefore = true;
      try {
        lockedBefore = Boolean(note.passwordProtected());
      } catch (e) {
        continue;
      }
      if (lockedBefore) {
        continue;
      }

      var realFolderPath = null;
      try {
        realFolderPath = resolveFolderPath(note.container());
      } catch (e) {
        realFolderPath = null;
      }
      if (!realFolderPath || isPathDenied(realFolderPath)) {
        continue;
      }
      seen[actualId] = true;

      var modifiedIso = null;
      var mdObj = (Array.isArray(modDates) && idx < modDates.length) ? modDates[idx] : null;
      try {
        if (mdObj && typeof mdObj.toISOString === "function") {
          modifiedIso = mdObj.toISOString();
        }
      } catch (e) {}
      var createdIso = null;
      var cdObj = null;
      try {
        cdObj = note.creationDate();
        if (cdObj && typeof cdObj.toISOString === "function") {
          createdIso = cdObj.toISOString();
        }
      } catch (e) {}
      if (sinceCutoffMs !== null && !mdObj && cdObj && typeof cdObj.getTime === "function") {
        if (cdObj.getTime() < sinceCutoffMs) {
          continue;
        }
      }

      var title = "";
      try { title = String(note.name() || ""); } catch (e) {}
      var plaintext = "";
      try { plaintext = String(note.plaintext() || ""); } catch (e) {}
      var body = "";
      try { body = String(note.body() || ""); } catch (e) {}

      var attachments = [];
      try {
        var atts = note.attachments();
        for (var k = 0; k < atts.length; k++) {
          var a = atts[k];
          var aname = "";
          try { aname = String(a.name() || ""); } catch (e) {}
          attachments.push({"name": aname || "attachment"});
        }
      } catch (e) {}

      var lockedAfter = true;
      try {
        lockedAfter = Boolean(note.passwordProtected());
      } catch (e) {
        continue;
      }
      if (lockedAfter) {
        continue;
      }

      out.push({
        "id": actualId,
        "title": title,
        "folder": realFolderPath,
        "plaintext": plaintext,
        "body": body,
        "created_at": createdIso,
        "modified_at": modifiedIso,
        "password_protected": Boolean(lockedAfter),
        "attachments": attachments
      });
    }
  }
  return JSON.stringify(out);
}
""".strip()


def is_apple_notes_local_uri(src: Path | str) -> bool:
    """Return True if ``src`` represents the virtual ``apple-notes://local`` source."""
    text = str(src).strip().replace("\\", "/").lower()
    # pathlib.Path("apple-notes://local") collapses '//' to '/' (or '\' on Windows).
    return text in (APPLE_NOTES_LOCAL_URI, "apple-notes:/local")


def canonical_apple_notes_uri(src: Path | str) -> str:
    if is_apple_notes_local_uri(src):
        return APPLE_NOTES_LOCAL_URI
    return str(src)


class _NotesHTMLStripper(HTMLParser):
    """Pure-stdlib HTML-to-clean-text converter for Apple Notes HTML bodies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "br":
            self._parts.append("\n")
        elif t == "li":
            self._ensure_newline()
            self._parts.append("- ")
        elif t in ("td", "th"):
            if self._parts and not self._parts[-1].endswith(("\n", "\t", " ")):
                self._parts.append(" | ")
        elif t in _BLOCK_TAGS:
            self._ensure_newline()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in _BLOCK_TAGS:
            self._ensure_newline()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        self._parts.append(data)

    def _ensure_newline(self) -> None:
        if self._parts and not self._parts[-1].endswith("\n"):
            self._parts.append("\n")

    def get_text(self) -> str:
        return "".join(self._parts)


def _sanitize_utf8_text(text: str) -> str:
    """Replace lone surrogates so downstream UTF-8 encoding and hashing never fail."""
    if not text:
        return ""
    return text.encode("utf-8", errors="replace").decode("utf-8")


def html_to_clean_text(raw_html: str) -> str:
    """Convert Apple Notes HTML body to clean normalized plaintext."""
    if not raw_html:
        return ""
    parser = _NotesHTMLStripper()
    parser.feed(_sanitize_utf8_text(raw_html))
    parser.close()
    text = html.unescape(parser.get_text())
    return normalize_note_text(text)


def normalize_note_text(text: str) -> str:
    """Normalize line endings, surrogates, U+FFFC, non-breaking spaces, and extra blank lines."""
    if not text:
        return ""
    cleaned = _sanitize_utf8_text(text)
    cleaned = cleaned.replace("\ufffc", "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [line.rstrip() for line in cleaned.split("\n")]
    joined = "\n".join(lines).strip()
    return _MULTI_BLANK_RE.sub("\n\n", joined)


def _split_folder_segments(folder: str) -> tuple[str, ...]:
    if not folder:
        return ()
    cleaned = _sanitize_utf8_text(folder)
    return tuple(seg.strip().casefold() for seg in re.split(r"[/\\]+", cleaned) if seg.strip())


def _normalize_folder_name(folder: str) -> str:
    return "/".join(_split_folder_segments(folder))


def _normalize_folder_set(folders: list[str] | tuple[str, ...] | set[str] | None) -> set[str]:
    if not folders:
        return set()
    out: set[str] = set()
    for item in folders:
        if isinstance(item, str):
            norm = _normalize_folder_name(item)
            if norm:
                out.add(norm)
    return out


def _folder_matches_any(norm_folder: str, patterns: set[str]) -> bool:
    if not norm_folder or not patterns:
        return False
    for pattern in patterns:
        if norm_folder == pattern or norm_folder.startswith(pattern + "/"):
            return True
    return False


def _is_hard_denied_folder(folder: str) -> bool:
    segs = _split_folder_segments(folder)
    if not segs:
        return False
    for seg in segs:
        if seg in HARD_DENY_FOLDERS or STOP_MARKER_ASCII in seg or STOP_MARKER_CJK in seg:
            return True
    return False


def _has_stop_marker(*texts: str) -> bool:
    for text in texts:
        if not text:
            continue
        if STOP_MARKER_ASCII in text.casefold() or STOP_MARKER_CJK in text:
            return True
    return False


def _is_password_protected(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return False


def _format_attachments(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    labels: list[str] = []
    for item in raw:
        if isinstance(item, str):
            label = " ".join(item.split())
            if label:
                labels.append(label)
        elif isinstance(item, dict):
            val = (
                item.get("name")
                or item.get("filename")
                or item.get("title")
                or item.get("type")
                or item.get("mime_type")
                or ""
            )
            label = " ".join(str(val).split())
            if label:
                labels.append(label)
            else:
                labels.append("attachment")
    return labels


def _parse_aware_timestamp(value: Any) -> dt.datetime | None:
    """Parse ISO string or epoch seconds/ms into a timezone-aware local datetime."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        seconds = value / 1000.0 if abs(value) > 1e11 else float(value)
        try:
            return dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc).astimezone().replace(microsecond=0)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    parsed = parsed.astimezone()
    return parsed.replace(microsecond=0)


def _to_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.astimezone().astimezone(dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _note_id_hash(note_id: str) -> str:
    return hashlib.sha256(note_id.encode("utf-8", errors="replace")).hexdigest()


def _content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def deterministic_entry_id(note_id: str, content_hash: str) -> str:
    return f"apple-notes-{_note_id_hash(note_id)[:12]}-{content_hash[:12]}"


def snapshot_namespace_key(source: str | None, src: Path | str) -> str:
    """Build a stable per-source namespace key for Apple Notes snapshot state."""
    src_label = (source or "apple-notes").strip() or "apple-notes"
    if is_apple_notes_local_uri(src):
        src_canon = APPLE_NOTES_LOCAL_URI
    else:
        try:
            src_canon = str(Path(src).expanduser().resolve())
        except OSError:
            src_canon = str(src)
    return f"{src_label}::{src_canon}"


def _filter_signature(
    exclude_folders: list[str] | None,
    include_folders: list[str] | None,
    since_days: int | float | None,
) -> str:
    payload = {
        "exclude": sorted(_normalize_folder_set(exclude_folders)),
        "include": sorted(_normalize_folder_set(include_folders)),
        "since_days": float(since_days) if since_days is not None else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def snapshot_cursor_path(repo_root: Path | None = None) -> Path:
    return load_paths(repo_root)["cursors"] / SNAPSHOT_CURSOR_FILENAME


def _empty_snapshot_state() -> dict[str, Any]:
    return {"version": SNAPSHOT_SCHEMA_VERSION, "sources": {}}


def _clean_bucket(raw_bucket: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_bucket, dict):
        return {"notes": {}, "files": {}}
    notes = raw_bucket.get("notes") if isinstance(raw_bucket.get("notes"), dict) else {}
    files = raw_bucket.get("files") if isinstance(raw_bucket.get("files"), dict) else {}
    return {
        "notes": {str(k): dict(v) for k, v in notes.items() if isinstance(v, dict)},
        "files": {str(k): dict(v) for k, v in files.items() if isinstance(v, dict)},
    }


def load_snapshot_state(repo_root: Path | None = None) -> dict[str, Any]:
    """Load persisted Apple Notes snapshot state; recover cleanly if missing or corrupt.

    Backward-compatible with v1 flat ``{"version": 1, "notes": ..., "files": ...}``
    files by preserving them under ``legacy`` until each namespace writes its own bucket.
    """
    path = snapshot_cursor_path(repo_root)
    if not path.is_file():
        return _empty_snapshot_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(
            f"WARNING: cannot read apple_notes snapshots {path} ({exc}); recovering empty state",
            file=sys.stderr,
        )
        return _empty_snapshot_state()
    if not isinstance(raw, dict):
        return _empty_snapshot_state()
    version = raw.get("version")
    if version == 1:
        return {
            "version": SNAPSHOT_SCHEMA_VERSION,
            "sources": {},
            "legacy": _clean_bucket(raw),
        }
    if version != SNAPSHOT_SCHEMA_VERSION:
        return _empty_snapshot_state()
    raw_sources = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    sources = {str(k): _clean_bucket(v) for k, v in raw_sources.items() if isinstance(v, dict)}
    state: dict[str, Any] = {"version": SNAPSHOT_SCHEMA_VERSION, "sources": sources}
    if isinstance(raw.get("legacy"), dict):
        state["legacy"] = _clean_bucket(raw["legacy"])
    return state


def save_snapshot_updates(
    repo_root: Path | None,
    updates: dict[str, Any],
) -> Path:
    """Atomically merge and write namespaced snapshot state under an exclusive file lock."""
    cursors_dir = load_paths(repo_root)["cursors"]
    cursors_dir.mkdir(parents=True, exist_ok=True)
    target = cursors_dir / SNAPSHOT_CURSOR_FILENAME
    lock_path = cursors_dir / SNAPSHOT_LOCK_FILENAME

    with file_lock(lock_path):
        current = load_snapshot_state(repo_root)
        if isinstance(updates, dict):
            sources = current.setdefault("sources", {})
            if isinstance(updates.get("sources"), dict):
                for ns_key, ns_val in updates["sources"].items():
                    if not isinstance(ns_val, dict):
                        continue
                    bucket = sources.setdefault(str(ns_key), {"notes": {}, "files": {}})
                    if isinstance(ns_val.get("notes"), dict):
                        bucket["notes"].update(ns_val["notes"])
                    if isinstance(ns_val.get("files"), dict):
                        bucket["files"].update(ns_val["files"])
            else:
                ns_key = str(updates.get("namespace") or "default")
                bucket = sources.setdefault(ns_key, {"notes": {}, "files": {}})
                if isinstance(updates.get("notes"), dict):
                    bucket["notes"].update(updates["notes"])
                if isinstance(updates.get("files"), dict):
                    bucket["files"].update(updates["files"])

        fd, tmp_name = tempfile.mkstemp(
            dir=str(cursors_dir),
            prefix=f".{SNAPSHOT_CURSOR_FILENAME}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(current, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
        except BaseException:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
    return target


def _fetch_live_notes_via_osascript(
    timeout: float = DEFAULT_OSASCRIPT_TIMEOUT,
    *,
    since_cutoff_iso: str | None = None,
    exclude_folders: list[str] | None = None,
    include_folders: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Invoke read-only JXA osascript against macOS Notes.app with filter pushdown."""
    jxa_cfg = {
        "since_cutoff_iso": since_cutoff_iso,
        "exclude_folders": sorted(_normalize_folder_set(exclude_folders)),
        "include_folders": sorted(_normalize_folder_set(include_folders)),
    }
    try:
        proc = subprocess.run(
            [
                "osascript",
                "-l",
                "JavaScript",
                "-e",
                _JXA_READ_NOTES_SCRIPT,
                json.dumps(jxa_cfg, ensure_ascii=True),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return [], ["apple_notes: osascript not available on this platform"]
    except subprocess.TimeoutExpired:
        return [], [f"apple_notes: osascript timed out after {timeout:g}s"]
    except OSError as exc:
        return [], [f"apple_notes: failed to launch osascript ({exc})"]

    if proc.returncode != 0:
        err_text = " ".join((proc.stderr or "").split())
        lower = err_text.lower()
        if "-1743" in err_text or "not authorized to send apple events" in lower:
            return [], [
                "apple_notes: macOS Automation permission denied (-1743); "
                "grant Notes access in System Settings -> Privacy & Security -> Automation"
            ]
        snippet = err_text[:200] if err_text else "unknown error"
        return [], [f"apple_notes: osascript failed (exit {proc.returncode}): {snippet}"]

    raw_stdout = (proc.stdout or "").strip()
    if not raw_stdout:
        return [], ["apple_notes: osascript returned empty output (expected JSON list)"]
    try:
        data = json.loads(raw_stdout)
    except json.JSONDecodeError as exc:
        return [], [f"apple_notes: invalid JSON from osascript ({exc.msg})"]
    if not isinstance(data, list):
        return [], ["apple_notes: osascript output must be a JSON list"]
    return [row for row in data if isinstance(row, dict)], []


def _extract_fixture_notes(data: Any, filename: str, errors: list[str]) -> list[dict[str, Any]]:
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict) and isinstance(data.get("notes"), list):
        raw_list = data["notes"]
    else:
        errors.append(f"{filename}: expected JSON array of notes or object with 'notes' list")
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_list, start=1):
        if not isinstance(item, dict):
            errors.append(f"{filename}[{idx}]: note entry must be a JSON object")
            continue
        out.append(item)
    return out


def _compose_note_content(title: str, plaintext: str, body_html: str, attachment_labels: list[str]) -> str:
    clean_title = normalize_note_text(title)
    if plaintext and plaintext.strip():
        clean_body = normalize_note_text(plaintext)
    elif body_html and body_html.strip():
        clean_body = html_to_clean_text(body_html)
    else:
        clean_body = ""

    parts: list[str] = []
    if clean_title and clean_body:
        first_line = clean_body.splitlines()[0].strip() if clean_body.splitlines() else ""
        if first_line == clean_title:
            parts.append(clean_body)
        else:
            parts.append(f"{clean_title}\n\n{clean_body}")
    elif clean_body:
        parts.append(clean_body)
    elif clean_title:
        parts.append(clean_title)

    if attachment_labels:
        placeholder = f"[attachments: {', '.join(attachment_labels)}]"
        parts.append(placeholder)

    return normalize_note_text("\n\n".join(parts))


class AppleNotesAdapter:
    name = "apple_notes"
    description = "Apple Notes read-only snapshot-diff sync (macOS osascript or JSON fixture)"
    default_source = "apple-notes"
    suffixes = (".json",)
    source_kind: SourceKind = "snapshot_diff"

    def is_virtual_source(self, src: Path | str) -> bool:
        return is_apple_notes_local_uri(src)

    def canonical_virtual_source(self, src: Path | str) -> str:
        return canonical_apple_notes_uri(src)

    def load_snapshot_state(self, repo_root: Path | None = None) -> dict[str, Any]:
        return load_snapshot_state(repo_root)

    def save_snapshot_updates(self, repo_root: Path | None, updates: dict[str, Any]) -> Path:
        return save_snapshot_updates(repo_root, updates)

    def parse_snapshot_diff(
        self,
        src: Path | str,
        *,
        source: str | None = None,
        machine_id: str | None = None,
        exclude_folders: list[str] | None = None,
        include_folders: list[str] | None = None,
        since_days: int | float | None = None,
        prev_state: dict[str, Any] | None = None,
        use_cursor: bool = True,
        now: dt.datetime | None = None,
        osascript_timeout: float | None = None,
        snapshot_key: str | None = None,
    ) -> tuple[ParseResult, dict[str, Any], int]:
        """Parse Apple Notes from macOS Notes.app or JSON fixture with snapshot-diff dedup.

        Returns ``(parse_result, pending_snapshot_updates, files_skipped)``.
        Does NOT touch disk for cursor updates; the caller commits only after
        successful write + validation when ``use_cursor and not dry_run``.
        """
        result = ParseResult()
        source_label = source or self.default_source
        exclude_set = _normalize_folder_set(exclude_folders)
        include_set = _normalize_folder_set(include_folders)
        now_utc = _to_utc(now) if now is not None else dt.datetime.now(dt.timezone.utc)
        cutoff_utc: dt.datetime | None = None
        if since_days is not None:
            if (
                isinstance(since_days, bool)
                or not isinstance(since_days, (int, float))
                or not math.isfinite(since_days)
                or since_days <= 0
            ):
                raise ValueError("since_days must be a positive finite number")
            cutoff_utc = now_utc - dt.timedelta(days=float(since_days))

        eff_timeout = DEFAULT_OSASCRIPT_TIMEOUT
        if osascript_timeout is not None:
            if (
                isinstance(osascript_timeout, bool)
                or not isinstance(osascript_timeout, (int, float))
                or not math.isfinite(osascript_timeout)
                or osascript_timeout <= 0
            ):
                raise ValueError("osascript_timeout must be a positive finite number")
            eff_timeout = float(osascript_timeout)

        ns_key = (snapshot_key or "").strip() or snapshot_namespace_key(source_label, src)
        prev_notes: dict[str, Any] = {}
        prev_files: dict[str, Any] = {}
        if use_cursor and isinstance(prev_state, dict):
            sources_map = prev_state.get("sources")
            if isinstance(sources_map, dict) and isinstance(sources_map.get(ns_key), dict):
                bucket = sources_map[ns_key]
                prev_notes = bucket.get("notes", {}) if isinstance(bucket.get("notes"), dict) else {}
                prev_files = bucket.get("files", {}) if isinstance(bucket.get("files"), dict) else {}
            elif isinstance(prev_state.get("legacy"), dict):
                legacy = prev_state["legacy"]
                prev_notes = legacy.get("notes", {}) if isinstance(legacy.get("notes"), dict) else {}
                prev_files = legacy.get("files", {}) if isinstance(legacy.get("files"), dict) else {}
            elif isinstance(prev_state.get("notes"), dict) or isinstance(prev_state.get("files"), dict):
                prev_notes = prev_state.get("notes", {}) if isinstance(prev_state.get("notes"), dict) else {}
                prev_files = prev_state.get("files", {}) if isinstance(prev_state.get("files"), dict) else {}
        pending_notes: dict[str, dict[str, Any]] = {}
        pending_files: dict[str, dict[str, Any]] = {}
        files_skipped = 0
        raw_notes: list[dict[str, Any]] = []

        if self.is_virtual_source(src):
            result.files_scanned = 1
            cutoff_iso = cutoff_utc.isoformat(timespec="seconds").replace("+00:00", "Z") if cutoff_utc else None
            live_notes, live_errors = _fetch_live_notes_via_osascript(
                timeout=eff_timeout,
                since_cutoff_iso=cutoff_iso,
                exclude_folders=exclude_folders,
                include_folders=include_folders,
            )
            result.errors.extend(live_errors)
            raw_notes.extend(live_notes)
        else:
            src_path = Path(src)
            filter_sig = _filter_signature(exclude_folders, include_folders, since_days)
            for file in iter_files(src_path, self.suffixes):
                try:
                    file_bytes = file.read_bytes()
                except OSError as exc:
                    result.errors.append(f"{file.name}: cannot read ({exc})")
                    continue
                file_hash = hashlib.sha256(file_bytes).hexdigest()
                file_key = str(file.expanduser().resolve())
                if use_cursor:
                    prev_file = prev_files.get(file_key)
                    if (
                        isinstance(prev_file, dict)
                        and prev_file.get("sha256") == file_hash
                        and prev_file.get("filter_key") == filter_sig
                    ):
                        files_skipped += 1
                        continue
                result.files_scanned += 1
                data = read_json(file, result.errors)
                if data is None:
                    continue
                before_errs = len(result.errors)
                notes_in_file = _extract_fixture_notes(data, file.name, result.errors)
                raw_notes.extend(notes_in_file)
                if len(result.errors) == before_errs:
                    pending_files[file_key] = {
                        "sha256": file_hash,
                        "filter_key": filter_sig,
                        "updated_at": now_utc.isoformat(timespec="seconds"),
                    }

        seen_in_run: set[str] = set()
        for idx, note in enumerate(raw_notes, start=1):
            # 1. Non-disableable privacy guardrail: password-protected notes.
            if _is_password_protected(note.get("password_protected")):
                continue

            folder_raw = _sanitize_utf8_text(str(note.get("folder") or ""))
            # 2. Non-disableable trash & protected folder guardrails (any path segment).
            if _is_hard_denied_folder(folder_raw):
                continue

            title_raw = _sanitize_utf8_text(str(note.get("title") or ""))
            plaintext_raw = _sanitize_utf8_text(str(note.get("plaintext") or ""))
            body_raw = _sanitize_utf8_text(str(note.get("body") or ""))
            att_labels = [_sanitize_utf8_text(lbl) for lbl in _format_attachments(note.get("attachments"))]

            # 3. Non-disableable stop-marker guardrail (raw + attachments before cleaning).
            if _has_stop_marker(folder_raw, title_raw, plaintext_raw, body_raw, *att_labels):
                continue

            # 4. Whitelist (optional) and blacklist (always subtracted), enforcing parent-prefix matching.
            norm_folder = _normalize_folder_name(folder_raw)
            if include_set and not _folder_matches_any(norm_folder, include_set):
                continue
            if exclude_set and _folder_matches_any(norm_folder, exclude_set):
                continue

            # 5. Timestamp parsing & optional since_days filter.
            ts = _parse_aware_timestamp(note.get("modified_at")) or _parse_aware_timestamp(note.get("created_at"))
            if ts is None:
                result.errors.append(f"apple_notes: note[{idx}] missing or invalid modified_at/created_at")
                continue
            if cutoff_utc is not None and _to_utc(ts) < cutoff_utc:
                continue

            # 6. Clean content & post-cleaning stop-marker check.
            normalized_content = _compose_note_content(title_raw, plaintext_raw, body_raw, att_labels)
            if not normalized_content:
                continue
            if _has_stop_marker(normalized_content):
                continue

            raw_note_id = _sanitize_utf8_text(str(note.get("id") or "")).strip()
            if not raw_note_id:
                result.errors.append(f"apple_notes: note[{idx}] missing required id")
                continue

            id_hash = _note_id_hash(raw_note_id)
            content_hash = _content_sha256(normalized_content)
            dedup_key = f"{id_hash}:{content_hash}"
            if dedup_key in seen_in_run:
                continue
            seen_in_run.add(dedup_key)

            # 7. Snapshot-diff comparison (when cursor is enabled).
            if use_cursor:
                prev_snap = prev_notes.get(id_hash)
                if isinstance(prev_snap, dict) and prev_snap.get("content_hash") == content_hash:
                    continue

            entry_id = deterministic_entry_id(raw_note_id, content_hash)
            session_label = clean_session(folder_raw) or "Notes"
            result.entries.append(
                CaptureEntry(
                    timestamp=ts,
                    source=source_label,
                    role="note",
                    content=normalized_content,
                    kind="note",
                    entry_id=entry_id,
                    session=session_label,
                    machine_id=machine_id,
                )
            )
            pending_notes[id_hash] = {
                "content_hash": content_hash,
                "modified_at": ts.isoformat(timespec="seconds"),
                "entry_id": entry_id,
                "updated_at": now_utc.isoformat(timespec="seconds"),
            }

        pending_updates: dict[str, Any] = {}
        if pending_notes or pending_files:
            pending_updates["namespace"] = ns_key
        if pending_notes:
            pending_updates["notes"] = pending_notes
        if pending_files:
            pending_updates["files"] = pending_files
        return result, pending_updates, files_skipped

    def fetch_live_notes(
        self,
        src: Path | str,
        *,
        source: str | None = None,
        exclude_folders: list[str] | None = None,
        include_folders: list[str] | None = None,
        since_days: int | float | None = None,
        now: dt.datetime | None = None,
        osascript_timeout: float | None = None,
    ) -> tuple[list[dict[str, Any]], list[str], int]:
        """Fetch current privacy-filtered Apple Notes for 1-to-1 live-notes mirroring.

        Reuses all non-disableable privacy guardrails (locked notes, system trash,
        protected folders, pre- and post-clean `ai-stop` / do-not-read markers).
        Returns ``(notes, errors, files_scanned)``.
        """
        source_label = source or self.default_source
        exclude_set = _normalize_folder_set(exclude_folders)
        include_set = _normalize_folder_set(include_folders)
        now_utc = _to_utc(now) if now is not None else dt.datetime.now(dt.timezone.utc)
        cutoff_utc: dt.datetime | None = None
        if since_days is not None:
            if (
                isinstance(since_days, bool)
                or not isinstance(since_days, (int, float))
                or not math.isfinite(since_days)
                or since_days <= 0
            ):
                raise ValueError("since_days must be a positive finite number")
            cutoff_utc = now_utc - dt.timedelta(days=float(since_days))

        eff_timeout = DEFAULT_OSASCRIPT_TIMEOUT
        if osascript_timeout is not None:
            if (
                isinstance(osascript_timeout, bool)
                or not isinstance(osascript_timeout, (int, float))
                or not math.isfinite(osascript_timeout)
                or osascript_timeout <= 0
            ):
                raise ValueError("osascript_timeout must be a positive finite number")
            eff_timeout = float(osascript_timeout)

        errors: list[str] = []
        raw_notes: list[dict[str, Any]] = []
        files_scanned = 0

        if self.is_virtual_source(src):
            files_scanned = 1
            cutoff_iso = cutoff_utc.isoformat(timespec="seconds").replace("+00:00", "Z") if cutoff_utc else None
            live_rows, live_errors = _fetch_live_notes_via_osascript(
                timeout=eff_timeout,
                since_cutoff_iso=cutoff_iso,
                exclude_folders=exclude_folders,
                include_folders=include_folders,
            )
            errors.extend(live_errors)
            raw_notes.extend(live_rows)
        else:
            src_path = Path(src)
            for file in iter_files(src_path, self.suffixes):
                files_scanned += 1
                data = read_json(file, errors)
                if data is None:
                    continue
                raw_notes.extend(_extract_fixture_notes(data, file.name, errors))

        by_id_hash: dict[str, dict[str, Any]] = {}
        order: list[str] = []

        for idx, note in enumerate(raw_notes, start=1):
            # 1. Non-disableable privacy guardrail: password-protected notes.
            if _is_password_protected(note.get("password_protected")):
                continue

            folder_raw = _sanitize_utf8_text(str(note.get("folder") or ""))
            # 2. Non-disableable trash & protected folder guardrails (any path segment).
            if _is_hard_denied_folder(folder_raw):
                continue

            title_raw = _sanitize_utf8_text(str(note.get("title") or ""))
            plaintext_raw = _sanitize_utf8_text(str(note.get("plaintext") or ""))
            body_raw = _sanitize_utf8_text(str(note.get("body") or ""))
            att_labels = [_sanitize_utf8_text(lbl) for lbl in _format_attachments(note.get("attachments"))]

            # 3. Non-disableable stop-marker guardrail (raw + attachments before cleaning).
            if _has_stop_marker(folder_raw, title_raw, plaintext_raw, body_raw, *att_labels):
                continue

            # 4. Whitelist (optional) and blacklist (always subtracted), enforcing parent-prefix matching.
            norm_folder = _normalize_folder_name(folder_raw)
            if include_set and not _folder_matches_any(norm_folder, include_set):
                continue
            if exclude_set and _folder_matches_any(norm_folder, exclude_set):
                continue

            # 5. Timestamp parsing & optional since_days filter (preserving created_at with fallback).
            modified_ts = _parse_aware_timestamp(note.get("modified_at"))
            created_ts = _parse_aware_timestamp(note.get("created_at"))
            effective_ts = modified_ts or created_ts
            if effective_ts is None:
                errors.append(f"apple_notes: note[{idx}] missing or invalid modified_at/created_at")
                continue
            if cutoff_utc is not None and _to_utc(effective_ts) < cutoff_utc:
                continue

            # 6. Clean content & post-cleaning stop-marker check.
            normalized_content = _compose_note_content(title_raw, plaintext_raw, body_raw, att_labels)
            if not normalized_content:
                continue
            if _has_stop_marker(normalized_content):
                continue

            raw_note_id = _sanitize_utf8_text(str(note.get("id") or "")).strip()
            if not raw_note_id:
                errors.append(f"apple_notes: note[{idx}] missing required id")
                continue

            id_hash = _note_id_hash(raw_note_id)[:16]
            content_hash = _content_sha256(normalized_content)
            clean_title = normalize_note_text(title_raw)
            if not clean_title:
                clean_title = normalized_content.splitlines()[0].strip()[:120] or id_hash
            clean_folder = " ".join(folder_raw.splitlines()).strip() or "Notes"
            modified_iso = (modified_ts or effective_ts).isoformat(timespec="seconds")
            created_iso = (created_ts or modified_ts or effective_ts).isoformat(timespec="seconds")

            if id_hash not in by_id_hash:
                order.append(id_hash)
            by_id_hash[id_hash] = {
                "source": source_label,
                "note_id_hash": id_hash,
                "folder": clean_folder,
                "title": clean_title,
                "content": normalized_content,
                "content_sha256": content_hash,
                "created_at": created_iso,
                "modified_at": modified_iso,
            }

        return [by_id_hash[key] for key in order], errors, files_scanned

    def parse_path(
        self,
        path: Path | str,
        *,
        source: str | None = None,
        machine_id: str | None = None,
        exclude_folders: list[str] | None = None,
        include_folders: list[str] | None = None,
        since_days: int | float | None = None,
        now: dt.datetime | None = None,
    ) -> ParseResult:
        parsed, _, _ = self.parse_snapshot_diff(
            path,
            source=source,
            machine_id=machine_id,
            exclude_folders=exclude_folders,
            include_folders=include_folders,
            since_days=since_days,
            prev_state=None,
            use_cursor=False,
            now=now,
        )
        return parsed
