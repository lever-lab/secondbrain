"""Three-plane microkernel path policy and logical suppression registry (stdlib only, Python 3.9+).

Separates SecondBrain storage into three explicit planes:
  * ``immutable``: append-only/read-only ground truth (`00-principles/`, `01-memory/`, protected zones)
  * ``curated``:   human-curated/slow-evolving knowledge (`formal/`, `hypothesis-pool.md`, `knowledge/`, `assets/`, ...)
  * ``ephemeral``: rebuildable derived views, caches, logs, and temporary runtime artifacts

All path resolution flows dynamically through ``lever_secondbrain.runtime.paths`` and
optional ``[planes]`` overrides in ``.runtime/paths.local.toml`` / ``.runtime/hardening.toml``.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

PlaneName = Literal["immutable", "curated", "ephemeral"]
PLANE_NAMES: tuple[str, ...] = ("immutable", "curated", "ephemeral")
_PLANE_RANK: dict[str, int] = {
    "immutable": 3,
    "curated": 2,
    "ephemeral": 1,
}
SUPPRESSED_IDS_FILENAME = "capture_suppressed_ids.txt"
_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


class PlaneError(RuntimeError):
    """Base error for three-plane policy or suppression registry failures."""


class PlaneViolationError(PlaneError):
    """Raised when an operation attempts an unauthorized mutation of an immutable/protected path."""


@dataclasses.dataclass(frozen=True)
class PlaneBinding:
    plane: PlaneName
    path: Path
    rel_path: str
    kind: Literal["dir", "file"]
    seal_mode: Literal["readonly", "append_grace", "none"]
    protected_from_gc: bool
    derived_marker_required: bool = False


@dataclasses.dataclass(frozen=True)
class PlanePolicy:
    repo_root: Path
    vault_dir: Path
    bindings: tuple[PlaneBinding, ...]
    overrides_configured: bool
    vault_prefix: str = "vault"
    runtime_prefix: str = ".runtime"
    runtime_dir: Path | None = None


def _is_under(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _prefix_parts(prefix: str) -> tuple[str, ...]:
    norm = _normalize_rel_posix(prefix).strip("/")
    if not norm or norm == ".":
        return ()
    return tuple(p for p in Path(norm).parts if p and p != ".")


def _path_parts(posix_raw: str) -> tuple[str, ...]:
    return tuple(p for p in Path(posix_raw).parts if p and p != ".")


def _rel_posix(
    path: Path,
    vault_dir: Path,
    repo_root: Path,
    *,
    vault_prefix: str = "vault",
    runtime_prefix: str = ".runtime",
    repo_rel_conflicts: frozenset[str] = frozenset(),
) -> str:
    vpfx_list = tuple(p for p in (vault_prefix, vault_dir.name, "vault") if _prefix_parts(p))
    rpfx_list = tuple(p for p in (".runtime", runtime_prefix) if _prefix_parts(p))

    if _is_under(path, vault_dir):
        vrel = path.relative_to(vault_dir).as_posix()
        if not vrel:
            return "."
        vrel_parts = _path_parts(vrel)
        collides_reserved = (
            any(_match_prefix(vrel, pfx) is not None for pfx in (*vpfx_list, *rpfx_list))
            or (bool(vrel_parts) and vrel_parts[0] == "..")
        )
        has_repo_conflict = any(
            vrel_parts[: min(len(vrel_parts), len(r_parts))] == r_parts[: min(len(vrel_parts), len(r_parts))]
            for r in repo_rel_conflicts
            for r_parts in (_prefix_parts(r),)
            if r_parts
        )
        if collides_reserved or has_repo_conflict:
            prefix = next(
                ("/".join(_prefix_parts(p)) for p in (vault_prefix, vault_dir.name, "vault") if _prefix_parts(p)),
                "vault",
            )
            return f"{prefix}/{vrel}"
        return vrel
    if _is_under(path, repo_root):
        rel = path.relative_to(repo_root).as_posix()
        if not rel or rel == ".":
            return path.as_posix()
        if any(_match_prefix(rel, pfx) is not None for pfx in vpfx_list):
            return path.as_posix()
        return rel
    return path.as_posix()


def _normalize_rel_posix(raw: str) -> str:
    posix_raw = raw.replace("\\", "/")
    while posix_raw.startswith("./"):
        posix_raw = posix_raw[2:]
    return posix_raw


def _match_prefix(posix_raw: str, prefix: str) -> str | None:
    pfx_parts = _prefix_parts(prefix)
    if not pfx_parts:
        return None
    raw_parts = _path_parts(posix_raw)
    if len(raw_parts) < len(pfx_parts):
        return None
    if raw_parts[: len(pfx_parts)] != pfx_parts:
        return None
    return "/".join(raw_parts[len(pfx_parts) :])


def _resolve_prefixed_candidate(
    posix_raw: str,
    root: Path,
    vdir: Path,
    vault_prefixes: tuple[str, ...],
    runtime_prefixes: tuple[str, ...],
) -> Path | None:
    best_rt_len = -1
    for rpfx in runtime_prefixes:
        if _match_prefix(posix_raw, rpfx) is not None:
            best_rt_len = max(best_rt_len, len(_prefix_parts(rpfx)))

    best_vt_len = -1
    best_vt_suffix = ""
    for vpfx in vault_prefixes:
        suffix = _match_prefix(posix_raw, vpfx)
        if suffix is not None:
            plen = len(_prefix_parts(vpfx))
            if plen > best_vt_len:
                best_vt_len = plen
                best_vt_suffix = suffix

    if best_rt_len < 0 and best_vt_len < 0:
        return None
    if best_rt_len >= best_vt_len:
        return root / posix_raw
    return (vdir / best_vt_suffix) if best_vt_suffix else vdir


def _resolve_override_candidate(
    raw: str,
    root: Path,
    vdir: Path,
    vault_cfg_rel: str,
    runtime_cfg_rel: str = ".runtime",
) -> Path:
    raw_path = Path(raw)
    if raw_path.is_absolute():
        return raw_path
    posix_raw = _normalize_rel_posix(raw)
    if not posix_raw or posix_raw == ".":
        return vdir
    parts = Path(posix_raw).parts
    if parts and parts[0] == "..":
        return root / posix_raw
    matched = _resolve_prefixed_candidate(
        posix_raw,
        root,
        vdir,
        (vault_cfg_rel, vdir.name, "vault"),
        (".runtime", runtime_cfg_rel),
    )
    if matched is not None:
        return matched
    return vdir / posix_raw


def resolve_planes(repo_root: Path | None = None, vault: Path | None = None) -> PlanePolicy:
    """Resolve the active three-plane policy dynamically for ``repo_root`` and optional ``vault``."""
    from lever_secondbrain.knowledge import store as knowledge_store
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths
    from lever_secondbrain.state import prefs as state_prefs
    from lever_secondbrain.views import builder as views_builder
    from lever_secondbrain.views import timeline as views_timeline

    root = runtime_paths.repo_root_of(repo_root)

    # Single-snapshot reads of hardening.toml, paths.local.toml, and paths.toml.
    hardening_data = runtime_config._load_toml_dict(runtime_config.hardening_config_path(root))
    local_paths_data = runtime_config._load_toml_dict(root / ".runtime" / "paths.local.toml")

    paths_toml = root / "lever_secondbrain" / "paths.toml"
    if not paths_toml.is_file():
        pkg_paths = Path(__file__).resolve().parents[1] / "paths.toml"
        if pkg_paths.is_file():
            paths_toml = pkg_paths
    cfg = runtime_config._load_toml_dict(paths_toml) or {}
    if local_paths_data:
        for section, values in local_paths_data.items():
            if isinstance(values, dict):
                merged_sec = dict(cfg.get(section, {})) if isinstance(cfg.get(section), dict) else {}
                merged_sec.update(values)
                cfg[section] = merged_sec

    text_cfg = cfg.get("text", {}) or {}
    runtime_cfg = cfg.get("runtime", {}) or {}
    vault_cfg_rel = str(text_cfg.get("vault") or "vault").rstrip("/")
    runtime_cfg_rel = str(runtime_cfg.get("root") or ".runtime").rstrip("/")

    vdir = vault.resolve() if vault is not None else (root / vault_cfg_rel).resolve()
    rdir = (root / runtime_cfg_rel).resolve()
    logs_dir = (root / str(runtime_cfg.get("logs") or f"{runtime_cfg_rel}/logs")).resolve()
    cache_dir = (root / str(runtime_cfg.get("cache") or f"{runtime_cfg_rel}/cache")).resolve()

    def _snap_text_dir(key: str, default: str | None = None) -> Path:
        value = str(text_cfg.get(key) or runtime_paths.DEFAULTS.get(key) or default or "")
        configured = Path(value)
        if vault is not None:
            rel = runtime_paths._under_vault(configured, vault_cfg_rel)
            return (vdir / (rel if rel is not None else Path(configured.name))).resolve()
        return (root / configured).resolve()

    def _snap_text_file(key: str, default: str) -> Path:
        value = Path(str(text_cfg.get(key) or default))
        if vault is not None:
            rel = runtime_paths._under_vault(value, vault_cfg_rel)
            return (vdir / (rel if rel is not None else Path(value.name))).resolve()
        return (root / value).resolve()

    pdir = _snap_text_dir("principles_layer", runtime_paths.DEFAULTS["principles_layer"])
    if not pdir.is_dir():
        if text_cfg.get("principles"):
            by_file = _snap_text_file("principles", "vault/00-principles/00-personal-principles.md").parent
            if by_file.is_dir():
                pdir = by_file
        if not pdir.is_dir():
            for folder in (runtime_paths.ZH_PRINCIPLES_DIR_NAME, runtime_paths.EN_PRINCIPLES_DIR_NAME):
                alt = (vdir / folder).resolve()
                if alt.is_dir():
                    pdir = alt
                    break

    mdir = _snap_text_dir("memory", "vault/01-memory")
    cdir = _snap_text_dir("cognition", runtime_paths.DEFAULTS["cognition"])
    clang = knowledge_store.detect_lang(cdir)
    formal = knowledge_store.formal_dir(cdir, clang).resolve()
    pool = knowledge_store.incubator_path(cdir, clang).resolve()
    feedback = knowledge_store.feedback_path(cdir, clang).resolve()
    moc = knowledge_store.moc_path(cdir, clang).resolve()

    kspace = _snap_text_dir("knowledge", runtime_paths.DEFAULTS["knowledge"])
    adir = _snap_text_dir("assets", runtime_paths.DEFAULTS["assets"])
    ldir = _snap_text_dir("leverage", runtime_paths.DEFAULTS["leverage"])
    sdir = _snap_text_dir("state", runtime_paths.DEFAULTS["state"])
    if text_cfg.get("live_notes"):
        lndir = _snap_text_dir("live_notes", None)
    else:
        zh_ln = (sdir / runtime_paths.ZH_LIVE_NOTES_DIR_NAME).resolve()
        en_ln = (sdir / runtime_paths.EN_LIVE_NOTES_DIR_NAME).resolve()
        if zh_ln.is_dir():
            lndir = zh_ln
        elif en_ln.is_dir():
            lndir = en_ln
        else:
            lndir = zh_ln if not sdir.name.isascii() else en_ln

    if text_cfg.get("safeguards"):
        sfdir = _snap_text_dir("safeguards", runtime_paths.DEFAULTS["safeguards"])
    elif text_cfg.get("pitfalls"):
        sfdir = _snap_text_dir("pitfalls", runtime_paths.DEFAULTS["safeguards"])
    else:
        sfdir = _snap_text_dir("safeguards", runtime_paths.DEFAULTS["safeguards"])

    pfile = (sdir / (state_prefs.ZH_FILENAME if state_prefs._detect_lang(sdir) == "zh" else state_prefs.EN_FILENAME)).resolve()
    evlog = _snap_text_file("changelog", "vault/evolution-log.md")

    vwdir = _snap_text_dir("views", runtime_paths.DEFAULTS["views"]) if text_cfg.get("views") else sdir
    view_bases: list[Path] = [vwdir]
    if sdir != vwdir:
        view_bases.append(sdir)

    raw_specs: list[tuple[str, PlaneName, Path, Literal["dir", "file"], Literal["readonly", "append_grace", "none"], bool]] = [
        ("core", "immutable", pdir, "dir", "readonly", False),
        ("core", "immutable", mdir, "dir", "append_grace", False),
    ]

    for path_item, kind in (
        (formal, "dir"),
        (pool, "file"),
        (feedback, "file"),
        (kspace, "dir"),
        (adir, "dir"),
        (ldir, "dir"),
        (lndir, "dir"),
        (sfdir, "dir"),
        (pfile, "file"),
        (evlog, "file"),
    ):
        raw_specs.append(("default", "curated", path_item.resolve(), kind, "none", True))

    for base_view in view_bases:
        ddir = views_builder.daily_dir(base_view, repo_root=root).resolve()
        ipath = views_builder.index_path(base_view, repo_root=root).resolve()
        hpath = views_builder.hot_path(base_view, repo_root=root).resolve()
        tl_en = (base_view / views_timeline.TIMELINE_DIR_EN).resolve()
        tl_zh = (base_view / views_timeline.TIMELINE_DIR_ZH).resolve()
        if tl_zh.is_dir():
            tldir = tl_zh
        elif tl_en.is_dir():
            tldir = tl_en
        else:
            vlang = views_builder.detect_lang(base_view, None, repo_root=root)
            tldir = tl_zh if vlang == "zh" else tl_en
        raw_specs.append(("default", "ephemeral", ddir, "dir", "none", False))
        raw_specs.append(("default", "ephemeral", ipath, "file", "none", False))
        raw_specs.append(("default", "ephemeral", hpath, "file", "none", False))
        raw_specs.append(("default", "ephemeral", tldir, "dir", "none", False))

    for path_item, kind in (
        (moc, "file"),
        (rdir / "state" / "live-brief.md", "file"),
        (rdir / "state" / "pinned-brief.md", "file"),
        (rdir / "state" / "fts5.sqlite", "file"),
        (rdir / "state" / "upper_fts.sqlite", "file"),
        (rdir / "fts5.sqlite", "file"),
        (rdir / "upper_fts.sqlite", "file"),
        (logs_dir, "dir"),
        (cache_dir, "dir"),
        (rdir / "tmp", "dir"),
    ):
        raw_specs.append(("default", "ephemeral", path_item.resolve(), kind, "none", False))

    # User custom [planes] overrides and [seal].immutable_extra from single snapshot
    plane_sources: list[tuple[str, dict[str, Any]]] = []
    for label, data in (("hardening.toml", hardening_data), ("paths.local.toml", local_paths_data)):
        extracted = runtime_config.extract_plane_section(data, label)
        if extracted is not None:
            plane_sources.append(extracted)
    overrides = runtime_config.parse_plane_overrides(plane_sources)
    allow_downgrade = runtime_config.parse_plane_allow_core_downgrade(plane_sources)
    seal_cfg = runtime_config.parse_seal_config(hardening_data)

    custom_entries: list[tuple[PlaneName, str]] = []
    for plane in ("immutable", "curated", "ephemeral"):
        for raw in overrides.get(plane, ()):
            custom_entries.append((plane, raw))  # type: ignore[arg-type]
    for raw in seal_cfg.immutable_extra:
        custom_entries.append(("immutable", raw))

    resolved_root = root.resolve()
    resolved_vault = vdir.resolve()
    core_immutable_dirs = (pdir, mdir)
    downgraded_core_paths: set[Path] = set()
    explicit_specs: list[tuple[str, PlaneName, Path, Literal["dir", "file"], Literal["readonly", "append_grace", "none"], bool]] = []

    def _check_core_downgrade(plane_name: PlaneName, target_path: Path, label: str) -> None:
        if plane_name not in ("curated", "ephemeral"):
            return
        for core_dir in core_immutable_dirs:
            if target_path == core_dir or _is_under(target_path, core_dir):
                if not allow_downgrade:
                    raise PlaneViolationError(
                        f"cannot downgrade core immutable path {label!r} to {plane_name!r} "
                        "(set [planes].allow_core_downgrade = true to override)"
                    )
                if target_path == core_dir:
                    downgraded_core_paths.add(target_path)

    for _prov, plane_name, target_path, _kind, _seal_mode, _derived in raw_specs:
        _check_core_downgrade(plane_name, target_path, _rel_posix(target_path, resolved_vault, resolved_root, vault_prefix=vault_cfg_rel, runtime_prefix=runtime_cfg_rel))

    for plane, raw in custom_entries:
        candidate = _resolve_override_candidate(raw, root, vdir, vault_cfg_rel, runtime_cfg_rel)
        try:
            resolved_cand = candidate.resolve(strict=False)
        except OSError as exc:
            raise ValueError(f"cannot resolve plane override path {raw!r}: {exc}") from exc

        if not (_is_under(resolved_cand, resolved_root) or _is_under(resolved_cand, resolved_vault)):
            raise ValueError(
                f"plane override path {raw!r} escapes repository/vault root: {resolved_cand}"
            )

        _check_core_downgrade(plane, resolved_cand, raw)

        kind: Literal["dir", "file"] = "file" if resolved_cand.is_file() else "dir"
        seal_mode: Literal["readonly", "append_grace", "none"] = (
            "readonly" if plane == "immutable" else "none"
        )
        explicit_specs.append(("explicit", plane, resolved_cand, kind, seal_mode, plane == "curated"))

    filtered_specs = [
        spec for spec in raw_specs
        if not (spec[0] == "core" and spec[2] in downgraded_core_paths)
    ] + explicit_specs

    # Detect non-vault repo-level relative path conflicts before assigning rel_path
    repo_rel_conflicts = frozenset(
        spec[2].relative_to(resolved_root).as_posix()
        for spec in filtered_specs
        if not _is_under(spec[2], resolved_vault) and _is_under(spec[2], resolved_root)
    )

    bindings: list[PlaneBinding] = []
    seen_plane_paths: set[tuple[PlaneName, Path]] = set()
    for _prov, plane, resolved_path, kind, seal_mode, derived_req in filtered_specs:
        key = (plane, resolved_path)
        if key in seen_plane_paths:
            continue
        seen_plane_paths.add(key)
        bindings.append(
            PlaneBinding(
                plane=plane,
                path=resolved_path,
                rel_path=_rel_posix(
                    resolved_path,
                    resolved_vault,
                    resolved_root,
                    vault_prefix=vault_cfg_rel,
                    runtime_prefix=runtime_cfg_rel,
                    repo_rel_conflicts=repo_rel_conflicts,
                ),
                kind=kind,
                seal_mode=seal_mode,
                protected_from_gc=(plane in ("immutable", "curated")),
                derived_marker_required=derived_req,
            )
        )

    overrides_configured = bool(custom_entries)
    preview_policy = PlanePolicy(
        repo_root=resolved_root,
        vault_dir=resolved_vault,
        bindings=tuple(bindings),
        overrides_configured=overrides_configured,
        vault_prefix=vault_cfg_rel,
        runtime_prefix=runtime_cfg_rel,
        runtime_dir=rdir,
    )
    checked_bindings: list[PlaneBinding] = []
    for binding in bindings:
        if _target_candidate(binding.rel_path, preview_policy).resolve(strict=False) != binding.path:
            checked_bindings.append(dataclasses.replace(binding, rel_path=binding.path.as_posix()))
        else:
            checked_bindings.append(binding)

    return PlanePolicy(
        repo_root=resolved_root,
        vault_dir=resolved_vault,
        bindings=tuple(checked_bindings),
        overrides_configured=overrides_configured,
        vault_prefix=vault_cfg_rel,
        runtime_prefix=runtime_cfg_rel,
        runtime_dir=rdir,
    )


def _target_candidate(target: Path | str, policy: PlanePolicy) -> Path:
    raw = Path(target)
    if raw.is_absolute():
        return raw
    posix_raw = _normalize_rel_posix(str(target))
    if not posix_raw or posix_raw == ".":
        return policy.vault_dir
    parts = Path(posix_raw).parts
    if parts and parts[0] == "..":
        return policy.repo_root / posix_raw
    matched = _resolve_prefixed_candidate(
        posix_raw,
        policy.repo_root,
        policy.vault_dir,
        (policy.vault_prefix, policy.vault_dir.name, "vault"),
        (".runtime", policy.runtime_prefix),
    )
    if matched is not None:
        return matched
    for binding in policy.bindings:
        if not _is_under(binding.path, policy.vault_dir) and _is_under(binding.path, policy.repo_root):
            if posix_raw == binding.rel_path or posix_raw.startswith(binding.rel_path + "/"):
                return policy.repo_root / posix_raw
    return policy.vault_dir / posix_raw


def _binding_matches(resolved: Path, binding: PlaneBinding) -> bool:
    if binding.kind == "file":
        return resolved == binding.path
    return _is_under(resolved, binding.path)


def classify_path(
    target: Path | str,
    *,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> PlaneName:
    """Classify ``target`` into ``immutable``, ``curated``, or ``ephemeral``."""
    from lever_secondbrain.runtime import privacy

    pol = policy if policy is not None else resolve_planes(repo_root, vault)
    candidate = _target_candidate(target, pol)

    if privacy.is_protected_path(candidate, pol.vault_dir) or privacy.is_protected_path(candidate, pol.repo_root):
        return "immutable"

    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return "immutable"

    in_scope_resolved = _is_under(resolved, pol.repo_root) or _is_under(resolved, pol.vault_dir)
    if not in_scope_resolved:
        probe = candidate
        while True:
            try:
                probe_resolved = probe.resolve(strict=False)
            except OSError:
                return "immutable"
            if _is_under(probe_resolved, pol.repo_root) or _is_under(probe_resolved, pol.vault_dir):
                raise ValueError(f"path escapes repository/vault root via symlink: {target} -> {resolved}")
            parent = probe.parent
            if parent == probe:
                break
            probe = parent

    best: PlaneBinding | None = None
    best_score: tuple[int, int] = (-1, -1)
    for binding in pol.bindings:
        if not _binding_matches(resolved, binding):
            continue
        score = (len(binding.path.parts), _PLANE_RANK[binding.plane])
        if score > best_score:
            best_score = score
            best = binding

    if best is not None:
        return best.plane

    runtime_dir = pol.runtime_dir if pol.runtime_dir is not None else (pol.repo_root / pol.runtime_prefix).resolve()
    if _is_under(resolved, pol.vault_dir):
        return "curated"
    if _is_under(resolved, runtime_dir):
        return "ephemeral"
    return "curated"


def plane_paths(
    plane: PlaneName,
    *,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> list[PlaneBinding]:
    """Return all registered bindings belonging to ``plane``."""
    if plane not in PLANE_NAMES:
        raise ValueError(f"invalid plane {plane!r}; expected one of {PLANE_NAMES}")
    pol = policy if policy is not None else resolve_planes(repo_root, vault)
    return [b for b in pol.bindings if b.plane == plane]


def is_immutable(
    target: Path | str,
    *,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> bool:
    return classify_path(target, policy=policy, repo_root=repo_root, vault=vault) == "immutable"


def is_curated(
    target: Path | str,
    *,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> bool:
    return classify_path(target, policy=policy, repo_root=repo_root, vault=vault) == "curated"


def is_ephemeral(
    target: Path | str,
    *,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> bool:
    return classify_path(target, policy=policy, repo_root=repo_root, vault=vault) == "ephemeral"


def assert_not_immutable(
    target: Path | str,
    *,
    action: str,
    policy: PlanePolicy | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> None:
    """Fail-closed guard blocking mutations on immutable or protected paths."""
    if is_immutable(target, policy=policy, repo_root=repo_root, vault=vault):
        raise PlaneViolationError(
            f"cannot {action}: target {target!s} belongs to immutable/protected plane"
        )


def _suppressed_file_path(repo_root: Path | None = None) -> Path:
    from lever_secondbrain.capture.writer import load_paths

    return load_paths(repo_root)["runtime"] / SUPPRESSED_IDS_FILENAME


def _parse_suppressed_lines(lines: list[str]) -> tuple[frozenset[str], frozenset[str]]:
    entry_ids: set[str] = set()
    coordinates: set[str] = set()
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        token = _INLINE_COMMENT_RE.sub("", line).strip()
        if not token:
            continue
        if "#" in token:
            coordinates.add(token)
        else:
            entry_ids.add(token)
    return frozenset(entry_ids), frozenset(coordinates)


def _read_suppressed_registry_text(
    path: Path,
    *,
    symlink_error: type[PlaneError] = PlaneError,
) -> str | None:
    if not hasattr(os, "O_NOFOLLOW"):
        try:
            lst = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PlaneError(f"cannot stat suppression registry {path}: {exc}") from exc
        if stat.S_ISLNK(lst.st_mode):
            raise symlink_error(f"symlink not allowed for suppression registry: {path}")
        if not stat.S_ISREG(lst.st_mode):
            raise PlaneError(f"suppression registry is not a regular file: {path}")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except IsADirectoryError as exc:
        raise PlaneError(f"suppression registry is not a regular file: {path}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise symlink_error(f"symlink not allowed for suppression registry: {path}") from exc
        if exc.errno == errno.EISDIR:
            raise PlaneError(f"suppression registry is not a regular file: {path}") from exc
        raise PlaneError(f"cannot open suppression registry {path}: {exc}") from exc

    try:
        st = os.fstat(fd)
        if stat.S_ISLNK(st.st_mode):
            raise symlink_error(f"symlink not allowed for suppression registry: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise PlaneError(f"suppression registry is not a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise

    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        try:
            return fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise PlaneError(f"cannot read suppression registry {path}: {exc}") from exc


def _load_suppressed_entries_from_path(path: Path) -> tuple[frozenset[str], frozenset[str]]:
    text = _read_suppressed_registry_text(path, symlink_error=PlaneError)
    if text is None:
        return frozenset(), frozenset()
    return _parse_suppressed_lines(text.splitlines())


def load_suppressed_entries(repo_root: Path | None = None) -> tuple[frozenset[str], frozenset[str]]:
    """Load suppressed entry_ids and full coordinates from ``capture_suppressed_ids.txt``."""
    return _load_suppressed_entries_from_path(_suppressed_file_path(repo_root))


def suppressed_state_hash(
    repo_root: Path | None = None,
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> str | None:
    """Return a canonical 12-hex digest of active suppressions, or None when empty."""
    ids, coords = suppressed if suppressed is not None else load_suppressed_entries(repo_root)
    if not ids and not coords:
        return None
    payload = "\n".join(sorted(ids)) + "\n---\n" + "\n".join(sorted(coords))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def is_entry_suppressed(
    entry_id: str | None,
    coordinate: str | None,
    suppressed: tuple[frozenset[str], frozenset[str]],
) -> bool:
    """Return True when either ``entry_id`` or ``coordinate`` is logically suppressed."""
    ids, coords = suppressed
    if entry_id:
        eid = entry_id.strip()
        if eid and eid in ids:
            return True
    if coordinate:
        coord = coordinate.strip()
        if coord:
            if coord in coords:
                return True
            if "#" in coord:
                coord_id = coord.rsplit("#", 1)[1].strip()
                if coord_id and coord_id in ids:
                    return True
    return False


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _validate_suppress_target(target: str) -> str:
    raw = str(target or "")
    lines = raw.splitlines()
    if len(lines) != 1 or lines[0] != raw:
        raise ValueError("suppress target must be a single line")
    target_clean = lines[0].strip()
    if not target_clean:
        raise ValueError("suppress target must not be empty")
    if target_clean.startswith("#"):
        raise ValueError("suppress target must not start with '#'")
    if re.search(r"\s#", target_clean):
        raise ValueError("suppress target must not contain whitespace followed by '#'")
    if "#" in target_clean:
        rel_part, id_part = target_clean.rsplit("#", 1)
        if not rel_part.strip() or not id_part.strip():
            raise ValueError(f"malformed coordinate target {target_clean!r}")
    serialized = f"# 2000-01-01T00:00:00+00:00 | reason\n{target_clean}\n"
    reparsed_ids, reparsed_coords = _parse_suppressed_lines(serialized.splitlines())
    if "#" in target_clean:
        if sorted(reparsed_coords) != [target_clean] or reparsed_ids:
            raise ValueError(f"suppress target failed round-trip validation: {target_clean!r}")
    else:
        if sorted(reparsed_ids) != [target_clean] or reparsed_coords:
            raise ValueError(f"suppress target failed round-trip validation: {target_clean!r}")
    return target_clean


def suppress_entry(
    target: str,
    reason: str,
    *,
    repo_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Two-way-door logical withdrawal: record ``target`` (entry_id or coordinate) as suppressed."""
    from lever_secondbrain.capture.writer import load_paths
    from lever_secondbrain.runtime.paths import repo_root_of

    target_clean = _validate_suppress_target(target)
    reason_clean = " ".join(str(reason or "").splitlines()).strip()
    if not reason_clean:
        raise ValueError("suppress reason must not be empty")
    sanitized_reason = reason_clean.replace("|", "/").strip()

    root = repo_root_of(repo_root)
    paths = load_paths(root)
    supp_path = paths["runtime"] / SUPPRESSED_IDS_FILENAME
    try:
        pre_st = os.lstat(supp_path)
    except FileNotFoundError:
        pre_st = None
    except OSError as exc:
        raise PlaneError(f"cannot stat suppression registry {supp_path}: {exc}") from exc
    if pre_st is not None:
        if stat.S_ISLNK(pre_st.st_mode):
            raise PlaneViolationError(f"refusing symlink suppression registry: {supp_path}")
        if not stat.S_ISREG(pre_st.st_mode):
            raise PlaneError(f"suppression registry is not a regular file: {supp_path}")

    lock_path = supp_path.with_name(f".{supp_path.name}.lock")
    iso_ts = dt.datetime.now().astimezone().isoformat(timespec="seconds")

    def _already_present(ids: frozenset[str], coords: frozenset[str]) -> bool:
        return (target_clean in coords) if "#" in target_clean else (target_clean in ids)

    if dry_run:
        raw_text = _read_suppressed_registry_text(supp_path, symlink_error=PlaneViolationError)
        ids, coords = _parse_suppressed_lines(raw_text.splitlines()) if raw_text is not None else (frozenset(), frozenset())
        already = _already_present(ids, coords)
        return {
            "status": "already_suppressed" if already else "dry_run",
            "target": target_clean,
            "reason": sanitized_reason,
            "timestamp": iso_ts,
            "path": str(supp_path),
            "dry_run": True,
        }

    with file_lock(lock_path):
        existing_text = _read_suppressed_registry_text(supp_path, symlink_error=PlaneViolationError) or ""
        ids, coords = _parse_suppressed_lines(existing_text.splitlines())
        if _already_present(ids, coords):
            return {
                "status": "already_suppressed",
                "target": target_clean,
                "reason": sanitized_reason,
                "timestamp": iso_ts,
                "path": str(supp_path),
                "dry_run": False,
            }

        prefix = existing_text
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        new_text = f"{prefix}# {iso_ts} | {sanitized_reason}\n{target_clean}\n"
        _atomic_write_text(supp_path, new_text)

    return {
        "status": "suppressed",
        "target": target_clean,
        "reason": sanitized_reason,
        "timestamp": iso_ts,
        "path": str(supp_path),
        "dry_run": False,
    }


