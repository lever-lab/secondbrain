"""Tier-3 DIY template: `snapshot_diff` adapter (stdlib only, Python 3.9+).

Use `snapshot_diff` when the upstream source is editable in place (for example,
JSON item snapshots) and you want to append immutable point-in-time revisions to
`01-memory/` only when an item's content hash actually changes.

Copy to `.runtime/adapters/my_snapshot.py` and test with:
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_snapshot --sample snapshot.json --json

Expected sample JSON:
  [{"id": "doc-1", "updated_at": "2026-12-28T11:00:00+08:00", "title": "Plan", "body": "Initial text"}]
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.platforms.common import ParseResult, iter_files, to_local
from lever_secondbrain.capture.writer import CaptureEntry, load_paths
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path


def _content_hash(title: str, body: str) -> str:
    return hashlib.sha256(f"{title}\n{body}".encode("utf-8")).hexdigest()[:12]


class ExampleSnapshotDiffAdapter:
    name = "example_snapshot_diff"
    description = "DIY example snapshot_diff adapter tracking content revisions by hash"
    default_source = "example-snapshot"
    source_kind = "snapshot_diff"
    suffixes = (".json",)

    def _state_path(self, repo_root: Path | None) -> Path:
        return load_paths(repo_root)["cursors"] / f"{self.name}-state.json"

    def load_snapshot_state(self, repo_root: Path | None = None) -> dict[str, str]:
        path = self._state_path(repo_root)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save_snapshot_updates(self, repo_root: Path | None, updates: dict[str, str]) -> None:
        if not updates:
            return
        state = self.load_snapshot_state(repo_root)
        state.update(updates)
        path = self._state_path(repo_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def parse_snapshot_diff(
        self,
        src: Path | str,
        *,
        source: str | None = None,
        machine_id: str | None = None,
        prev_state: dict[str, str] | None = None,
        use_cursor: bool = True,
        **_extra: Any,
    ) -> tuple[ParseResult, dict[str, str], int]:
        result = ParseResult()
        src_path = Path(src)
        src_label = source or self.default_source
        prior = dict(prev_state or {}) if use_cursor else {}
        pending_updates: dict[str, str] = {}
        skipped = 0

        for file in iter_files(src_path, self.suffixes):
            if is_protected_path(file):
                result.ignored_files += 1
                continue
            result.files_scanned += 1
            try:
                items = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                result.errors.append(f"{file.name}: invalid JSON ({exc})")
                continue
            if not isinstance(items, list):
                result.errors.append(f"{file.name}: expected a JSON list of item objects")
                continue

            for idx, item in enumerate(items, start=1):
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or f"{file.stem}-{idx}").strip()
                title = str(item.get("title") or "").strip()
                body = str(item.get("body") or "").strip()
                combined = f"# {title}\n\n{body}" if title else body
                if not combined.strip() or has_stop_marker(combined):
                    continue
                digest = _content_hash(title, body)
                if use_cursor and prior.get(item_id) == digest:
                    skipped += 1
                    continue
                ts = to_local(item.get("updated_at") or item.get("timestamp"))
                if ts is None:
                    result.errors.append(f"{file.name}[{idx}]: missing or invalid updated_at")
                    continue
                result.entries.append(
                    CaptureEntry(
                        timestamp=ts,
                        source=src_label,
                        role="note",
                        kind="note",
                        content=combined,
                        entry_id=f"snap-{item_id}-{digest}",
                        origin=f"item:{item_id}",
                        machine_id=machine_id,
                    )
                )
                pending_updates[item_id] = digest

        return result, pending_updates, skipped

    def parse_path(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> ParseResult:
        parsed, _, _ = self.parse_snapshot_diff(
            path, source=source, machine_id=machine_id, use_cursor=False
        )
        return parsed


ADAPTER = ExampleSnapshotDiffAdapter()
