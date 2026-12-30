"""Unified capture entry: registry of built-in and local (.runtime/adapters) adapters."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import inspect
import os
import re
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.base import (
    DEFAULT_SOURCE_KIND,
    SOURCE_KINDS,
    SourceKind,
    normalize_source_kind,
)
from lever_secondbrain.capture.adapters.platforms.agy import AgyAdapter
from lever_secondbrain.capture.adapters.platforms.apple_notes import AppleNotesAdapter
from lever_secondbrain.capture.adapters.platforms.claude_code import ClaudeCodeAdapter
from lever_secondbrain.capture.adapters.platforms.codex import CodexAdapter
from lever_secondbrain.capture.adapters.platforms.common import DialogueAdapter, ParseResult, iter_files
from lever_secondbrain.capture.adapters.platforms.dsh import DshAdapter
from lever_secondbrain.capture.adapters.platforms.gemini import GeminiAdapter
from lever_secondbrain.capture.adapters.platforms.generic import GenericDialogueAdapter
from lever_secondbrain.capture.adapters.platforms.grok import GrokAdapter
from lever_secondbrain.capture.adapters.platforms.markdown_archive import MarkdownArchiveAdapter
from lever_secondbrain.capture.adapters.platforms.qwen import QwenAdapter
from lever_secondbrain.capture.adapters.platforms.sb_day1 import SbDay1Adapter
from lever_secondbrain.capture.adapters.platforms.workbuddy import WorkBuddyAdapter
from lever_secondbrain.capture.writer import CaptureEntry, load_paths
from lever_secondbrain.runtime.privacy import is_protected_path

LOCAL_ADAPTER_PREFIX = "local:"
LOCAL_ADAPTER_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
DEFAULT_LOCAL_SUFFIXES: tuple[str, ...] = (".jsonl", ".json", ".md", ".txt", ".csv")


def adapter_source_kind(adapter: Any) -> SourceKind:
    """Return validated source_kind for an adapter (dialogue adapters default to 'stream')."""
    return normalize_source_kind(getattr(adapter, "source_kind", DEFAULT_SOURCE_KIND))


def _register_adapter(adapter: Any) -> Any:
    kind = adapter_source_kind(adapter)
    if not hasattr(adapter, "source_kind"):
        setattr(adapter, "source_kind", kind)
    return adapter


ADAPTERS: dict[str, DialogueAdapter] = {
    a.name: _register_adapter(a)
    for a in (
        AgyAdapter(),
        AppleNotesAdapter(),
        ClaudeCodeAdapter(),
        CodexAdapter(),
        DshAdapter(),
        WorkBuddyAdapter(),
        QwenAdapter(),
        GrokAdapter(),
        GeminiAdapter(),
        SbDay1Adapter(),
        GenericDialogueAdapter(),
        MarkdownArchiveAdapter(),
    )
}


class _IterEntriesAdapterWrapper:
    """Bridge a minimal CaptureAdapter (iter_entries) into the full run_adapter/tick pipeline."""

    def __init__(self, inner: Any, slug: str) -> None:
        self._inner = inner
        self.name = str(getattr(inner, "name", None) or f"{LOCAL_ADAPTER_PREFIX}{slug}")
        self.description = str(getattr(inner, "description", None) or f"Local DIY adapter ({slug})")
        self.default_source = str(getattr(inner, "default_source", None) or slug)
        raw_suffixes = getattr(inner, "suffixes", None)
        if isinstance(raw_suffixes, (tuple, list)) and raw_suffixes:
            self.suffixes = tuple(str(s) for s in raw_suffixes)
        else:
            self.suffixes = DEFAULT_LOCAL_SUFFIXES
        self.source_kind: SourceKind = adapter_source_kind(inner)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)

    def parse_path(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> ParseResult:
        result = ParseResult()
        files = iter_files(path, self.suffixes)
        result.files_scanned = len(files) if files else (1 if path.exists() else 0)
        iter_fn = self._inner.iter_entries
        sig = inspect.signature(iter_fn)
        params = list(sig.parameters.values())
        positional_params = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        kw_names = {
            p.name
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }

        kwargs: dict[str, Any] = {}
        if source is not None and ("source" in kw_names or has_varkw):
            kwargs["source"] = source
        if machine_id is not None and ("machine_id" in kw_names or has_varkw):
            kwargs["machine_id"] = machine_id

        if positional_params or has_varargs:
            items = iter_fn(path, **kwargs)
        elif "path" in kw_names:
            kwargs["path"] = path
            items = iter_fn(**kwargs)
        else:
            items = iter_fn(**kwargs)

        for entry in items:
            if not isinstance(entry, CaptureEntry):
                result.errors.append(
                    f"{self.name}: iter_entries() must yield CaptureEntry, got {type(entry).__name__}"
                )
                continue
            updates: dict[str, Any] = {}
            if source is not None and entry.source != source:
                updates["source"] = source
            if machine_id is not None and not entry.machine_id:
                updates["machine_id"] = machine_id
            result.entries.append(dataclasses.replace(entry, **updates) if updates else entry)
        return result


def validate_local_adapter_slug(name: str) -> str:
    """Validate ``local:<slug>`` syntax and return the safe slug."""
    if not name.startswith(LOCAL_ADAPTER_PREFIX):
        raise ValueError(f"not a local adapter reference: {name!r}")
    slug = name[len(LOCAL_ADAPTER_PREFIX) :]
    if not LOCAL_ADAPTER_SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"invalid local adapter name {name!r}: slug must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,63}}$"
        )
    return slug


def resolve_local_adapter_path(name: str, repo_root: Path | None = None) -> Path:
    """Resolve ``local:<slug>`` strictly inside ``<runtime>/adapters/`` without symlink escape."""
    slug = validate_local_adapter_slug(name)
    adapters_dir = load_paths(repo_root)["runtime"] / "adapters"
    if not adapters_dir.is_dir():
        raise KeyError(f"local adapter {name!r} not found (directory missing: {adapters_dir})")

    resolved_dir = adapters_dir.resolve()
    candidate = adapters_dir / f"{slug}.py"

    # Check symlink/path containment BEFORE checking existence so broken out-of-tree
    # symlinks are always rejected as path escapes rather than missing adapters
    # (including Python 3.9 on Windows where Path.resolve() does not follow broken symlinks).
    if candidate.is_symlink():
        try:
            raw_link = Path(os.readlink(candidate))
            link_target = raw_link if raw_link.is_absolute() else (candidate.parent / raw_link)
            resolved_link = link_target.resolve()
        except OSError as exc:
            raise ValueError(f"local adapter {name!r} symlink cannot be resolved safely: {exc}") from exc
        try:
            resolved_link.relative_to(resolved_dir)
        except ValueError:
            raise ValueError(
                f"local adapter {name!r} escapes {adapters_dir}: symlink or path traversal denied"
            ) from None

    try:
        resolved_candidate = candidate.resolve()
    except OSError as exc:
        raise ValueError(f"local adapter {name!r} cannot be resolved safely: {exc}") from exc
    try:
        resolved_candidate.relative_to(resolved_dir)
    except ValueError:
        raise ValueError(
            f"local adapter {name!r} escapes {adapters_dir}: symlink or path traversal denied"
        ) from None

    if is_protected_path(candidate, adapters_dir):
        raise ValueError(f"local adapter {name!r} hits a protected path")

    if not candidate.exists() or not resolved_candidate.is_file():
        raise KeyError(f"local adapter {name!r} not found at {candidate}")
    if resolved_candidate.suffix != ".py":
        raise ValueError(f"local adapter {name!r} must resolve to a .py file")
    return resolved_candidate


def _extract_adapter_instance(module: Any, slug: str) -> Any:
    if hasattr(module, "ADAPTER") and getattr(module, "ADAPTER") is not None:
        return getattr(module, "ADAPTER")
    factory = getattr(module, "create_adapter", None)
    if callable(factory):
        return factory()
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if obj.__module__ != module.__name__:
            continue
        if callable(getattr(obj, "parse_path", None)) or callable(getattr(obj, "iter_entries", None)):
            try:
                return obj()
            except TypeError as exc:
                raise ValueError(
                    f"local:{slug}: class {obj.__name__} requires init args; export ADAPTER or create_adapter()"
                ) from exc
    raise ValueError(
        f"local:{slug}: module must export ADAPTER, create_adapter(), or a class implementing "
        "parse_path() or iter_entries()"
    )


def _normalize_loaded_adapter(obj: Any, slug: str) -> DialogueAdapter:
    kind = adapter_source_kind(obj)  # raises ValueError on invalid source_kind
    has_parse_path = callable(getattr(obj, "parse_path", None))
    has_iter_entries = callable(getattr(obj, "iter_entries", None))
    if not has_parse_path and not has_iter_entries:
        raise ValueError(
            f"local:{slug}: adapter object must implement parse_path() or iter_entries()"
        )
    if not has_parse_path and has_iter_entries:
        return _IterEntriesAdapterWrapper(obj, slug)  # type: ignore[return-value]

    if not getattr(obj, "name", None):
        setattr(obj, "name", f"{LOCAL_ADAPTER_PREFIX}{slug}")
    if not getattr(obj, "description", None):
        setattr(obj, "description", f"Local DIY adapter ({slug})")
    if not getattr(obj, "default_source", None):
        setattr(obj, "default_source", slug)
    if not getattr(obj, "suffixes", None):
        setattr(obj, "suffixes", DEFAULT_LOCAL_SUFFIXES)
    if not hasattr(obj, "source_kind"):
        setattr(obj, "source_kind", kind)
    return obj  # type: ignore[return-value]


def load_local_adapter(name: str, repo_root: Path | None = None) -> DialogueAdapter:
    """Dynamically load a validated local adapter from ``.runtime/adapters/<slug>.py``."""
    slug = validate_local_adapter_slug(name)
    script_path = resolve_local_adapter_path(name, repo_root=repo_root)
    digest = hashlib.sha256(str(script_path).encode("utf-8")).hexdigest()[:12]
    mod_name = f"_sb_local_adapter_{slug.replace('-', '_')}_{digest}"
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot create import spec for local adapter {name!r}: {script_path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        missing = str(getattr(exc, "name", "") or "")
        if missing == "engine" or missing.startswith("engine."):
            raise ValueError(
                f"failed to load local adapter {name!r}: legacy 'engine.*' import detected "
                f"({missing}); migrate imports from 'engine.*' to 'lever_secondbrain.*'"
            ) from exc
        raise ValueError(f"failed to load local adapter {name!r}: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"failed to load local adapter {name!r}: {exc}") from exc
    obj = _extract_adapter_instance(module, slug)
    return _normalize_loaded_adapter(obj, slug)


def get_adapter(name: str, repo_root: Path | None = None) -> DialogueAdapter:
    if isinstance(name, str) and name.startswith(LOCAL_ADAPTER_PREFIX):
        return load_local_adapter(name, repo_root=repo_root)
    try:
        return ADAPTERS[name]
    except KeyError:
        raise KeyError(
            f"unknown adapter {name!r}; available: {', '.join(ADAPTERS)} (or local:<name>)"
        ) from None


def list_adapters(repo_root: Path | None = None, *, include_local: bool = False) -> list[dict[str, str]]:
    items = [
        {
            "name": a.name,
            "default_source": a.default_source,
            "source_kind": adapter_source_kind(a),
            "description": a.description,
        }
        for a in ADAPTERS.values()
    ]
    if include_local:
        adapters_dir = load_paths(repo_root)["runtime"] / "adapters"
        if adapters_dir.is_dir():
            for path in sorted(adapters_dir.glob("*.py")):
                slug = path.stem
                if not LOCAL_ADAPTER_SLUG_RE.fullmatch(slug):
                    continue
                ref = f"{LOCAL_ADAPTER_PREFIX}{slug}"
                try:
                    loaded = load_local_adapter(ref, repo_root=repo_root)
                except (KeyError, ValueError):
                    continue
                items.append({
                    "name": ref,
                    "default_source": loaded.default_source,
                    "source_kind": adapter_source_kind(loaded),
                    "description": loaded.description,
                })
    return items


__all__ = [
    "ADAPTERS",
    "DEFAULT_SOURCE_KIND",
    "DialogueAdapter",
    "LOCAL_ADAPTER_PREFIX",
    "LOCAL_ADAPTER_SLUG_RE",
    "ParseResult",
    "SOURCE_KINDS",
    "SourceKind",
    "adapter_source_kind",
    "get_adapter",
    "list_adapters",
    "load_local_adapter",
    "resolve_local_adapter_path",
    "validate_local_adapter_slug",
]
