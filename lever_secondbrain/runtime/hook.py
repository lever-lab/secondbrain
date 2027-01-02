#!/usr/bin/env python3
"""Lightweight, strictly read-only SessionStart hook for SecondBrain (stdlib only).

Packaged inside ``lever_secondbrain`` so wheel/pipx/uv installs can invoke
``secondbrain hook`` without needing ``scripts/hook_session_start.py``.

Outputs ONLY the 3-item startup whitelist:
  1. Dynamic capability one-liner manifest
  2. Active live preferences (live-brief)
  3. Pinned cognition/assets brief (pinned-brief)

Hard guarantees:
  - Strictly read-only (zero disk writes, even when ``.runtime/`` is writable).
  - Non-blocking fault tolerance: if ``--require-mount``, ``--root``, or vault is
    missing, unreadable, or raises any OSError/exception, emits empty output
    (``""`` in plain mode, ``"{}"`` in json/agy mode) and exits with code ``0``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from lever_secondbrain.runtime.paths import repo_root_of, text_config
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

# quota-ok: physical SessionStart prompt-cache token budget (~400 tokens)
SESSION_START_MAX_CHARS = 2000


def _emit(text: str, fmt: str) -> None:
    if fmt == "json":
        payload = {"additionalContext": text} if text else {}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    elif fmt == "agy":
        payload = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    elif text:
        sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _resolve_vault_dir(root: Path, vault: Path | None) -> Path:
    if vault is not None:
        return vault.resolve()
    cfg = text_config(root)
    vault_rel = str(cfg.get("vault") or "vault").rstrip("/")
    return (root / vault_rel).resolve()


def build_session_start_text(
    *,
    root: Path,
    vault: Path | None = None,
    require_mount: Path | None = None,
    max_chars: int = SESSION_START_MAX_CHARS,
) -> str:
    """Return bounded 3-item startup orientation text or empty string on any skip/error."""
    try:
        if require_mount is not None and not require_mount.exists():
            return ""
        if not root.is_dir():
            return ""
        vault_dir = _resolve_vault_dir(root, vault)
        if not vault_dir.is_dir():
            return ""

        from lever_secondbrain.recall import service as RS

        data = RS.brief(root, vault=vault, record_audit=False)
        return RS.format_brief_text(data, max_chars=max_chars).strip()
    except Exception:
        return ""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="secondbrain hook",
        description="Read-only SecondBrain SessionStart orientation hook",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository/workspace root override (default: $SECONDBRAIN_ROOT, $SB_REPO_ROOT, or CWD/checkout)",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault directory override (default: $SB_VAULT or paths.toml)",
    )
    parser.add_argument(
        "--require-mount",
        type=Path,
        default=None,
        help="Optional mount/directory path that must exist; exits 0 silently if absent",
    )
    parser.add_argument(
        "--format",
        choices=("plain", "json", "agy"),
        default="plain",
        help="Output format: 'plain' text, 'json' ({'additionalContext': ...}), or 'agy' ({'injectSteps': [...]})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    fmt = "plain"
    try:
        args = _build_parser().parse_args(argv)
        fmt = args.format
        env_root = (
            os.environ.get("SECONDBRAIN_ROOT", "").strip()
            or os.environ.get("SB_REPO_ROOT", "").strip()
        )
        env_vault = os.environ.get("SB_VAULT", "").strip()
        env_mount = os.environ.get("SB_REQUIRE_MOUNT", "").strip()

        if args.root is not None:
            root = args.root.expanduser().resolve()
        elif env_root:
            root = Path(env_root).expanduser().resolve()
        else:
            root = repo_root_of(None)
        vault = (
            args.vault
            if args.vault is not None
            else (Path(env_vault).expanduser() if env_vault else None)
        )
        require_mount = (
            args.require_mount
            if args.require_mount is not None
            else (Path(env_mount).expanduser() if env_mount else None)
        )
        text = build_session_start_text(root=root, vault=vault, require_mount=require_mount)
        _emit(text, fmt)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        _emit("", fmt)
    except Exception:
        _emit("", fmt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
