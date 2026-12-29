"""Configuration loader for `.runtime/backup.toml` (stdlib only, Python 3.9+)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.toml_compat import load_toml_file

DEFAULT_EXCLUDES = [".obsidian", ".DS_Store", "*.tmp", "*.swp"]
FALLBACK_BIN_DIRS: tuple[str, ...] = ("/opt/homebrew/bin", "/usr/local/bin")


class BackupConfigError(RuntimeError):
    pass


@dataclass
class RetentionPolicy:
    daily: int = 7
    weekly: int = 4
    monthly: int = 6


@dataclass
class RemoteConfig:
    enabled: bool = False
    target: str = ""
    remote_dir: str = "./encrypted-v2"
    ssh_args: list[str] = field(default_factory=list)
    rsync_bin: str = "/usr/bin/rsync"
    ssh_bin: str = "/usr/bin/ssh"
    verify_remote: bool = True
    delete_remote: bool = True


@dataclass
class BackupConfig:
    recipient_file: Path
    local_dir: Path
    age_bin: str
    tar_bin: str = "/usr/bin/tar"
    zstd_bin: str | None = None
    compression: str = "auto"  # auto | zstd | gzip | none
    snapshot_prefix: str = "secondbrain-v2"
    require_mount: Path | None = None
    tmp_parent: Path | None = None
    excludes: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    retention: RetentionPolicy = field(default_factory=RetentionPolicy)
    remote: RemoteConfig | None = None
    config_path: Path | None = None


def default_config_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / ".runtime" / "backup.toml"


def _expand_path(raw: Any, *, base: Path) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise BackupConfigError("empty path in backup configuration")
    p = Path(text).expanduser()
    if not p.is_absolute():
        p = (base / p).resolve()
    return p


def find_binary(name: str) -> str | None:
    """Resolve an executable on PATH, falling back to standard Homebrew/local dirs."""
    found = shutil.which(name)
    if found:
        return found
    if "/" not in name and "\\" not in name:
        for directory in FALLBACK_BIN_DIRS:
            candidate = Path(directory) / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def _resolve_bin(configured: Any, fallback_name: str, *, required: bool = False) -> str | None:
    if configured:
        candidate = str(Path(str(configured)).expanduser())
        if Path(candidate).is_file():
            return candidate
        found = find_binary(candidate)
        if found:
            return found
        if required:
            raise BackupConfigError(f"configured binary not found: {configured}")
        return None
    found = find_binary(fallback_name)
    if found:
        return found
    if required:
        raise BackupConfigError(f"required binary not found on PATH: {fallback_name}")
    return None


def load_backup_config(
    repo_root: Path | None = None,
    config_path: Path | None = None,
) -> BackupConfig:
    root = repo_root_of(repo_root)
    path = Path(config_path).expanduser().resolve() if config_path else default_config_path(root)
    if not path.is_file():
        raise BackupConfigError(f"backup config not found: {path}")

    raw = load_toml_file(path)
    sec = raw.get("backup") if isinstance(raw.get("backup"), dict) else raw
    if not isinstance(sec, dict):
        raise BackupConfigError(f"invalid TOML structure in {path}")

    if not sec.get("recipient_file"):
        raise BackupConfigError("backup.recipient_file is required")
    if not sec.get("local_dir"):
        raise BackupConfigError("backup.local_dir is required")

    recipient_file = _expand_path(sec["recipient_file"], base=root)
    local_dir = _expand_path(sec["local_dir"], base=root)

    age_bin = _resolve_bin(sec.get("age_bin"), "age", required=True)
    assert age_bin is not None
    tar_bin = _resolve_bin(
        sec.get("tar_bin") or ("/usr/bin/tar" if Path("/usr/bin/tar").is_file() else None),
        "tar",
        required=True,
    )
    assert tar_bin is not None
    zstd_bin = _resolve_bin(sec.get("zstd_bin"), "zstd", required=False)

    compression = str(sec.get("compression") or "auto").strip().lower()
    if compression not in ("auto", "zstd", "gzip", "none"):
        raise BackupConfigError(f"unsupported compression mode: {compression!r}")
    if compression == "zstd" and not zstd_bin:
        raise BackupConfigError("compression='zstd' requested but zstd binary was not found")

    require_mount = _expand_path(sec["require_mount"], base=root) if sec.get("require_mount") else None
    tmp_parent = _expand_path(sec["tmp_parent"], base=root) if sec.get("tmp_parent") else None
    snapshot_prefix = str(sec.get("snapshot_prefix") or "secondbrain-v2").strip()
    if not snapshot_prefix or "/" in snapshot_prefix or "\\" in snapshot_prefix:
        raise BackupConfigError(f"invalid snapshot_prefix: {snapshot_prefix!r}")

    excludes_raw = sec.get("excludes")
    excludes = [str(x) for x in excludes_raw] if isinstance(excludes_raw, list) else list(DEFAULT_EXCLUDES)

    ret_raw = raw.get("retention") if isinstance(raw.get("retention"), dict) else {}
    retention = RetentionPolicy(
        daily=max(1, int(ret_raw.get("daily", 7))),
        weekly=max(1, int(ret_raw.get("weekly", 4))),
        monthly=max(1, int(ret_raw.get("monthly", 6))),
    )

    remote_raw = raw.get("remote") if isinstance(raw.get("remote"), dict) else {}
    remote: RemoteConfig | None = None
    if remote_raw and remote_raw.get("enabled", bool(remote_raw.get("target"))):
        target = str(remote_raw.get("target") or "").strip()
        if not target:
            raise BackupConfigError("remote.target is required when remote backup is enabled")
        rsync_bin = _resolve_bin(
            remote_raw.get("rsync_bin") or ("/usr/bin/rsync" if Path("/usr/bin/rsync").is_file() else None),
            "rsync",
            required=True,
        )
        ssh_bin = _resolve_bin(
            remote_raw.get("ssh_bin") or ("/usr/bin/ssh" if Path("/usr/bin/ssh").is_file() else None),
            "ssh",
            required=True,
        )
        assert rsync_bin is not None and ssh_bin is not None
        ssh_args_raw = remote_raw.get("ssh_args")
        ssh_args = [str(x) for x in ssh_args_raw] if isinstance(ssh_args_raw, list) else []
        remote = RemoteConfig(
            enabled=True,
            target=target,
            remote_dir=str(remote_raw.get("remote_dir") or "./encrypted-v2").rstrip("/") or "./encrypted-v2",
            ssh_args=ssh_args,
            rsync_bin=rsync_bin,
            ssh_bin=ssh_bin,
            verify_remote=bool(remote_raw.get("verify_remote", True)),
            delete_remote=bool(remote_raw.get("delete_remote", True)),
        )

    return BackupConfig(
        recipient_file=recipient_file,
        local_dir=local_dir,
        age_bin=age_bin,
        tar_bin=tar_bin,
        zstd_bin=zstd_bin,
        compression=compression,
        snapshot_prefix=snapshot_prefix,
        require_mount=require_mount,
        tmp_parent=tmp_parent,
        excludes=excludes,
        retention=retention,
        remote=remote,
        config_path=path,
    )
