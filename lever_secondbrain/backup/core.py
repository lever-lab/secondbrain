"""Core encrypted snapshot, rrsync-compatible sync, and restore verification.

Security properties:
- Daily automated backup reads ONLY the public `age` recipient file; private keys
  are never touched during backup or sync.
- Vault files are archived via streaming OS `tar` -> compressor -> `age`; Python
  never reads or logs vault file contents.
- Restore verification runs inside a disposable sandbox directory and cleans it
  up unconditionally in a `finally` block, checking both outer ciphertext SHA-256
  and inner tar stream SHA-256 against the snapshot manifest.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from lever_secondbrain.backup.config import BackupConfig, RemoteConfig, find_binary
from lever_secondbrain.runtime.paths import repo_root_of, text_config
from lever_secondbrain.safeguards.integrity import integrity_status

STATUS_REL = Path(".runtime") / "state" / "backup_status.json"
CHUNK_SIZE = 64 * 1024
# quota-ok: bounded stderr capture per pipeline stage to avoid unbounded memory use
_STDERR_READ_LIMIT = 64 * 1024


def _read_temp_stderr(fh: Any) -> str:
    if fh is None:
        return ""
    fh.seek(0)
    return fh.read(_STDERR_READ_LIMIT).decode("utf-8", errors="replace")


def _gzip_cmd(*, decompress: bool = False) -> list[str]:
    """Return external gzip command when present, else stdlib Python gzip stream filter."""
    gzip_bin = find_binary("gzip")
    if gzip_bin:
        return [gzip_bin, "-d", "-c"] if decompress else [gzip_bin, "-c"]
    if decompress:
        code = (
            "import gzip, shutil, sys; "
            "shutil.copyfileobj(gzip.GzipFile(fileobj=sys.stdin.buffer, mode='rb'), sys.stdout.buffer)"
        )
    else:
        code = (
            "import gzip, shutil, sys\n"
            "with gzip.GzipFile(fileobj=sys.stdout.buffer, mode='wb') as gz:\n"
            "    shutil.copyfileobj(sys.stdin.buffer, gz)\n"
        )
    return [sys.executable, "-c", code]


class BackupError(RuntimeError):
    pass


def _now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def status_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / STATUS_REL


def load_backup_status(repo_root: Path | None = None) -> dict[str, Any]:
    path = status_path(repo_root)
    if not path.is_file():
        return {"exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"exists": True, **data}
    except (OSError, ValueError):
        pass
    return {"exists": True, "ok": False, "error": "corrupt backup_status.json"}


def _atomic_write_json(path: Path, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


def _atomic_copy(src: Path, dst: Path, *, mode: int = 0o600) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    shutil.copy2(src, tmp)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, dst)


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _resolve_vault_dir(repo_root: Path, vault: Path | None = None) -> Path:
    if vault is not None:
        return Path(vault).expanduser().resolve()
    cfg = text_config(repo_root)
    vault_rel = str(cfg.get("vault") or "vault")
    return (repo_root / vault_rel).resolve()


def _resolve_compression(cfg: BackupConfig) -> tuple[str, str]:
    mode = cfg.compression
    if mode == "auto":
        mode = "zstd" if (cfg.zstd_bin and Path(cfg.zstd_bin).is_file()) else "gzip"
    if mode == "zstd":
        if not cfg.zstd_bin:
            raise BackupError("zstd compression requested but zstd binary is unavailable")
        return "zstd", ".tar.zst.age"
    if mode == "gzip":
        return "gzip", ".tar.gz.age"
    if mode == "none":
        return "none", ".tar.age"
    raise BackupError(f"unsupported compression: {mode}")


def _compression_from_archive_name(path: Path) -> str:
    name = path.name.lower()
    if name.endswith(".tar.zst.age"):
        return "zstd"
    if name.endswith(".tar.gz.age"):
        return "gzip"
    if name.endswith(".tar.age"):
        return "none"
    raise BackupError(f"cannot determine archive compression from filename: {path.name}")


def _is_excluded(rel_parts: tuple[str, ...], name: str, excludes: list[str]) -> bool:
    for pat in excludes:
        if fnmatch.fnmatch(name, pat):
            return True
        if any(fnmatch.fnmatch(part, pat) for part in rel_parts):
            return True
    return False


def _stat_tree(root: Path, excludes: list[str]) -> tuple[int, int]:
    """Count regular files and total bytes via stat only (never reads contents)."""
    files = 0
    total_bytes = 0
    for cur_dir, dirnames, filenames in os.walk(root):
        rel_dir = Path(cur_dir).relative_to(root)
        rel_parts = () if str(rel_dir) == "." else rel_dir.parts
        dirnames[:] = [d for d in dirnames if not _is_excluded(rel_parts + (d,), d, excludes)]
        for fn in filenames:
            if _is_excluded(rel_parts + (fn,), fn, excludes):
                continue
            fp = Path(cur_dir) / fn
            try:
                st = fp.lstat()
            except OSError:
                continue
            files += 1
            total_bytes += int(st.st_size)
    return files, total_bytes


def _age_version(age_bin: str) -> str:
    try:
        proc = subprocess.run(
            [age_bin, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[0] if out else "unknown"
    except OSError:
        return "unknown"


def _check_mount(cfg: BackupConfig) -> None:
    if cfg.require_mount is not None and not cfg.require_mount.is_dir():
        raise BackupError(f"required mount point is not available: {cfg.require_mount}")


def _prune_tier(tier_dir: Path, prefix: str, keep: int) -> list[str]:
    if not tier_dir.is_dir() or keep < 1:
        return []
    archives = sorted(
        (p for p in tier_dir.iterdir() if p.is_file() and p.name.startswith(prefix + "-") and p.name.endswith(".age")),
        key=lambda p: p.name,
        reverse=True,
    )
    removed: list[str] = []
    for old in archives[keep:]:
        meta = old.with_suffix(old.suffix + ".json")
        # Also support <stem>.json naming convention (e.g. secondbrain-v2-2026-12-26.json)
        base_json = tier_dir / (old.name.split(".tar.")[0] + ".json")
        for victim in (old, meta, base_json):
            if victim.exists():
                victim.unlink()
        removed.append(old.name)
    return removed


def create_snapshot(
    repo_root: Path,
    cfg: BackupConfig,
    *,
    vault: Path | None = None,
    date_str: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create an age-encrypted vault snapshot under local_dir/{daily,weekly,monthly}."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    _check_mount(cfg)

    vault_dir = _resolve_vault_dir(root, vault)
    if not vault_dir.is_dir():
        raise BackupError(f"vault directory not found: {vault_dir}")
    if not cfg.recipient_file.is_file():
        raise BackupError(f"age recipient file not found: {cfg.recipient_file}")

    comp_mode, ext = _resolve_compression(cfg)
    today = dt.date.fromisoformat(date_str) if date_str else dt.date.today()
    iso_year, iso_week, _ = today.isocalendar()
    daily_name = f"{cfg.snapshot_prefix}-{today.isoformat()}{ext}"
    weekly_name = f"{cfg.snapshot_prefix}-{iso_year:04d}-W{iso_week:02d}{ext}"
    monthly_name = f"{cfg.snapshot_prefix}-{today.strftime('%Y-%m')}{ext}"

    source_files, source_bytes = _stat_tree(vault_dir, cfg.excludes)
    if source_files == 0:
        raise BackupError(f"refusing to archive empty vault: {vault_dir}")

    recipient_fp, _ = _sha256_file(cfg.recipient_file)
    recipient_fp = recipient_fp[:16]

    ig_raw = integrity_status(root)
    integrity_anchor: dict[str, Any] | None = None
    if ig_raw.get("initialized") and ig_raw.get("ok") is not False:
        integrity_anchor = {
            "chain_seq": ig_raw["chain_seq"],
            "chain_hash": ig_raw["chain_hash"],
            "snapshot_root": ig_raw["snapshot_root"],
            "files_tracked": ig_raw["files_tracked"],
        }

    if dry_run:
        dry_payload: dict[str, Any] = {
            "mode": "snapshot",
            "dry_run": True,
            "ok": True,
            "vault": str(vault_dir),
            "compression": comp_mode,
            "snapshot": daily_name,
            "weekly_snapshot": weekly_name,
            "monthly_snapshot": monthly_name,
            "source_files": source_files,
            "source_bytes": source_bytes,
            "recipient_fingerprint": recipient_fp,
            "local_dir": str(cfg.local_dir),
        }
        if integrity_anchor is not None:
            dry_payload["integrity"] = integrity_anchor
        return dry_payload

    daily_dir = cfg.local_dir / "daily"
    weekly_dir = cfg.local_dir / "weekly"
    monthly_dir = cfg.local_dir / "monthly"
    for d in (cfg.local_dir, daily_dir, weekly_dir, monthly_dir):
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass

    tmp_archive = daily_dir / f".{daily_name}.tmp.{os.getpid()}"
    tar_cmd = [cfg.tar_bin, "-cf", "-"]
    for pat in cfg.excludes:
        tar_cmd.extend(["--exclude", pat])
    tar_cmd.extend(["-C", str(vault_dir.parent), vault_dir.name])

    tar_env = dict(os.environ)
    tar_env["COPYFILE_DISABLE"] = "1"

    comp_cmd: list[str] | None = None
    if comp_mode == "zstd":
        assert cfg.zstd_bin is not None
        comp_cmd = [cfg.zstd_bin, "-q", "-c"]
    elif comp_mode == "gzip":
        comp_cmd = _gzip_cmd(decompress=False)

    age_cmd = [cfg.age_bin, "-e", "-R", str(cfg.recipient_file), "-o", str(tmp_archive)]

    tar_hasher = hashlib.sha256()
    inner_tar_bytes = 0
    tar_proc = comp_proc = age_proc = None
    stderr_dir: str | None = None
    if cfg.tmp_parent is not None:
        cfg.tmp_parent.mkdir(parents=True, exist_ok=True)
        stderr_dir = str(cfg.tmp_parent)
    try:
        with contextlib.ExitStack() as stack:
            tar_err_fh = stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))
            comp_err_fh = (
                stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))
                if comp_cmd is not None
                else None
            )
            age_err_fh = stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))

            tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE, stderr=tar_err_fh, env=tar_env)
            if comp_cmd is not None:
                comp_proc = subprocess.Popen(
                    comp_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=comp_err_fh,
                )
                age_proc = subprocess.Popen(
                    age_cmd,
                    stdin=comp_proc.stdout,
                    stdout=subprocess.DEVNULL,
                    stderr=age_err_fh,
                )
                assert comp_proc.stdout is not None
                comp_proc.stdout.close()
                downstream_stdin = comp_proc.stdin
            else:
                age_proc = subprocess.Popen(
                    age_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=age_err_fh,
                )
                downstream_stdin = age_proc.stdin

            assert tar_proc.stdout is not None and downstream_stdin is not None
            try:
                while True:
                    chunk = tar_proc.stdout.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    tar_hasher.update(chunk)
                    inner_tar_bytes += len(chunk)
                    try:
                        downstream_stdin.write(chunk)
                    except BrokenPipeError:
                        break
            finally:
                try:
                    downstream_stdin.close()
                except OSError:
                    pass
                tar_proc.stdout.close()

            tar_rc = tar_proc.wait()
            comp_rc = comp_proc.wait() if comp_proc is not None else 0
            age_rc = age_proc.wait()

            tar_err = _read_temp_stderr(tar_err_fh)
            comp_err = _read_temp_stderr(comp_err_fh)
            age_err = _read_temp_stderr(age_err_fh)

        if tar_rc != 0 or comp_rc != 0 or age_rc != 0:
            raise BackupError(
                f"backup pipeline failed (tar={tar_rc} comp={comp_rc} age={age_rc}): "
                f"{tar_err.strip()} {comp_err.strip()} {age_err.strip()}".strip()
            )
        if not tmp_archive.is_file() or tmp_archive.stat().st_size == 0:
            raise BackupError("age produced an empty archive")

        archive_sha256, archive_bytes = _sha256_file(tmp_archive)
        try:
            os.chmod(tmp_archive, 0o600)
        except OSError:
            pass

        daily_path = daily_dir / daily_name
        os.replace(tmp_archive, daily_path)
    except Exception:
        if tmp_archive.exists():
            try:
                tmp_archive.unlink()
            except OSError:
                pass
        for proc in (tar_proc, comp_proc, age_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except OSError:
                    pass
        raise

    created_at = _now_iso()
    duration_sec = round(time.perf_counter() - t0, 3)
    manifest: dict[str, Any] = {
        "version": 1,
        "created_at": created_at,
        "date": today.isoformat(),
        "snapshot": daily_name,
        "archive": f"daily/{daily_name}",
        "compression": comp_mode,
        "archive_bytes": archive_bytes,
        "archive_sha256": archive_sha256,
        "inner_tar_bytes": inner_tar_bytes,
        "inner_tar_sha256": tar_hasher.hexdigest(),
        "source_files": source_files,
        "source_bytes": source_bytes,
        "vault_name": vault_dir.name,
        "excludes": list(cfg.excludes),
        "recipient_fingerprint": recipient_fp,
        "age_version": _age_version(cfg.age_bin),
        "duration_sec": duration_sec,
    }
    if integrity_anchor is not None:
        manifest["integrity"] = integrity_anchor

    _atomic_write_json(daily_dir / (daily_name.split(".tar.")[0] + ".json"), manifest)

    # Refresh weekly and monthly tier copies atomically.
    weekly_path = weekly_dir / weekly_name
    _atomic_copy(daily_path, weekly_path)
    _atomic_write_json(
        weekly_dir / (weekly_name.split(".tar.")[0] + ".json"),
        {**manifest, "snapshot": weekly_name, "archive": f"weekly/{weekly_name}"},
    )

    monthly_path = monthly_dir / monthly_name
    _atomic_copy(daily_path, monthly_path)
    _atomic_write_json(
        monthly_dir / (monthly_name.split(".tar.")[0] + ".json"),
        {**manifest, "snapshot": monthly_name, "archive": f"monthly/{monthly_name}"},
    )

    # Atomic real-file copies for latest so rsync transfers work cleanly without broken symlinks.
    latest_archive_name = f"latest{ext}"
    _atomic_copy(daily_path, cfg.local_dir / latest_archive_name)
    _atomic_write_json(
        cfg.local_dir / "latest.json",
        {**manifest, "latest_file": latest_archive_name, "updated_at": created_at},
    )

    pruned = {
        "daily": _prune_tier(daily_dir, cfg.snapshot_prefix, cfg.retention.daily),
        "weekly": _prune_tier(weekly_dir, cfg.snapshot_prefix, cfg.retention.weekly),
        "monthly": _prune_tier(monthly_dir, cfg.snapshot_prefix, cfg.retention.monthly),
    }

    return {
        "mode": "snapshot",
        "dry_run": False,
        "ok": True,
        "archive_path": str(daily_path),
        "latest_path": str(cfg.local_dir / latest_archive_name),
        "manifest": manifest,
        "pruned": pruned,
    }


def _build_ssh_transport(remote: RemoteConfig) -> str:
    parts = [remote.ssh_bin, *remote.ssh_args]
    return " ".join(shlex.quote(p) for p in parts)


def _run_rsync(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise BackupError(f"rsync failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return proc


def sync_remote(cfg: BackupConfig, *, dry_run: bool = False) -> dict[str, Any]:
    """Mirror encrypted local snapshots to the configured remote rsync target.

    Uses empty-directory rsync pushes to create remote subdirectories so it works
    over restricted `rrsync` SSH accounts where arbitrary remote shell commands
    such as `mkdir` are blocked.
    """
    t0 = time.perf_counter()
    _check_mount(cfg)
    if cfg.remote is None or not cfg.remote.enabled:
        return {"mode": "sync", "ok": True, "skipped": True, "reason": "remote not configured"}

    remote = cfg.remote
    if not cfg.local_dir.is_dir():
        raise BackupError(f"local backup directory does not exist: {cfg.local_dir}")

    ssh_e = _build_ssh_transport(remote)
    base_flags = ["-rlpt", "-e", ssh_e]
    if dry_run:
        base_flags.insert(1, "--dry-run")

    tmp_base = str(cfg.tmp_parent) if (cfg.tmp_parent and cfg.tmp_parent.is_dir()) else str(cfg.local_dir)
    if cfg.tmp_parent:
        cfg.tmp_parent.mkdir(parents=True, exist_ok=True)
        tmp_base = str(cfg.tmp_parent)

    steps: list[dict[str, Any]] = []
    verified = False

    with tempfile.TemporaryDirectory(prefix="sb-backup-sync-", dir=tmp_base) as td:
        td_path = Path(td)
        empty_dir = td_path / "empty"
        empty_dir.mkdir()
        latest_stage = td_path / "latest"
        latest_stage.mkdir()

        for p in sorted(cfg.local_dir.iterdir()):
            if p.is_file() and (p.name == "latest.json" or p.name.startswith("latest.tar.")):
                shutil.copy2(p, latest_stage / p.name)

        # 1. Ensure remote directory structure via rrsync-compatible empty dir sync.
        for sub in ("", "/daily", "/weekly", "/monthly"):
            dest = f"{remote.target}:{remote.remote_dir}{sub}/"
            cmd = [remote.rsync_bin, *base_flags, f"{empty_dir}/", dest]
            _run_rsync(cmd)
            steps.append({"label": f"ensure{sub or '/root'}", "dest": dest})

        # 2. Mirror daily / weekly / monthly tiers.
        for tier in ("daily", "weekly", "monthly"):
            local_tier = cfg.local_dir / tier
            if not local_tier.is_dir():
                continue
            dest = f"{remote.target}:{remote.remote_dir}/{tier}/"
            flags = list(base_flags)
            if remote.delete_remote:
                flags.insert(1, "--delete")
            cmd = [remote.rsync_bin, *flags, f"{local_tier}/", dest]
            _run_rsync(cmd)
            steps.append({"label": f"mirror-{tier}", "dest": dest})

        # 3. Upload latest.json and latest.tar.*.age to remote root without --delete.
        if any(latest_stage.iterdir()):
            dest = f"{remote.target}:{remote.remote_dir}/"
            cmd = [remote.rsync_bin, *base_flags, f"{latest_stage}/", dest]
            _run_rsync(cmd)
            steps.append({"label": "upload-latest", "dest": dest})

        # 4. Verify zero pending drift via rsync dry-run itemize-changes.
        if remote.verify_remote and not dry_run:
            pending_diffs: list[str] = []
            for tier in ("daily", "weekly", "monthly"):
                local_tier = cfg.local_dir / tier
                if not local_tier.is_dir():
                    continue
                dest = f"{remote.target}:{remote.remote_dir}/{tier}/"
                v_flags = ["-rlptn", "--itemize-changes", "-e", ssh_e]
                if remote.delete_remote:
                    v_flags.insert(1, "--delete")
                proc = _run_rsync([remote.rsync_bin, *v_flags, f"{local_tier}/", dest])
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if line and not line.startswith(".d"):
                        pending_diffs.append(f"{tier}: {line}")
            if any(latest_stage.iterdir()):
                dest = f"{remote.target}:{remote.remote_dir}/"
                proc = _run_rsync([remote.rsync_bin, "-rlptn", "--itemize-changes", "-e", ssh_e, f"{latest_stage}/", dest])
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if line and not line.startswith(".d"):
                        pending_diffs.append(f"latest: {line}")
            if pending_diffs:
                raise BackupError(f"remote sync verification detected drift: {pending_diffs[:5]}")
            verified = True

    return {
        "mode": "sync",
        "dry_run": dry_run,
        "ok": True,
        "target": remote.target,
        "remote_dir": remote.remote_dir,
        "verified": verified,
        "steps": steps,
        "duration_sec": round(time.perf_counter() - t0, 3),
    }


def verify_archive(
    archive_path: Path,
    *,
    identity_file: Path,
    age_bin: str,
    zstd_bin: str | None = None,
    tar_bin: str = "/usr/bin/tar",
    tmp_parent: Path | None = None,
    manifest_path: Path | None = None,
    keep_dir: bool = False,
) -> dict[str, Any]:
    """Decrypt and extract an archive into an isolated sandbox and verify hashes."""
    t0 = time.perf_counter()
    archive = Path(archive_path).expanduser().resolve()
    identity = Path(identity_file).expanduser().resolve()
    if not archive.is_file():
        raise BackupError(f"archive not found: {archive}")
    if not identity.is_file():
        raise BackupError(f"identity file not found: {identity}")

    comp_mode = _compression_from_archive_name(archive)
    if comp_mode == "zstd":
        zstd_resolved = zstd_bin or find_binary("zstd")
        if not zstd_resolved:
            raise BackupError("zstd binary required to verify .tar.zst.age archive")
        decomp_cmd: list[str] | None = [zstd_resolved, "-d", "-q", "-c"]
    elif comp_mode == "gzip":
        decomp_cmd = _gzip_cmd(decompress=True)
    else:
        decomp_cmd = None
    if tar_bin == "/usr/bin/tar" and not Path(tar_bin).is_file():
        tar_bin = find_binary("tar") or tar_bin

    # Locate optional sibling manifest JSON.
    manifest: dict[str, Any] | None = None
    cand_manifest = manifest_path
    if cand_manifest is None:
        if archive.name.startswith("latest.tar."):
            c = archive.parent / "latest.json"
            if c.is_file():
                cand_manifest = c
        else:
            c = archive.parent / (archive.name.split(".tar.")[0] + ".json")
            if c.is_file():
                cand_manifest = c
    if cand_manifest is not None and Path(cand_manifest).is_file():
        manifest = json.loads(Path(cand_manifest).read_text(encoding="utf-8"))

    actual_archive_sha, actual_archive_bytes = _sha256_file(archive)
    if manifest is not None:
        if manifest.get("archive_sha256") and manifest["archive_sha256"] != actual_archive_sha:
            raise BackupError(
                f"archive SHA-256 mismatch: expected {manifest['archive_sha256']}, got {actual_archive_sha}"
            )
        if manifest.get("archive_bytes") is not None and int(manifest["archive_bytes"]) != actual_archive_bytes:
            raise BackupError(
                f"archive size mismatch: expected {manifest['archive_bytes']}, got {actual_archive_bytes}"
            )

    if tmp_parent is not None:
        tmp_parent.mkdir(parents=True, exist_ok=True)
    sandbox = Path(tempfile.mkdtemp(prefix="sb-restore-verify-", dir=str(tmp_parent) if tmp_parent else None))
    age_proc = decomp_proc = tar_proc = None
    tar_hasher = hashlib.sha256()
    inner_tar_bytes = 0
    stderr_dir = str(tmp_parent) if tmp_parent else None
    try:
        with contextlib.ExitStack() as stack:
            age_err_fh = stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))
            decomp_err_fh = (
                stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))
                if decomp_cmd is not None
                else None
            )
            tar_err_fh = stack.enter_context(tempfile.TemporaryFile(dir=stderr_dir))

            age_proc = subprocess.Popen(
                [age_bin, "-d", "-i", str(identity), str(archive)],
                stdout=subprocess.PIPE,
                stderr=age_err_fh,
            )
            if decomp_cmd is not None:
                decomp_proc = subprocess.Popen(
                    decomp_cmd,
                    stdin=age_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=decomp_err_fh,
                )
                assert age_proc.stdout is not None
                age_proc.stdout.close()
                tar_source = decomp_proc.stdout
            else:
                tar_source = age_proc.stdout

            tar_proc = subprocess.Popen(
                [tar_bin, "-xf", "-", "-C", str(sandbox)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=tar_err_fh,
            )
            assert tar_source is not None and tar_proc.stdin is not None
            try:
                while True:
                    chunk = tar_source.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    tar_hasher.update(chunk)
                    inner_tar_bytes += len(chunk)
                    try:
                        tar_proc.stdin.write(chunk)
                    except BrokenPipeError:
                        break
            finally:
                try:
                    tar_proc.stdin.close()
                except OSError:
                    pass
                tar_source.close()

            tar_rc = tar_proc.wait()
            decomp_rc = decomp_proc.wait() if decomp_proc is not None else 0
            age_rc = age_proc.wait()

            tar_err = _read_temp_stderr(tar_err_fh)
            decomp_err = _read_temp_stderr(decomp_err_fh)
            age_err = _read_temp_stderr(age_err_fh)

        if age_rc != 0 or decomp_rc != 0 or tar_rc != 0:
            raise BackupError(
                f"restore verification failed (age={age_rc} decomp={decomp_rc} tar={tar_rc}): "
                f"{age_err.strip()} {decomp_err.strip()} {tar_err.strip()}".strip()
            )

        inner_tar_sha = tar_hasher.hexdigest()
        extracted_files, extracted_bytes = _stat_tree(sandbox, [])
        if extracted_files == 0:
            raise BackupError("restore verification extracted 0 files")

        if manifest is not None:
            if manifest.get("inner_tar_sha256") and manifest["inner_tar_sha256"] != inner_tar_sha:
                raise BackupError(
                    f"inner tar SHA-256 mismatch: expected {manifest['inner_tar_sha256']}, got {inner_tar_sha}"
                )
            if manifest.get("inner_tar_bytes") is not None and int(manifest["inner_tar_bytes"]) != inner_tar_bytes:
                raise BackupError(
                    f"inner tar size mismatch: expected {manifest['inner_tar_bytes']}, got {inner_tar_bytes}"
                )
            if manifest.get("source_files") is not None and int(manifest["source_files"]) != extracted_files:
                raise BackupError(
                    f"extracted file count mismatch: expected {manifest['source_files']}, got {extracted_files}"
                )

        return {
            "mode": "verify",
            "ok": True,
            "archive": str(archive),
            "compression": comp_mode,
            "archive_bytes": actual_archive_bytes,
            "archive_sha256": actual_archive_sha,
            "inner_tar_bytes": inner_tar_bytes,
            "inner_tar_sha256": inner_tar_sha,
            "extracted_files": extracted_files,
            "extracted_bytes": extracted_bytes,
            "manifest_verified": manifest is not None,
            "sandbox_cleaned": not keep_dir,
            "sandbox_dir": str(sandbox) if keep_dir else None,
            "duration_sec": round(time.perf_counter() - t0, 3),
        }
    finally:
        for proc in (age_proc, decomp_proc, tar_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except OSError:
                    pass
        if not keep_dir:
            shutil.rmtree(sandbox, ignore_errors=True)


def run_backup(
    repo_root: Path,
    cfg: BackupConfig,
    *,
    vault: Path | None = None,
    date_str: str | None = None,
    skip_sync: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run snapshot + optional remote sync and update `.runtime/state/backup_status.json`."""
    root = repo_root_of(repo_root)
    started_at = _now_iso()
    try:
        snap = create_snapshot(root, cfg, vault=vault, date_str=date_str, dry_run=dry_run)
        if skip_sync or cfg.remote is None or not cfg.remote.enabled:
            sync_res: dict[str, Any] = {
                "mode": "sync",
                "ok": True,
                "skipped": True,
                "verified": False,
            }
        else:
            sync_res = sync_remote(cfg, dry_run=dry_run)

        result = {
            "mode": "run",
            "ok": True,
            "dry_run": dry_run,
            "started_at": started_at,
            "finished_at": _now_iso(),
            "snapshot": snap,
            "sync": sync_res,
        }
        if not dry_run:
            m = snap["manifest"]
            _atomic_write_json(
                status_path(root),
                {
                    "ok": True,
                    "last_run": result["finished_at"],
                    "snapshot": m["snapshot"],
                    "archive_bytes": m["archive_bytes"],
                    "archive_sha256": m["archive_sha256"],
                    "source_files": m["source_files"],
                    "source_bytes": m["source_bytes"],
                    "compression": m["compression"],
                    "remote_enabled": bool(cfg.remote and cfg.remote.enabled and not skip_sync),
                    "remote_verified": bool(sync_res.get("verified")),
                    "error": None,
                },
            )
        return result
    except Exception as exc:
        if not dry_run:
            _atomic_write_json(
                status_path(root),
                {
                    "ok": False,
                    "last_run": _now_iso(),
                    "remote_enabled": bool(cfg.remote and cfg.remote.enabled and not skip_sync),
                    "remote_verified": False,
                    "error": str(exc),
                },
            )
        raise
