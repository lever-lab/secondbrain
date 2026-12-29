"""Logical URI parser and mount resolver (stdlib only, Python 3.9+).

Plain-text entries store portable logical pointers such as
``media://local/2026/12/a1b2c3d4.png`` or ``asset://library/research/report.md``
instead of hardcoded machine paths. Each machine maps mount names locally inside
gitignored ``.runtime/*_mounts.toml`` files.

The shared security helpers (``parse_scheme_uri``, ``load_mounts``,
``resolve_local_root``, ``ensure_within_mount``, ``resolve_scheme_uri``) enforce
strict path-traversal and symlink-escape protection for both ``media://`` and
``asset://`` URIs while keeping every ``media://`` entry point backward
compatible.
"""

from __future__ import annotations

import os
import re
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.runtime.paths import memory_dir, repo_root_of
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path
from lever_secondbrain.runtime.toml_compat import load_toml_file

MEDIA_SCHEME = "media://"
MOUNTS_REL = Path(".runtime") / "media_mounts.toml"
MOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VALID_TYPES = frozenset({"local_dir", "url_template"})
VALID_MODES = frozenset({"readonly", "managed"})
_UNICODE_LINE_BREAKS = frozenset({
    "\r", "\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029",
})
_BACKTICK_MEDIA_URI_RE = re.compile(r"`(media://[^`\r\n]+)`")
_BARE_MEDIA_URI_RE = re.compile(r"media://[A-Za-z0-9][A-Za-z0-9._-]*/[^\s`\"'<>)\]]+")
_TRAILING_PUNCT = ".,;:!?"
_PLACEHOLDER_MARKERS = ("...", "<", ">", "{", "}")


class MediaError(ValueError):
    """Validation, mount lookup, or path-safety error for logical mount pointers."""


def _normalize_scheme(scheme: str) -> str:
    raw = str(scheme or "").strip()
    if not raw:
        raise MediaError("URI scheme must not be empty")
    return raw if raw.endswith("://") else f"{raw}://"


def default_config_path(repo_root: Path | None = None, *, default_rel: Path = MOUNTS_REL) -> Path:
    return repo_root_of(repo_root) / default_rel


