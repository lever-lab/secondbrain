"""Connection settings loader (stdlib only).

Priority: CLI flags > environment variables > local gitignored .runtime/hub.toml > defaults.
Keys: hub_url, read_token, ingest_token, machine_id.
"""

from __future__ import annotations

import os
from .toml_compat import load_toml_file
from pathlib import Path
from typing import Mapping

KEYS = ("hub_url", "read_token", "ingest_token", "machine_id")
ENV_NAMES = {
    "hub_url": "SECONDBRAIN_HUB_URL",
    "read_token": "SECONDBRAIN_READ_TOKEN",
    "ingest_token": "SECONDBRAIN_INGEST_TOKEN",
    "machine_id": "SECONDBRAIN_MACHINE_ID",
}


def config_path(repo_root: Path | None = None) -> Path:
    root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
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
