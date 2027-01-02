"""Connection settings loader (stdlib only).

Priority: CLI flags > environment variables > local gitignored .runtime/hub.toml > defaults.
Keys: hub_url, read_token, ingest_token, machine_id.
"""

from __future__ import annotations

import dataclasses
import errno
import os
import stat
from pathlib import Path
from typing import Any, Literal, Mapping

from .paths import repo_root_of
from .toml_compat import _toml_mod, load_toml_file, parse_toml_fallback

KEYS = ("hub_url", "read_token", "ingest_token", "machine_id")
ENV_NAMES = {
    "hub_url": "SECONDBRAIN_HUB_URL",
    "read_token": "SECONDBRAIN_READ_TOKEN",
    "ingest_token": "SECONDBRAIN_INGEST_TOKEN",
    "machine_id": "SECONDBRAIN_MACHINE_ID",
}

SEAL_MODES: tuple[str, ...] = ("off", "soft", "hard")
SealMode = Literal["off", "soft", "hard"]


@dataclasses.dataclass(frozen=True)
class SealConfig:
    mode: SealMode = "off"
    grace_days: int = 7          # quota-ok: offline multi-device backfill grace window (days)
    immutable_extra: tuple[str, ...] = ()
    configured: bool = False


@dataclasses.dataclass(frozen=True)
class GCConfig:
    log_max_bytes: int = 5 * 1024 * 1024    # quota-ok: single operational log rotation threshold (5 MiB)
    log_rotations: int = 3                  # quota-ok: rotated log generation count
    temp_ttl_days: int = 7                  # quota-ok: disposable temp artifact TTL
    temp_backup_ttl_days: int = 14          # quota-ok: manual pre-backup temp archive TTL
    idle_dir_warn_mb: int = 100             # quota-ok: .runtime directory bloat alert threshold
    archive_review_days: int = 90           # quota-ok: checklist-only review age for _archived/superseded items
    cursor_meta_max_bytes: int = 4096       # quota-ok: per-cursor meta field byte ceiling preventing JSON bloat


def config_path(repo_root: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    return root / ".runtime" / "hub.toml"


def load_file_config(repo_root: Path | None = None) -> dict[str, str]:
    path = config_path(repo_root)
    if not path.is_file():
        return {}
    data = load_toml_file(path)
    section = data.get("hub", data)
    if not isinstance(section, dict):
        return {}
    return {k: str(v) for k, v in section.items() if k in KEYS and isinstance(v, (str, int)) and str(v).strip()}


def load_config(
    cli: Mapping[str, str | None] | None = None,
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str | None]:
    env = os.environ if environ is None else environ
    file_cfg = load_file_config(repo_root)
    cli = cli or {}
    resolved: dict[str, str | None] = {}
    for key in KEYS:
        value = cli.get(key) or env.get(ENV_NAMES[key]) or file_cfg.get(key) or None
        resolved[key] = value.strip() if isinstance(value, str) and value.strip() else None
    return resolved


def hardening_config_path(repo_root: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    return root / ".runtime" / "hardening.toml"


def _load_toml_dict(path: Path) -> dict[str, Any] | None:
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    pre_st: os.stat_result | None = None
    if o_nofollow == 0:
        try:
            pre_st = os.lstat(path)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(pre_st.st_mode):
            raise ValueError(f"invalid {path.name}: symlink config files are not allowed")
        if not stat.S_ISREG(pre_st.st_mode):
            raise ValueError(f"invalid {path.name}: expected regular file")

    flags = os.O_RDONLY | o_nofollow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except IsADirectoryError as exc:
        raise ValueError(f"invalid {path.name}: expected regular file") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"invalid {path.name}: symlink config files are not allowed") from exc
        if exc.errno == errno.EISDIR:
            raise ValueError(f"invalid {path.name}: expected regular file") from exc
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"invalid {path.name}: expected regular file")
        if pre_st is not None and not os.path.samestat(pre_st, st):
            raise ValueError(f"config path changed concurrently (possible symlink swap): {path}")
    except BaseException:
        os.close(fd)
        raise

    with os.fdopen(fd, "rb") as fh:
        if _toml_mod is not None:
            data = _toml_mod.load(fh)
        else:
            data = parse_toml_fallback(fh.read().decode("utf-8"))

    if not isinstance(data, dict):
        raise ValueError(f"invalid {path.name}: top-level table expected")
    return data


def _require_pos_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"hardening.toml: '{field}' must be a positive integer")
    return value


def _require_nonneg_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"hardening.toml: '{field}' must be a non-negative integer")
    return value


