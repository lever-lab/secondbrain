"""Two-plane vault path resolver (stdlib only, Python 3.9+).

All modules resolve configured paths through here so a Chinese private vault
layout (`.runtime/paths.local.toml`) keeps working while the open-source
templates default to English names.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from lever_secondbrain.capture.writer import load_paths_config, load_stream_configs


DEFAULTS = {
    "principles_layer": "vault/00-principles",
    "spaces": "vault/02-spaces",
    "state": "vault/02-spaces/state",
    "cognition": "vault/02-spaces/cognition",
    "knowledge": "vault/02-spaces/knowledge",
    "safeguards": "vault/02-spaces/safeguards",
    "leverage": "vault/02-spaces/leverage",
    "assets": "vault/02-spaces/assets",
    "views": "vault/02-spaces/state",
}

ZH_PRINCIPLES_DIR_NAME = "00-\u539f\u5219\u5c42"
EN_PRINCIPLES_DIR_NAME = "00-principles"
ZH_LIVE_NOTES_DIR_NAME = "\u6d3b\u5907\u5fd8\u5f55"
EN_LIVE_NOTES_DIR_NAME = "live-notes"

DEFAULT_SUBSTORES = {
    "dialogue": "dialogue",
    "diaries_articles": "writings",
    "books_large_files": "references",
    "device_health": "device-health",
}


def bundled_templates_dir() -> Path:
    """Return the wheel-bundled templates directory (`lever_secondbrain/_templates`)."""
    return Path(__file__).resolve().parents[1] / "_templates"


def _is_installed_wheel() -> bool:
    """True when running from an installed wheel without a sibling `templates/vault` checkout."""
    pkg_dir = Path(__file__).resolve().parents[1]
    checkout_root = pkg_dir.parent
    return not (checkout_root / "templates" / "vault").is_dir() and (pkg_dir / "_templates" / "vault").is_dir()


def _is_editable_install() -> bool:
    """True when running from a source checkout installed in editable mode (PEP 660 or .egg-link)."""
    if _is_installed_wheel():
        return False
    checkout_root = Path(__file__).resolve().parents[2].resolve()
    try:
        import importlib.metadata as importlib_metadata

        for dist in importlib_metadata.distributions():
            try:
                name = str(dist.metadata["Name"] or "").strip().lower().replace("_", "-")
            except Exception:
                name = ""
            if name != "lever-secondbrain":
                continue
            try:
                raw_direct = dist.read_text("direct_url.json")
                if raw_direct:
                    info = json.loads(raw_direct)
                    if isinstance(info, dict) and isinstance(info.get("dir_info"), dict) and info["dir_info"].get("editable"):
                        return True
            except Exception:
                pass
            dist_path = getattr(dist, "_path", None)
            if dist_path is not None:
                try:
                    Path(dist_path).resolve().relative_to(checkout_root)
                except (OSError, ValueError):
                    return True
    except Exception:
        pass

    for entry in sys.path:
        if not entry:
            continue
        try:
            p = Path(entry)
            if (p / "lever-secondbrain.egg-link").is_file():
                return True
            if any(p.glob("__editable__*lever_secondbrain*")):
                return True
        except OSError:
            continue
    return False


def _is_initialized_workspace(path: Path) -> bool:
    return (
        (path / ".runtime").is_dir()
        or (path / "vault" / "01-memory").is_dir()
        or (path / "vault" / "00-principles").is_dir()
        or (path / "lever_secondbrain" / "paths.toml").is_file()
    )


def _is_console_script_invocation() -> bool:
    argv0 = sys.argv[0] if sys.argv else ""
    if not argv0:
        return False
    return Path(argv0).name.lower().startswith("secondbrain")


def resolve_template_path(repo_root: Path | None, *parts: str) -> Path | None:
    """Resolve a template path across repo checkout, package checkout, and wheel bundle."""
    candidates: list[Path] = []
    if repo_root is not None:
        candidates.append(repo_root.resolve() / "templates" / Path(*parts))
    checkout_root = Path(__file__).resolve().parents[2]
    candidates.append(checkout_root / "templates" / Path(*parts))
    candidates.append(bundled_templates_dir() / Path(*parts))
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def repo_root_of(root: Path | None = None) -> Path:
    if root is not None:
        return root.resolve()
    for var in ("SECONDBRAIN_ROOT", "SB_REPO_ROOT"):
        env_root = os.environ.get(var, "").strip()
        if env_root:
            return Path(env_root).expanduser().resolve()
    if _is_installed_wheel():
        return Path.cwd().resolve()
    checkout_root = Path(__file__).resolve().parents[2].resolve()
    cwd = Path.cwd().resolve()
    if cwd == checkout_root:
        return checkout_root
    try:
        cwd.relative_to(checkout_root)
        is_subdir = True
    except ValueError:
        is_subdir = False
    if is_subdir:
        return cwd if _is_initialized_workspace(cwd) else checkout_root
    if _is_initialized_workspace(cwd):
        return cwd
    if _is_editable_install() and _is_console_script_invocation():
        return cwd
    return checkout_root


def text_config(repo_root: Path | None = None) -> dict:
    return load_paths_config(repo_root_of(repo_root)).get("text", {}) or {}


def _vault_root(cfg: dict) -> str:
    return str(cfg.get("vault") or "vault").rstrip("/")


def _under_vault(value: Path, vault_root: str) -> Path | None:
    parts = value.parts
    root_parts = Path(vault_root).parts
    if len(parts) > len(root_parts) and parts[:len(root_parts)] == root_parts:
        return Path(*parts[len(root_parts):])
    return None


def resolve_text_dir(
    repo_root: Path | None,
    key: str,
    default: str | None = None,
    vault: Path | None = None,
) -> Path:
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    value = str(cfg.get(key) or DEFAULTS.get(key) or default or "")
    configured = Path(value)
    if vault is not None:
        rel = _under_vault(configured, _vault_root(cfg))
        return (vault.resolve() / (rel if rel is not None else Path(configured.name))).resolve()
    return (root / configured).resolve()


def resolve_text_file(
    repo_root: Path | None,
    key: str,
    default: str,
    vault: Path | None = None,
) -> Path:
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    value = Path(str(cfg.get(key) or default))
    if vault is not None:
        rel = _under_vault(value, _vault_root(cfg))
        return (vault.resolve() / (rel if rel is not None else Path(value.name))).resolve()
    return (root / value).resolve()


def principles_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    """Resolve the read-only 00-principles layer directory (English or localized Chinese)."""
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    candidate = resolve_text_dir(root, "principles_layer", DEFAULTS["principles_layer"], vault)
    if candidate.is_dir():
        return candidate
    if cfg.get("principles"):
        by_file = resolve_text_file(
            root,
            "principles",
            "vault/00-principles/00-personal-principles.md",
            vault,
        ).parent
        if by_file.is_dir():
            return by_file
    vbase = vault.resolve() if vault is not None else (root / _vault_root(cfg)).resolve()
    for folder in (ZH_PRINCIPLES_DIR_NAME, EN_PRINCIPLES_DIR_NAME):
        alt = (vbase / folder).resolve()
        if alt.is_dir():
            return alt
    return candidate


def spaces_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "spaces", DEFAULTS["spaces"], vault)


def state_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "state", DEFAULTS["state"], vault)


def live_notes_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    """Resolve the mutable live-notes mirror directory under the state space."""
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    if cfg.get("live_notes"):
        return resolve_text_dir(root, "live_notes", None, vault)
    sdir = state_dir(root, vault)
    zh_dir = (sdir / ZH_LIVE_NOTES_DIR_NAME).resolve()
    en_dir = (sdir / EN_LIVE_NOTES_DIR_NAME).resolve()
    if zh_dir.is_dir():
        return zh_dir
    if en_dir.is_dir():
        return en_dir
    return zh_dir if not sdir.name.isascii() else en_dir


def cognition_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "cognition", DEFAULTS["cognition"], vault)


def knowledge_space_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "knowledge", DEFAULTS["knowledge"], vault)


def safeguards_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    # Prefer the canonical `safeguards` key; accept the legacy `pitfalls` key.
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    if cfg.get("safeguards"):
        return resolve_text_dir(root, "safeguards", DEFAULTS["safeguards"], vault)
    if cfg.get("pitfalls"):
        configured = Path(str(cfg["pitfalls"]))
        if vault is not None:
            rel = _under_vault(configured, _vault_root(cfg))
            return (vault.resolve() / (rel if rel is not None else Path(configured.name))).resolve()
        return (root / configured).resolve()
    return resolve_text_dir(root, "safeguards", DEFAULTS["safeguards"], vault)


def leverage_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "leverage", DEFAULTS["leverage"], vault)


def assets_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "assets", DEFAULTS["assets"], vault)


def views_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    cfg = text_config(root)
    if cfg.get("views"):
        return resolve_text_dir(root, "views", DEFAULTS["views"], vault)
    return state_dir(root, vault)


def memory_dir(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    return resolve_text_dir(repo_root, "memory", "vault/01-memory", vault)


def stream_dirs(repo_root: Path | None = None, vault: Path | None = None) -> dict[str, Path]:
    """Resolve core and local DIY 01-memory stream directories."""
    root = repo_root_of(repo_root)
    memory = memory_dir(root, vault)
    configs = load_stream_configs(memory, root)
    return {key: memory / str(meta["dir"]) for key, meta in configs.items()}


def substore_dirs(repo_root: Path | None = None, vault: Path | None = None) -> dict[str, Path]:
    """Backward-compatible accessor for legacy [substores] mappings.

    Honors explicit `[substores]` entries in `.runtime/paths.local.toml` when
    present; otherwise derives paths from the unified `[streams]` section.
    """
    root = repo_root_of(repo_root)
    full_cfg = load_paths_config(root)
    cfg = full_cfg.get("substores", {}) or {}
    streams = full_cfg.get("streams", {}) or {}
    memory = memory_dir(root, vault)
    stream_fallbacks = {
        "dialogue": str(streams.get("dialogue") or DEFAULT_SUBSTORES["dialogue"]),
        "diaries_articles": str(streams.get("writing") or DEFAULT_SUBSTORES["diaries_articles"]),
        "books_large_files": str(streams.get("reference") or DEFAULT_SUBSTORES["books_large_files"]),
        "device_health": str(streams.get("device") or streams.get("health") or DEFAULT_SUBSTORES["device_health"]),
    }
    out: dict[str, Path] = {}
    for key, fallback in stream_fallbacks.items():
        out[key] = memory / str(cfg.get(key) or fallback)
    for key, value in cfg.items():
        if isinstance(key, str) and isinstance(value, str) and key not in out:
            out[key] = memory / value
    return out
