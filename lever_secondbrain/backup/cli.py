"""CLI for encrypted SecondBrain vault backup, remote sync, and restore verification.

Usage:
  python3 -m lever_secondbrain.backup.cli run [--config PATH] [--root PATH] [--vault PATH] [--skip-sync] [--dry-run] [--json]
  python3 -m lever_secondbrain.backup.cli snapshot [--config PATH] [--root PATH] [--vault PATH] [--dry-run] [--json]
  python3 -m lever_secondbrain.backup.cli sync [--config PATH] [--root PATH] [--dry-run] [--json]
  python3 -m lever_secondbrain.backup.cli verify --archive PATH --identity PATH [--config PATH] [--tmp-parent PATH] [--json]
  python3 -m lever_secondbrain.backup.cli status [--root PATH] [--json]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from lever_secondbrain.backup.config import BackupConfigError, default_config_path, find_binary, load_backup_config
from lever_secondbrain.backup.core import BackupError, create_snapshot, load_backup_status, run_backup, sync_remote, verify_archive
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio


def _emit(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    mode = payload.get("mode", "status")
    if mode == "run":
        m = payload["snapshot"].get("manifest") or payload["snapshot"]
        sync = payload.get("sync") or {}
        print(
            f"BACKUP_OK snapshot={m.get('snapshot')} bytes={m.get('archive_bytes', '-')} "
            f"files={m.get('source_files', '-')} remote_verified={sync.get('verified', False)}"
        )
    elif mode == "verify":
        print(
            f"VERIFY_OK archive={Path(payload['archive']).name} files={payload['extracted_files']} "
            f"manifest_verified={payload['manifest_verified']} sha256={payload['archive_sha256'][:16]}"
        )
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="SecondBrain encrypted cold backup & restore verification")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--config", type=Path, default=None, help="Path to backup.toml (default: .runtime/backup.toml)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="Path to backup.toml (default: .runtime/backup.toml)")

    p_run = sub.add_parser("run", help="Create encrypted snapshot and mirror to configured remote")
    common(p_run)
    p_run.add_argument("--vault", type=Path, default=None)
    p_run.add_argument("--date", default=None, help="Snapshot date YYYY-MM-DD (default: today)")
    p_run.add_argument("--skip-sync", action="store_true", help="Create local snapshot only")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--json", action="store_true", dest="as_json")

    p_snap = sub.add_parser("snapshot", help="Create local encrypted snapshot only")
    common(p_snap)
    p_snap.add_argument("--vault", type=Path, default=None)
    p_snap.add_argument("--date", default=None)
    p_snap.add_argument("--dry-run", action="store_true")
    p_snap.add_argument("--json", action="store_true", dest="as_json")

    p_sync = sub.add_parser("sync", help="Mirror local encrypted snapshots to configured remote")
    common(p_sync)
    p_sync.add_argument("--dry-run", action="store_true")
    p_sync.add_argument("--json", action="store_true", dest="as_json")

    p_ver = sub.add_parser("verify", help="Decrypt and verify an archive inside an isolated sandbox")
    common(p_ver)
    p_ver.add_argument("--archive", type=Path, required=True, help="Path to .tar.*.age archive")
    p_ver.add_argument("--identity", type=Path, required=True, help="Path to age private identity file (never printed)")
    p_ver.add_argument("--manifest", type=Path, default=None, help="Optional manifest JSON override")
    p_ver.add_argument("--age-bin", default=None, help="Optional age binary path override")
    p_ver.add_argument("--zstd-bin", default=None, help="Optional zstd binary path override")
    p_ver.add_argument("--tmp-parent", type=Path, default=None, help="Parent directory for isolated restore sandbox")
    p_ver.add_argument("--keep", action="store_true", help="Keep extracted sandbox directory (default: delete)")
    p_ver.add_argument("--json", action="store_true", dest="as_json")

    p_st = sub.add_parser("status", help="Show local backup config & last run status")
    common(p_st)
    p_st.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    root = repo_root_of(args.root)

    try:
        if args.cmd == "status":
            cfg_path = args.config.expanduser().resolve() if args.config else default_config_path(root)
            out = {
                "mode": "status",
                "configured": cfg_path.is_file(),
                "config_path": str(cfg_path),
                "status": load_backup_status(root),
            }
            _emit(out, args.as_json)
            return 0

        if args.cmd == "verify":
            cfg_age = args.age_bin
            cfg_zstd = args.zstd_bin
            cfg_tar = shutil.which("tar") or "/usr/bin/tar"
            cfg_tmp = args.tmp_parent
            cfg_file = args.config or default_config_path(root)
            if Path(cfg_file).is_file():
                cfg = load_backup_config(root, Path(cfg_file))
                cfg_age = cfg_age or cfg.age_bin
                cfg_zstd = cfg_zstd or cfg.zstd_bin
                cfg_tar = cfg.tar_bin
                cfg_tmp = cfg_tmp or cfg.tmp_parent
            age_resolved = cfg_age or find_binary("age")
            if not age_resolved:
                raise BackupConfigError("age binary not found; pass --age-bin or configure .runtime/backup.toml")
            out = verify_archive(
                args.archive,
                identity_file=args.identity,
                age_bin=age_resolved,
                zstd_bin=cfg_zstd,
                tar_bin=cfg_tar,
                tmp_parent=cfg_tmp,
                manifest_path=args.manifest,
                keep_dir=args.keep,
            )
            _emit(out, args.as_json)
            return 0

        cfg = load_backup_config(root, args.config)
        if args.cmd == "snapshot":
            out = create_snapshot(root, cfg, vault=args.vault, date_str=args.date, dry_run=args.dry_run)
        elif args.cmd == "sync":
            out = sync_remote(cfg, dry_run=args.dry_run)
        elif args.cmd == "run":
            out = run_backup(root, cfg, vault=args.vault, date_str=args.date, skip_sync=args.skip_sync, dry_run=args.dry_run)
        else:
            raise BackupConfigError(f"unknown command: {args.cmd}")
        _emit(out, args.as_json)
        return 0
    except BackupConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
