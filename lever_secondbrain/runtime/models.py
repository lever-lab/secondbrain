"""Unified external model configuration loader (stdlib only, Python 3.9+).

One gitignored local file, `<repo>/.runtime/models.env`, configures every layer that
calls an external OpenAI-compatible model (see docs/zh-CN/MODEL_CONFIG.md).

Slots:
  default  SB_MODEL_DEFAULT_BASE / SB_MODEL_DEFAULT_KEY / SB_MODEL_DEFAULT_MODEL
           (optional SB_MODEL_DEFAULT_HEADERS JSON object; supports {uuid} placeholder)
  quality  SB_MODEL_QUALITY_BASE / SB_MODEL_QUALITY_KEY / SB_MODEL_QUALITY_MODEL
           (optional SB_MODEL_QUALITY_HEADERS JSON object; each missing quality field
           falls back to the default slot)

Precedence for a slot field: process environment > models.env file.
The caller never has to source the file. Secret values are never printed by this module.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

MODELS_ENV_REL = Path(".runtime") / "models.env"
TIERS = ("default", "quality")
FIELDS = ("base", "key", "model")
# Accepted spellings inside the file or environment for each slot field.
ALIASES = {
    ("default", "base"): ("SB_MODEL_DEFAULT_BASE", "SB_MODEL_DEFAULT_API_BASE"),
    ("default", "key"): ("SB_MODEL_DEFAULT_KEY", "SB_MODEL_DEFAULT_API_KEY"),
    ("default", "model"): ("SB_MODEL_DEFAULT_MODEL",),
    ("default", "headers"): ("SB_MODEL_DEFAULT_HEADERS",),
    ("quality", "base"): ("SB_MODEL_QUALITY_BASE", "SB_MODEL_QUALITY_API_BASE"),
    ("quality", "key"): ("SB_MODEL_QUALITY_KEY", "SB_MODEL_QUALITY_API_KEY"),
    ("quality", "model"): ("SB_MODEL_QUALITY_MODEL",),
    ("quality", "headers"): ("SB_MODEL_QUALITY_HEADERS",),
}
_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


class ModelConfigError(RuntimeError):
    pass


def parse_headers_json(raw: str, *, label: str = "SB_MODEL_*_HEADERS") -> dict[str, str]:
    """Parse an optional JSON object of custom HTTP request headers."""
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ModelConfigError(f"invalid JSON in {label}: {exc}") from None
    if not isinstance(parsed, dict):
        raise ModelConfigError(f"{label} must be a JSON object of string header key/value pairs")
    headers: dict[str, str] = {}
    for k, v in parsed.items():
        if not isinstance(k, str) or not k.strip():
            raise ModelConfigError(f"{label} contains an empty or non-string header name")
        if v is None or isinstance(v, (dict, list)):
            raise ModelConfigError(f"{label}[{k!r}] must be a scalar header value")
        name = k.strip()
        val = str(v)
        if "\r" in name or "\n" in name or "\r" in val or "\n" in val:
            raise ModelConfigError(f"{label}[{k!r}] must not contain CR/LF characters")
        headers[name] = val
    return headers


def render_custom_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Expand per-request placeholders (currently ``{uuid}``) in custom headers."""
    if not headers:
        return {}
    req_uuid = uuid.uuid4().hex
    rendered: dict[str, str] = {}
    for k, v in headers.items():
        rendered[str(k)] = str(v).replace("{uuid}", req_uuid)
    return rendered


@dataclass(frozen=True)
class ModelSettings:
    tier: str
    base: str
    key: str
    model: str
    sources: dict
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def key_present(self) -> bool:
        return bool(self.key)

    def public(self) -> dict:
        """Non-secret summary safe to print."""
        host = re.sub(r"^https?://", "", self.base).split("/", 1)[0]
        return {
            "tier": self.tier,
            "base": self.base,
            "host": host,
            "model": self.model,
            "key_present": self.key_present,
            "custom_header_keys": sorted(self.headers.keys()),
            "sources": dict(self.sources),
        }


def repo_root_of(root: Path | None) -> Path:
    return (root or Path(__file__).resolve().parents[2]).resolve()


def models_env_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / MODELS_ENV_REL


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    # Strip an unquoted trailing comment.
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE_RE.match(line)
        if not m:
            continue
        values[m.group(1)] = _unquote(m.group(2))
    return values