def parse_seal_config(data: dict[str, Any] | None) -> SealConfig:
    if data is None:
        return SealConfig()

    section = data.get("seal", {})
    if not isinstance(section, dict):
        raise ValueError("hardening.toml: [seal] must be a table")

    raw_mode = section.get("mode")
    if raw_mode is None:
        mode: SealMode = "soft"
    elif isinstance(raw_mode, str):
        normalized = raw_mode.strip().lower()
        if normalized == "none":
            normalized = "off"
        if normalized not in SEAL_MODES:
            raise ValueError(f"hardening.toml: invalid [seal].mode {raw_mode!r}; expected one of {SEAL_MODES}")
        mode = normalized  # type: ignore[assignment]
    else:
        raise ValueError("hardening.toml: [seal].mode must be a string")

    grace_days = _require_nonneg_int(section.get("grace_days", 7), "seal.grace_days")

    raw_extra = section.get("immutable_extra", ())
    if not isinstance(raw_extra, (list, tuple)):
        raise ValueError("hardening.toml: [seal].immutable_extra must be a list of strings")
    extra_items: list[str] = []
    for item in raw_extra:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("hardening.toml: [seal].immutable_extra entries must be non-empty strings")
        cleaned = item.strip()
        if cleaned not in extra_items:
            extra_items.append(cleaned)

    return SealConfig(
        mode=mode,
        grace_days=grace_days,
        immutable_extra=tuple(extra_items),
        configured=True,
    )


def load_seal_config(repo_root: Path | None = None) -> SealConfig:
    path = hardening_config_path(repo_root)
    data = _load_toml_dict(path)
    return parse_seal_config(data)


def parse_gc_config(data: dict[str, Any] | None) -> GCConfig:
    if data is None:
        return GCConfig()

    section = data.get("gc", {})
    if not isinstance(section, dict):
        raise ValueError("hardening.toml: [gc] must be a table")

    defaults = GCConfig()
    return GCConfig(
        log_max_bytes=_require_pos_int(section.get("log_max_bytes", defaults.log_max_bytes), "gc.log_max_bytes"),
        log_rotations=_require_pos_int(section.get("log_rotations", defaults.log_rotations), "gc.log_rotations"),
        temp_ttl_days=_require_pos_int(section.get("temp_ttl_days", defaults.temp_ttl_days), "gc.temp_ttl_days"),
        temp_backup_ttl_days=_require_pos_int(
            section.get("temp_backup_ttl_days", defaults.temp_backup_ttl_days),
            "gc.temp_backup_ttl_days",
        ),
        idle_dir_warn_mb=_require_pos_int(section.get("idle_dir_warn_mb", defaults.idle_dir_warn_mb), "gc.idle_dir_warn_mb"),
        archive_review_days=_require_pos_int(
            section.get("archive_review_days", defaults.archive_review_days),
            "gc.archive_review_days",
        ),
        cursor_meta_max_bytes=_require_pos_int(
            section.get("cursor_meta_max_bytes", defaults.cursor_meta_max_bytes),
            "gc.cursor_meta_max_bytes",
        ),
    )


def load_gc_config(repo_root: Path | None = None) -> GCConfig:
    path = hardening_config_path(repo_root)
    data = _load_toml_dict(path)
    return parse_gc_config(data)


def extract_plane_section(data: dict[str, Any] | None, label: str) -> tuple[str, dict[str, Any]] | None:
    if data is None:
        return None
    section = data.get("planes")
    if section is None:
        return None
    if not isinstance(section, dict):
        raise ValueError(f"{label}: [planes] must be a table")
    return (label, section)


def _plane_toml_sources(repo_root: Path | None = None) -> list[tuple[str, dict[str, Any]]]:
    root = repo_root_of(repo_root)
    sources: list[tuple[str, dict[str, Any]]] = []
    for label, path in (
        ("hardening.toml", hardening_config_path(root)),
        ("paths.local.toml", root / ".runtime" / "paths.local.toml"),
    ):
        data = _load_toml_dict(path)
        extracted = extract_plane_section(data, label)
        if extracted is not None:
            sources.append(extracted)
    return sources


def parse_plane_overrides(sources: list[tuple[str, dict[str, Any]]]) -> dict[str, tuple[str, ...]]:
    merged: dict[str, tuple[str, ...]] = {
        "immutable": (),
        "curated": (),
        "ephemeral": (),
    }
    for label, section in sources:
        for plane in ("immutable", "curated", "ephemeral"):
            if plane not in section:
                continue
            raw_list = section[plane]
            if not isinstance(raw_list, list):
                raise ValueError(f"{label}: [planes].{plane} must be a list of paths")
            items: list[str] = []
            for entry in raw_list:
                if not isinstance(entry, str) or not entry.strip():
                    raise ValueError(f"{label}: [planes].{plane} entries must be non-empty strings")
                cleaned = entry.strip()
                if cleaned not in items:
                    items.append(cleaned)
            merged[plane] = tuple(items)
    return merged


def load_plane_overrides(repo_root: Path | None = None) -> dict[str, tuple[str, ...]]:
    return parse_plane_overrides(_plane_toml_sources(repo_root))


def parse_plane_allow_core_downgrade(sources: list[tuple[str, dict[str, Any]]]) -> bool:
    allow = False
    for label, section in sources:
        if "allow_core_downgrade" not in section:
            continue
        raw = section["allow_core_downgrade"]
        if not isinstance(raw, bool):
            raise ValueError(f"{label}: [planes].allow_core_downgrade must be a boolean")
        allow = raw
    return allow


def load_plane_allow_core_downgrade(repo_root: Path | None = None) -> bool:
    return parse_plane_allow_core_downgrade(_plane_toml_sources(repo_root))