def _remove_suppressed_target_lines(lines: list[str], target_clean: str) -> tuple[list[str], int]:
    kept: list[str] = []
    removed = 0
    for line in lines:
        stripped = line.strip()
        if stripped and not line.lstrip().startswith("#"):
            m = _INLINE_COMMENT_RE.search(line)
            token = (line[: m.start()] if m else line).strip()
            if token == target_clean:
                removed += 1
                if m:
                    kept.append(m.group(0).lstrip())
                continue
        kept.append(line)
    return kept, removed


def unsuppress_entry(
    target: str,
    *,
    repo_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Two-way-door restore: remove ``target`` (entry_id or coordinate) from the suppression registry."""
    from lever_secondbrain.capture.writer import load_paths
    from lever_secondbrain.runtime.paths import repo_root_of

    target_clean = _validate_suppress_target(target)
    root = repo_root_of(repo_root)
    paths = load_paths(root)
    supp_path = paths["runtime"] / SUPPRESSED_IDS_FILENAME
    try:
        pre_st = os.lstat(supp_path)
    except FileNotFoundError:
        return {
            "status": "not_found",
            "target": target_clean,
            "removed_count": 0,
            "path": str(supp_path),
            "dry_run": bool(dry_run),
        }
    except OSError as exc:
        raise PlaneError(f"cannot stat suppression registry {supp_path}: {exc}") from exc
    if stat.S_ISLNK(pre_st.st_mode):
        raise PlaneViolationError(f"refusing symlink suppression registry: {supp_path}")
    if not stat.S_ISREG(pre_st.st_mode):
        raise PlaneError(f"suppression registry is not a regular file: {supp_path}")

    if dry_run:
        raw_text = _read_suppressed_registry_text(supp_path, symlink_error=PlaneViolationError)
        if raw_text is None:
            return {
                "status": "not_found",
                "target": target_clean,
                "removed_count": 0,
                "path": str(supp_path),
                "dry_run": True,
            }
        _, removed = _remove_suppressed_target_lines(raw_text.splitlines(), target_clean)
        return {
            "status": "dry_run" if removed > 0 else "not_found",
            "target": target_clean,
            "removed_count": removed,
            "path": str(supp_path),
            "dry_run": True,
        }

    lock_path = supp_path.with_name(f".{supp_path.name}.lock")
    with file_lock(lock_path):
        raw_text = _read_suppressed_registry_text(supp_path, symlink_error=PlaneViolationError)
        if raw_text is None:
            return {
                "status": "not_found",
                "target": target_clean,
                "removed_count": 0,
                "path": str(supp_path),
                "dry_run": False,
            }
        kept, removed = _remove_suppressed_target_lines(raw_text.splitlines(), target_clean)
        if removed == 0:
            return {
                "status": "not_found",
                "target": target_clean,
                "removed_count": 0,
                "path": str(supp_path),
                "dry_run": False,
            }
        new_text = ("\n".join(kept) + "\n") if kept else ""
        _atomic_write_text(supp_path, new_text)

    return {
        "status": "unsuppressed",
        "target": target_clean,
        "removed_count": removed,
        "path": str(supp_path),
        "dry_run": False,
    }


def _policy_summary(policy: PlanePolicy) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in PLANE_NAMES}
    for b in policy.bindings:
        grouped[b.plane].append({
            "path": str(b.path),
            "rel_path": b.rel_path,
            "kind": b.kind,
            "seal_mode": b.seal_mode,
            "protected_from_gc": b.protected_from_gc,
        })
    return {
        "repo_root": str(policy.repo_root),
        "vault_dir": str(policy.vault_dir),
        "overrides_configured": policy.overrides_configured,
        "planes": grouped,
    }


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Inspect three-plane policy and manage logical suppression")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print JSON output")

    common(sub.add_parser("status", help="Show resolved three-plane bindings"))

    p_cls = sub.add_parser("classify", help="Classify a path into immutable, curated, or ephemeral")
    common(p_cls)
    p_cls.add_argument("path", help="Target path to classify")

    p_sup = sub.add_parser("suppress", help="Logically withdraw an entry_id or coordinate")
    common(p_sup)
    p_sup.add_argument("target", help="entry_id or <rel_path>#<entry_id> coordinate")
    p_sup.add_argument("--reason", required=True, help="Human-readable withdrawal reason")
    p_sup.add_argument("--dry-run", action="store_true", help="Preview without modifying disk")

    p_unsup = sub.add_parser("unsuppress", help="Restore a logically withdrawn entry_id or coordinate")
    common(p_unsup)
    p_unsup.add_argument("target", help="entry_id or <rel_path>#<entry_id> coordinate")
    p_unsup.add_argument("--dry-run", action="store_true", help="Preview without modifying disk")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            pol = resolve_planes(args.root, args.vault)
            rep = _policy_summary(pol)
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(f"repo_root={rep['repo_root']} vault_dir={rep['vault_dir']} overrides={rep['overrides_configured']}")
                for plane in PLANE_NAMES:
                    print(f"[{plane}] ({len(rep['planes'][plane])})")
                    for item in rep["planes"][plane]:
                        print(f"  - {item['rel_path']} ({item['kind']}, seal={item['seal_mode']})")
            return 0

        if args.cmd == "classify":
            pol = resolve_planes(args.root, args.vault)
            plane = classify_path(args.path, policy=pol)
            rep = {
                "path": args.path,
                "plane": plane,
                "protected_from_gc": plane in ("immutable", "curated"),
            }
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(f"{args.path}: {plane}")
            return 0

        if args.cmd == "suppress":
            rep = suppress_entry(args.target, args.reason, repo_root=args.root, dry_run=args.dry_run)
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(f"{rep['status']}: {rep['target']} ({rep['path']})")
            return 0

        if args.cmd == "unsuppress":
            rep = unsuppress_entry(args.target, repo_root=args.root, dry_run=args.dry_run)
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(f"{rep['status']}: {rep['target']} ({rep['path']})")
            return 0
    except (PlaneError, ValueError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