def parse_scheme_uri(uri: str, scheme: str) -> tuple[str, str]:
    """Parse ``<scheme><mount>/<rel_path>`` into ``(mount, rel_path)`` with traversal checks."""
    prefix = _normalize_scheme(scheme)
    label = prefix[:-3]
    raw_input = str(uri or "")
    if any(ch in ("\x85", "\u2028", "\u2029") for ch in raw_input):
        raise MediaError(f"invalid Unicode line-break character in {label} URI: {raw_input!r}")
    raw = raw_input.strip()
    if not raw.startswith(prefix):
        raise MediaError(f"invalid {label} URI {raw!r}; expected prefix {prefix!r}")
    rest = raw[len(prefix) :]
    if "/" not in rest:
        raise MediaError(f"invalid {label} URI {raw!r}; expected {prefix}<mount>/<path>")
    mount, rel = rest.split("/", 1)
    if not MOUNT_NAME_RE.fullmatch(mount):
        raise MediaError(f"invalid mount name {mount!r} in {label} URI")
    if not rel or rel.startswith("/") or "\x00" in rel or "\\" in rel:
        raise MediaError(f"invalid relative path {rel!r} in {label} URI")
    if any((unicodedata.category(ch) == "Cc") or (ch in _UNICODE_LINE_BREAKS) for ch in rel):
        raise MediaError(f"invalid control or line-break character in {label} URI: {raw!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise MediaError(f"path traversal or empty segment is not allowed in {label} URI: {raw!r}")
    return mount, rel


def parse_media_uri(uri: str) -> tuple[str, str]:
    """Parse ``media://<mount>/<rel_path>`` into ``(mount, rel_path)`` with traversal checks."""
    return parse_scheme_uri(uri, MEDIA_SCHEME)


def load_mounts(
    repo_root: Path | None = None,
    config_path: Path | None = None,
    *,
    default_rel: Path = MOUNTS_REL,
    extra_fields: Iterable[str] | None = None,
) -> dict[str, dict[str, str]]:
    """Load local mount definitions from a TOML mount config file."""
    cfg_path = config_path if config_path is not None else default_config_path(repo_root, default_rel=default_rel)
    if not cfg_path.is_file():
        return {}
    try:
        data = load_toml_file(cfg_path)
    except (OSError, ValueError) as exc:
        raise MediaError(f"cannot load mounts config {cfg_path}: {exc}") from exc
    raw_mounts = data.get("mounts") if isinstance(data, dict) else None
    if raw_mounts is None:
        return {}
    if not isinstance(raw_mounts, dict):
        raise MediaError(f"invalid [mounts] section in {cfg_path}")

    extras = tuple(str(f).strip() for f in (extra_fields or ()) if str(f).strip())
    mounts: dict[str, dict[str, str]] = {}
    for name, spec in raw_mounts.items():
        if not isinstance(name, str) or not MOUNT_NAME_RE.fullmatch(name):
            raise MediaError(f"invalid mount name {name!r} in {cfg_path}")
        if not isinstance(spec, dict):
            raise MediaError(f"mount {name!r} must be a TOML table")
        mtype = str(spec.get("type") or "local_dir").strip()
        if mtype not in VALID_TYPES:
            raise MediaError(f"mount {name!r}: unsupported type {mtype!r} (expected local_dir or url_template)")
        entry: dict[str, str] = {"type": mtype}
        if mtype == "local_dir":
            root_val = str(spec.get("root") or "").strip()
            if not root_val:
                raise MediaError(f"mount {name!r}: local_dir requires 'root'")
            entry["root"] = root_val
        else:
            tmpl = str(spec.get("template") or "").strip()
            if not tmpl or "{path}" not in tmpl:
                raise MediaError(f"mount {name!r}: url_template requires 'template' containing '{{path}}'")
            entry["template"] = tmpl
        desc = str(spec.get("description") or "").strip()
        if desc:
            entry["description"] = desc

        if "mode" in extras:
            mode_val = str(spec.get("mode") or "readonly").strip().lower()
            if mode_val not in VALID_MODES:
                raise MediaError(
                    f"mount {name!r}: unsupported mode {mode_val!r} (expected readonly or managed)"
                )
            if mode_val == "managed" and mtype != "local_dir":
                raise MediaError(f"mount {name!r}: managed mode requires type = 'local_dir'")
            entry["mode"] = mode_val

        for field in extras:
            if field in ("type", "root", "template", "description", "mode"):
                continue
            val = str(spec.get(field) or "").strip()
            if val:
                entry[field] = val

        mounts[name] = entry
    return mounts


def resolve_local_root(raw_root: str, repo_root: Path) -> Path:
    p = Path(raw_root).expanduser()
    if not p.is_absolute():
        p = repo_root / p
    return p.resolve()


_resolve_local_root = resolve_local_root


def ensure_within_mount(mount_root: Path, rel: str, *, uri_label: str = "") -> Path:
    """Resolve ``mount_root / rel`` and reject any path or symlink escaping ``mount_root``."""
    resolved_root = mount_root.resolve()
    candidate = (resolved_root / rel).resolve()
    label = uri_label or rel
    try:
        common = os.path.commonpath([str(resolved_root), str(candidate)])
    except ValueError as exc:
        raise MediaError(f"resolved path escapes mount root for {label!r}") from exc
    if common != str(resolved_root) or candidate == resolved_root:
        raise MediaError(f"resolved path escapes mount root for {label!r}")
    return candidate


def resolve_scheme_uri(
    uri: str,
    scheme: str,
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    default_rel: Path = MOUNTS_REL,
    extra_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Resolve ``<scheme><mount>/<rel>`` read-only against a local mount table."""
    prefix = _normalize_scheme(scheme)
    label = prefix[:-3]
    root = repo_root_of(repo_root)
    cfg_path = config_path if config_path is not None else default_config_path(root, default_rel=default_rel)
    mount, rel = parse_scheme_uri(uri, prefix)
    mounts = load_mounts(root, cfg_path, default_rel=default_rel, extra_fields=extra_fields)
    if mount not in mounts:
        raise MediaError(f"unknown {label} mount {mount!r} (configured in {cfg_path})")
    spec = mounts[mount]
    mtype = spec["type"]

    if mtype == "local_dir":
        mount_root = resolve_local_root(spec["root"], root)
        candidate = ensure_within_mount(mount_root, rel, uri_label=uri.strip())
        exists = candidate.exists()
        size_bytes = candidate.stat().st_size if candidate.is_file() else None
        out: dict[str, Any] = {
            "status": "ok",
            "uri": uri.strip(),
            "mount": mount,
            "type": mtype,
            "rel_path": rel,
            "mount_root": str(mount_root),
            "resolved_path": str(candidate),
            "exists": exists,
            "size_bytes": size_bytes,
        }
        if "mode" in spec:
            out["mode"] = spec["mode"]
        return out

    encoded = "/".join(urllib.parse.quote(seg, safe="") for seg in rel.split("/"))
    resolved_url = spec["template"].replace("{path}", encoded)
    out = {
        "status": "ok",
        "uri": uri.strip(),
        "mount": mount,
        "type": mtype,
        "rel_path": rel,
        "resolved_url": resolved_url,
    }
    if "mode" in spec:
        out["mode"] = spec["mode"]
    return out


def resolve_uri(
    uri: str,
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve ``media://<mount>/<rel>`` read-only against local mount table."""
    return resolve_scheme_uri(
        uri,
        MEDIA_SCHEME,
        repo_root=repo_root,
        config_path=config_path,
        default_rel=MOUNTS_REL,
    )


def list_mounts(
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    default_rel: Path = MOUNTS_REL,
    extra_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    cfg_path = config_path if config_path is not None else default_config_path(root, default_rel=default_rel)
    mounts = load_mounts(root, cfg_path, default_rel=default_rel, extra_fields=extra_fields)
    items: list[dict[str, Any]] = []
    for name in sorted(mounts):
        spec = mounts[name]
        rec: dict[str, Any] = {"mount": name, "type": spec["type"]}
        if "mode" in spec:
            rec["mode"] = spec["mode"]
        if spec["type"] == "local_dir":
            mroot = resolve_local_root(spec["root"], root)
            rec["root"] = str(mroot)
            rec["exists"] = mroot.is_dir()
        else:
            rec["template"] = spec["template"]
        if spec.get("description"):
            rec["description"] = spec["description"]
        items.append(rec)
    return {
        "status": "ok",
        "config": str(cfg_path),
        "configured": cfg_path.is_file(),
        "count": len(items),
        "mounts": items,
    }


def check_mounts(
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    default_rel: Path = MOUNTS_REL,
    extra_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    rep = list_mounts(
        repo_root=repo_root,
        config_path=config_path,
        default_rel=default_rel,
        extra_fields=extra_fields,
    )
    missing = [m["mount"] for m in rep["mounts"] if m["type"] == "local_dir" and not m.get("exists")]
    rep["ok"] = len(missing) == 0
    rep["missing_mounts"] = missing
    return rep


def _extract_media_uris(text: str) -> list[str]:
    """Extract candidate ``media://`` logical URIs from Markdown text, skipping doc placeholders."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        cleaned = raw.strip()
        if not cleaned or any(marker in cleaned for marker in _PLACEHOLDER_MARKERS):
            return
        uri = cleaned.rstrip(_TRAILING_PUNCT)
        if not uri or uri in seen:
            return
        rest = uri[len(MEDIA_SCHEME) :]
        if "/" not in rest or not rest.split("/", 1)[1]:
            return
        seen.add(uri)
        found.append(uri)

    # Prefer backtick-wrapped spans first so filenames with spaces stay intact.
    stripped = _BACKTICK_MEDIA_URI_RE.sub(lambda m: (_add(m.group(1)) or " "), text)
    for match in _BARE_MEDIA_URI_RE.finditer(stripped):
        _add(match.group(0))
    return found


def _dialogue_stream_folders(root: Path) -> set[str]:
    folders = {"dialogue", "\u5bf9\u8bdd"}
    try:
        from lever_secondbrain.capture.writer import load_builtin_streams

        declared = load_builtin_streams(root).get("dialogue")
        if isinstance(declared, str) and declared.strip():
            folders.add(declared.strip())
    except Exception:
        pass
    return folders


def audit_memory_media_refs(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
    include_dialogue: bool = False,
) -> dict[str, Any]:
    """Strictly read-only audit of configured media mounts and ``media://`` refs in 01-memory.

    Skips ``dialogue/`` streams by default so free-form design discussions quoting example
    ``media://`` strings do not trigger false positives. Always skips protected zones and
    files carrying structural ``ai-stop`` markers. Never writes to disk.
    """
    root = repo_root_of(repo_root)
    cfg_path = config_path if config_path is not None else default_config_path(root, default_rel=MOUNTS_REL)
    mdir = memory_dir(root, vault)

    config_error: str | None = None
    try:
        mount_rep = check_mounts(repo_root=root, config_path=cfg_path)
    except MediaError as exc:
        config_error = str(exc)
        mount_rep = {
            "status": "error",
            "config": str(cfg_path),
            "configured": cfg_path.is_file(),
            "count": 0,
            "mounts": [],
            "ok": False,
            "missing_mounts": [],
        }

    dialogue_dirs = _dialogue_stream_folders(root)
    ref_sources: dict[str, list[str]] = {}
    files_scanned = 0

    if mdir.is_dir():
        for path in sorted(mdir.rglob("*.md")):
            if is_protected_path(path, base=mdir):
                continue
            try:
                rel_parts = path.relative_to(mdir).parts
            except ValueError:
                continue
            if not include_dialogue and rel_parts and rel_parts[0] in dialogue_dirs:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if has_stop_marker(text):
                continue
            files_scanned += 1
            if MEDIA_SCHEME not in text:
                continue
            rel_posix = path.relative_to(mdir).as_posix()
            for uri in _extract_media_uris(text):
                ref_sources.setdefault(uri, [])
                if rel_posix not in ref_sources[uri]:
                    ref_sources[uri].append(rel_posix)

    refs_ok = 0
    broken_refs: list[dict[str, Any]] = []
    for uri in sorted(ref_sources):
        sources = ref_sources[uri]
        if config_error is not None:
            broken_refs.append({"uri": uri, "reason": "config_error", "sources": sources})
            continue
        try:
            resolved = resolve_uri(uri, repo_root=root, config_path=cfg_path)
        except MediaError as exc:
            broken_refs.append({"uri": uri, "reason": str(exc), "sources": sources})
            continue
        if resolved.get("type") == "local_dir" and not resolved.get("exists"):
            broken_refs.append({"uri": uri, "reason": "missing_target", "sources": sources})
            continue
        refs_ok += 1

    missing_mounts = list(mount_rep.get("missing_mounts") or [])
    ok = (config_error is None) and (len(missing_mounts) == 0) and (len(broken_refs) == 0)
    out = dict(mount_rep)
    out.update({
        "status": "ok" if ok else ("error" if config_error else "attention"),
        "ok": ok,
        "config_error": config_error,
        "memory_dir": str(mdir),
        "include_dialogue": include_dialogue,
        "files_scanned": files_scanned,
        "refs_total": len(ref_sources),
        "refs_ok": refs_ok,
        "broken_count": len(broken_refs),
        "broken_refs": broken_refs,
    })
    return out