def load_models_file(repo_root: Path | None = None) -> dict[str, str]:
    path = models_env_path(repo_root)
    if not path.is_file():
        return {}
    try:
        return parse_env_text(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def _lookup(names: tuple, env: Mapping[str, str], file_values: Mapping[str, str]) -> tuple[str, str]:
    for name in names:
        value = (env.get(name) or "").strip()
        if value:
            return value, "env:" + name
    for name in names:
        value = (file_values.get(name) or "").strip()
        if value:
            return value, "file:" + name
    return "", ""


def resolve_tier(
    tier: str = "default",
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    file_values: Mapping[str, str] | None = None,
) -> ModelSettings:
    if tier not in TIERS:
        raise ModelConfigError(f"unknown model tier: {tier}")
    env = os.environ if environ is None else environ
    fv = load_models_file(repo_root) if file_values is None else file_values
    resolved: dict[str, str] = {}
    sources: dict[str, str] = {}
    for field_name in FIELDS:
        value, source = _lookup(ALIASES[(tier, field_name)], env, fv)
        if not value and tier == "quality":
            value, source = _lookup(ALIASES[("default", field_name)], env, fv)
            if value:
                source += " (quality falls back to default)"
        resolved[field_name] = value
        sources[field_name] = source or "unset"
    hdr_raw, hdr_src = _lookup(ALIASES[(tier, "headers")], env, fv)
    if not hdr_raw and tier == "quality":
        hdr_raw, hdr_src = _lookup(ALIASES[("default", "headers")], env, fv)
        if hdr_raw:
            hdr_src += " (quality falls back to default)"
    headers = parse_headers_json(hdr_raw, label=hdr_src or f"SB_MODEL_{tier.upper()}_HEADERS") if hdr_raw else {}
    sources["headers"] = hdr_src or "unset"
    return ModelSettings(
        tier,
        resolved["base"].rstrip("/"),
        resolved["key"],
        resolved["model"],
        sources,
        headers=headers,
    )


def file_legacy_views(repo_root: Path | None = None, file_values: Mapping[str, str] | None = None) -> dict[str, str]:
    """Legacy SB_VIEWS_* values stored inside models.env (not the process environment)."""
    fv = load_models_file(repo_root) if file_values is None else file_values
    return {
        "base": (fv.get("SB_VIEWS_API_BASE") or "").strip(),
        "key": (fv.get("SB_VIEWS_API_KEY") or "").strip(),
        "model": (fv.get("SB_VIEWS_MODEL") or "").strip(),
    }

def main(argv: list[str] | None = None) -> int:
    """Print resolved non-secret model settings: python3 -m lever_secondbrain.runtime.models [--root PATH]."""
    import argparse

    ensure_utf8_stdio()
    from lever_secondbrain.views.builder import ViewsError, _openai_settings

    parser = argparse.ArgumentParser(description="Show resolved external model settings (never prints keys)")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    args = parser.parse_args(argv)
    root = repo_root_of(args.root)
    out: dict = {"models_env": str(models_env_path(root)), "models_env_exists": models_env_path(root).is_file()}
    for tier in TIERS:
        out[tier] = resolve_tier(tier, root).public()
    try:
        base, key, model = _openai_settings(root)
        out["views"] = {"base": base, "model": model, "key_present": bool(key)}
    except ViewsError as exc:
        out["views"] = {"error": str(exc)}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())


def chat_completion(settings: ModelSettings, system: str, user: str, timeout: int = 600,
                    temperature: float = 0.2, attempts: int = 3,
                    sleep=None) -> str:
    """Call an OpenAI-compatible /chat/completions endpoint. Errors never include the key.

    Retries 429/5xx and transient transport errors with exponential backoff and
    honors a Retry-After response header; after exhaustion raises ModelConfigError
    so callers can stop cleanly at the last successful checkpoint.
    """
    import time
    import urllib.error
    import urllib.request

    from .resilience import backoff_delay, is_retryable_status, parse_retry_after

    missing = [f for f in FIELDS if not getattr(settings, f)]
    if missing:
        raise ModelConfigError(
            "no external model configured for tier '" + settings.tier + "': missing " + ", ".join(missing)
            + " (fill .runtime/models.env)"
        )
    payload = {
        "model": settings.model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + settings.key,
        "User-Agent": "secondbrain-engine/1.0 (OpenAI-compatible)",
    }
    headers.update(render_custom_headers(settings.headers))
    req = urllib.request.Request(
        settings.base + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    waiter = sleep or time.sleep
    total = max(1, int(attempts))
    body = None
    for attempt in range(total):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            retryable = is_retryable_status(exc.code)
            if retryable and attempt < total - 1:
                ra = parse_retry_after(exc.headers.get("Retry-After") if exc.headers else None)
                waiter(ra if ra is not None else backoff_delay(attempt))
                continue
            raise ModelConfigError(f"model endpoint returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < total - 1:
                waiter(backoff_delay(attempt))
                continue
            raise ModelConfigError(f"model endpoint request failed: {type(exc).__name__}") from None
        except ValueError as exc:
            raise ModelConfigError(f"model endpoint request failed: {type(exc).__name__}") from None
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ModelConfigError("model response has no message content") from None
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)
