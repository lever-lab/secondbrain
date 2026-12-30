"""Cross-platform OS-level immutable/append-only sealing for SecondBrain (stdlib only, Python 3.9+).

Applies progressive physical protection to ``immutable`` plane files resolved via
``lever_secondbrain.runtime.planes``:
  * ``soft`` (consumer default, unprivileged):
      - macOS (``darwin``): ``UF_APPEND`` within ``grace_days``, ``UF_IMMUTABLE`` beyond grace or readonly
      - Linux (``linux``): writable within grace, ``0o444`` beyond grace or readonly
      - Windows (``nt``): writable within grace, ``FILE_ATTRIBUTE_READONLY`` beyond grace or readonly
  * ``hard`` (pro / privileged daemon):
      - macOS (``darwin``): ``SF_APPEND`` / ``SF_IMMUTABLE`` (requires root)
      - Linux (``linux``): ``chattr +a`` / ``chattr +i`` (requires root)
      - Windows (``nt``): ``icacls`` owner ``Administrators`` + ``(RX,AD)`` / ``(R)`` (requires Admin)

Degrades gracefully on unsupported filesystems (``ENOTSUP`` / ``EOPNOTSUPP`` /
``PermissionError``) without crashing capture or health checks.
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import datetime as dt
import errno
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Optional, Sequence

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file

UF_IMMUTABLE = getattr(stat, "UF_IMMUTABLE", 0x00000002)
UF_APPEND = getattr(stat, "UF_APPEND", 0x00000004)
SF_IMMUTABLE = getattr(stat, "SF_IMMUTABLE", 0x00020000)
SF_APPEND = getattr(stat, "SF_APPEND", 0x00040000)
USER_SEAL_FLAGS = UF_IMMUTABLE | UF_APPEND
SYS_SEAL_FLAGS = SF_IMMUTABLE | SF_APPEND
ALL_SEAL_FLAGS = USER_SEAL_FLAGS | SYS_SEAL_FLAGS

FILE_ATTRIBUTE_READONLY = 0x00000001
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_UNSUPPORTED_ERRNOS = frozenset(
    e
    for e in (
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOSYS", None),
    )
    if e is not None
)
_UNSUPPORTED_TEXT_FRAGMENTS = (
    "operation not supported",
    "not supported",
    "inappropriate ioctl",
    "function not implemented",
)

DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:__|\.md$|[-_.])")
FRONTMATTER_DATE_RE = re.compile(r"^\s*date\s*:\s*[\"']?(\d{4}-\d{2}-\d{2})[\"']?\s*(?:#.*)?$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
ChflagsFn = Callable[[Path, int], None]
ChmodFn = Callable[[Path, int], None]
WinAttrsFn = Callable[[Path, Optional[bool]], bool]
StatFn = Callable[[Path], os.stat_result]


class SealError(RuntimeError):
    """Raised when a seal or unseal operation fails validation or preconditions."""


class SealPrivilegeError(SealError, PermissionError):
    """Raised when a privileged hard-seal operation is attempted without privileges."""


class SealIntegrityError(SealError):
    """Raised when integrity verification fails before a surgical transform."""


@dataclasses.dataclass(frozen=True)
class _SealTarget:
    path: Path
    rel_vault_posix: str
    seal_mode: Literal["readonly", "append_grace"]


def _current_platform(platform_name: str | None = None) -> str:
    if platform_name is not None:
        norm = platform_name.strip().lower()
        if norm in ("darwin", "macos"):
            return "darwin"
        if norm in ("nt", "win", "win32", "windows"):
            return "nt"
        if norm in ("linux", "posix"):
            return "linux"
        raise ValueError(f"unsupported platform name: {platform_name!r}")
    if os.name == "nt" or sys.platform.startswith("win"):
        return "nt"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def is_privileged(*, platform_name: str | None = None) -> bool:
    """Return True when the current process holds root (POSIX) or Administrator (Windows) rights."""
    plat = _current_platform(platform_name)
    if plat == "nt":
        if os.name != "nt":
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin() != 0)
        except Exception:
            return False
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid):
        try:
            return int(geteuid()) == 0
        except OSError:
            return False
    return False


def _default_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _default_chflags(path: Path, flags: int) -> None:
    chflags_impl = getattr(os, "chflags", None)
    if not callable(chflags_impl):
        raise OSError(errno.ENOTSUP, "os.chflags is unavailable on this platform")
    chflags_impl(path, flags)


def _win_native_readonly(path: Path, set_readonly: bool | None) -> bool:
    k32 = ctypes.windll.kernel32
    k32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    k32.GetFileAttributesW.restype = ctypes.c_uint32
    k32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    k32.SetFileAttributesW.restype = ctypes.c_int

    attrs = int(k32.GetFileAttributesW(str(path)))
    if attrs == INVALID_FILE_ATTRIBUTES:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    is_ro = bool(attrs & FILE_ATTRIBUTE_READONLY)
    if set_readonly is None:
        return is_ro
    new_attrs = (attrs | FILE_ATTRIBUTE_READONLY) if set_readonly else (attrs & ~FILE_ATTRIBUTE_READONLY)
    if new_attrs != attrs:
        ok = k32.SetFileAttributesW(str(path), new_attrs)
        if not ok:
            raise ctypes.WinError()  # type: ignore[attr-defined]
    return bool(set_readonly)


def _is_unsupported_oserror(exc: OSError) -> bool:
    if exc.errno in _UNSUPPORTED_ERRNOS:
        return True
    msg = str(exc).lower()
    return any(frag in msg for frag in _UNSUPPORTED_TEXT_FRAGMENTS)


def _is_unsupported_cmd_output(proc: subprocess.CompletedProcess[str]) -> bool:
    msg = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
    return any(frag in msg for frag in _UNSUPPORTED_TEXT_FRAGMENTS)


def _resolve_entry_date(path: Path) -> dt.date:
    match = DATE_PREFIX_RE.match(path.name)
    if match:
        try:
            return dt.date.fromisoformat(match.group(1))
        except ValueError:
            pass
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            first = fh.readline()
            if first.rstrip("\r\n") == "---":
                for _ in range(40):  # quota-ok: bounded YAML frontmatter header line scan
                    line = fh.readline()
                    if not line:
                        break
                    if line.rstrip("\r\n") == "---":
                        break
                    fm = FRONTMATTER_DATE_RE.match(line)
                    if fm:
                        try:
                            return dt.date.fromisoformat(fm.group(1))
                        except ValueError:
                            pass
    except OSError:
        pass
    st = path.stat()
    return dt.datetime.fromtimestamp(st.st_mtime).astimezone().date()


def _desired_tier(
    seal_mode: Literal["readonly", "append_grace"],
    path: Path,
    grace_days: int,
    *,
    today: dt.date | None = None,
) -> Literal["readonly", "append"]:
    if seal_mode == "readonly":
        return "readonly"
    ref_today = today if today is not None else dt.date.today()
    file_date = _resolve_entry_date(path)
    age_days = (ref_today - file_date).days
    if age_days > grace_days:
        return "readonly"
    return "append"


def _is_under(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _symlink_escapes(path: Path, allowed_roots: Sequence[Path]) -> bool:
    if not path.is_symlink():
        return False
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return True
    return not any(_is_under(resolved, base) for base in allowed_roots)


def _collect_immutable_targets(
    root: Path,
    vault: Path | None,
    *,
    explicit_paths: Iterable[Path | str] | None = None,
) -> list[_SealTarget]:
    from lever_secondbrain.capture.writer import load_paths
    from lever_secondbrain.runtime import paths as runtime_paths
    from lever_secondbrain.runtime import planes as runtime_planes
    from lever_secondbrain.runtime import privacy

    policy = runtime_planes.resolve_planes(root, vault)
    vdir = policy.vault_dir
    mdir = runtime_paths.memory_dir(root, vdir).resolve()
    allowed_roots = (vdir.resolve(), policy.repo_root.resolve())
    bindings = [b for b in runtime_planes.plane_paths("immutable", policy=policy) if b.seal_mode != "none"]

    # Order readonly before append_grace so stricter binding wins on overlap
    ordered_bindings = sorted(bindings, key=lambda b: 0 if b.seal_mode == "readonly" else 1)

    selected: dict[Path, _SealTarget] = {}

    def _register(fp: Path, smode: Literal["readonly", "append_grace"]) -> None:
        if fp.is_symlink() or not fp.is_file():
            return
        if privacy.is_protected_path(fp, vdir) or privacy.is_protected_path(fp, policy.repo_root):
            return
        try:
            resolved = fp.resolve(strict=True)
        except OSError:
            return
        if not any(_is_under(resolved, base) for base in allowed_roots):
            return
        if resolved in selected:
            if smode == "readonly" and selected[resolved].seal_mode != "readonly":
                selected[resolved] = _SealTarget(
                    path=resolved,
                    rel_vault_posix=selected[resolved].rel_vault_posix,
                    seal_mode="readonly",
                )
            return
        rel_posix = (
            resolved.relative_to(vdir).as_posix()
            if _is_under(resolved, vdir)
            else resolved.relative_to(policy.repo_root).as_posix()
        )
        selected[resolved] = _SealTarget(path=resolved, rel_vault_posix=rel_posix, seal_mode=smode)

    if explicit_paths is not None:
        for raw in explicit_paths:
            raw_p = Path(raw)
            candidates = (
                [raw_p]
                if raw_p.is_absolute()
                else [
                    policy.repo_root / raw_p,
                    vdir / raw_p,
                    mdir / raw_p,
                ]
            )
            chosen: Path | None = None
            for cand in candidates:
                if cand.is_symlink():
                    if _symlink_escapes(cand, allowed_roots):
                        raise SealError(f"refusing symlink escaping vault: {raw!s}")
                    raise SealError(f"refusing to seal symlink path: {raw!s}")
                if cand.exists():
                    chosen = cand
                    break
            if chosen is None:
                raise SealError(f"target path does not exist: {raw!s}")
            if chosen.is_dir():
                raise SealError(f"refusing to seal directory directly: {raw!s}")
            if privacy.is_protected_path(chosen, vdir) or privacy.is_protected_path(chosen, policy.repo_root):
                raise SealError(f"refusing to seal protected path: {raw!s}")
            resolved = chosen.resolve(strict=True)
            if not any(_is_under(resolved, base) for base in allowed_roots):
                raise SealError(f"target path escapes repository/vault root: {raw!s}")

            matched_mode: Literal["readonly", "append_grace"] | None = None
            for b in ordered_bindings:
                if b.kind == "file" and resolved == b.path:
                    matched_mode = b.seal_mode  # type: ignore[assignment]
                    break
                if b.kind == "dir" and _is_under(resolved, b.path):
                    matched_mode = b.seal_mode  # type: ignore[assignment]
                    break
            if matched_mode is None:
                raise SealError(f"target path is not in sealable immutable plane: {raw!s}")
            _register(resolved, matched_mode)
        return sorted(selected.values(), key=lambda t: t.rel_vault_posix)

    for b in ordered_bindings:
        if b.kind == "file":
            if b.path.is_symlink():
                continue
            if b.path.is_file() and not b.path.name.startswith("."):
                _register(b.path, b.seal_mode)  # type: ignore[arg-type]
            continue
        if not b.path.is_dir() or b.path.is_symlink():
            continue
        for cur_dir, dirnames, filenames in os.walk(b.path, followlinks=False):
            cur_path = Path(cur_dir)
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d.startswith("."):
                    continue
                cand_d = cur_path / d
                if cand_d.is_symlink():
                    continue
                if privacy.is_protected_path(cand_d, vdir) or privacy.is_protected_path(cand_d, policy.repo_root):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fn in sorted(filenames):
                if fn.startswith("."):
                    continue
                fp = cur_path / fn
                _register(fp, b.seal_mode)  # type: ignore[arg-type]

    return sorted(selected.values(), key=lambda t: t.rel_vault_posix)


def _dump_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_dump_toml_value(v) for v in value) + "]"
    raise SealError(f"unsupported TOML value type: {type(value).__name__}")


def _dump_toml_table(data: dict[str, Any]) -> str:
    lines: list[str] = ["# Managed by lever_secondbrain.runtime.seal", ""]

    def _emit_table(tbl: dict[str, Any], prefix: list[str]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        for k, v in tbl.items():
            if isinstance(v, dict):
                subtables.append((k, v))
            else:
                scalars.append((k, v))
        if prefix and scalars:
            lines.append(f"[{'.'.join(prefix)}]")
            for k, v in scalars:
                suffix = (
                    " # quota-ok: offline multi-device backfill grace window (days)"
                    if prefix == ["seal"] and k == "grace_days"
                    else ""
                )
                lines.append(f"{k} = {_dump_toml_value(v)}{suffix}")
            lines.append("")
        elif prefix and not subtables:
            lines.append(f"[{'.'.join(prefix)}]")
            lines.append("")
        for k, sub in subtables:
            _emit_table(sub, [*prefix, k])

    for k, v in data.items():
        if not isinstance(v, dict):
            lines.append(f"{k} = {_dump_toml_value(v)}")
    if any(not isinstance(v, dict) for v in data.values()):
        lines.append("")
    for k, v in data.items():
        if isinstance(v, dict):
            _emit_table(v, [k])

    return "\n".join(lines).rstrip() + "\n"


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


def _persist_seal_config(root: Path, *, mode: str, grace_days: int) -> Path:
    from lever_secondbrain.runtime import config as runtime_config

    hpath = runtime_config.hardening_config_path(root)
    lock_path = root / ".runtime" / "locks" / "hardening.lock"
    with file_lock(lock_path):
        data: dict[str, Any] = {}
        if hpath.is_file():
            try:
                loaded = load_toml_file(hpath)
            except Exception as exc:  # noqa: BLE001
                raise SealError(f"cannot update corrupt {hpath.name}: {exc}") from exc
            if not isinstance(loaded, dict):
                raise SealError(f"invalid {hpath.name}: top-level table expected")
            data = dict(loaded)
        seal_section = dict(data.get("seal") or {}) if isinstance(data.get("seal"), dict) else {}
        seal_section["mode"] = mode
        seal_section["grace_days"] = int(grace_days)
        data["seal"] = seal_section
        _atomic_write_text(hpath, _dump_toml_table(data))
    return hpath


def _inspect_file_seal(
    path: Path,
    plat: str,
    configured_mode: str,
    *,
    runner: CommandRunner,
    stat_fn: StatFn,
    chflags_fn: ChflagsFn | None,
    win_attrs_fn: WinAttrsFn | None,
) -> tuple[str, str, bool, str | None]:
    """Return ``(state, level, unsupported_fs, unsupported_reason)``.

    ``state`` is one of ``readonly`` | ``append`` | ``unsealed``.
    ``level`` is one of ``hard`` | ``soft`` | ``none``.
    """
    st = stat_fn(path)
    if plat == "darwin":
        if configured_mode != "off" and chflags_fn is None and not hasattr(os, "chflags"):
            return "unsealed", "none", True, "os.chflags is unavailable on this platform"
        flags = int(getattr(st, "st_flags", 0))
        if flags & SF_IMMUTABLE:
            return "readonly", "hard", False, None
        if flags & SF_APPEND:
            return "append", "hard", False, None
        if flags & UF_IMMUTABLE:
            return "readonly", "soft", False, None
        if flags & UF_APPEND:
            return "append", "soft", False, None
        return "unsealed", "none", False, None

    if plat == "linux":
        if configured_mode == "hard":
            try:
                proc = runner(["lsattr", "-d", str(path)])
            except FileNotFoundError:
                return "unsealed", "none", True, "lsattr command not found"
            except OSError as exc:
                return "unsealed", "none", True, str(exc)
            if proc.returncode != 0:
                if _is_unsupported_cmd_output(proc):
                    reason = (proc.stderr or proc.stdout).strip() or "lsattr unsupported on filesystem"
                    return "unsealed", "none", True, reason
                return "unsealed", "none", True, (proc.stderr or proc.stdout).strip() or "lsattr failed"
            first_token = (proc.stdout.strip().split() or [""])[0]
            if "i" in first_token:
                return "readonly", "hard", False, None
            if "a" in first_token:
                return "append", "hard", False, None
        if (st.st_mode & 0o222) == 0:
            return "readonly", "soft", False, None
        return "unsealed", "none", False, None

    # Windows ("nt")
    if configured_mode == "hard":
        try:
            proc = runner(["icacls", str(path)])
        except FileNotFoundError:
            return "unsealed", "none", True, "icacls command not found"
        except OSError as exc:
            return "unsealed", "none", True, str(exc)
        if proc.returncode != 0:
            return "unsealed", "none", True, (proc.stderr or proc.stdout).strip() or "icacls failed"
        out = proc.stdout or ""
        if "(RX,AD)" in out or "(AD,RX)" in out:
            return "append", "hard", False, None
        if "Administrators:(R)" in out or "(R)" in out:
            return "readonly", "hard", False, None

    try:
        if win_attrs_fn is not None:
            is_ro = bool(win_attrs_fn(path, None))
        elif os.name == "nt" and hasattr(ctypes, "windll"):
            is_ro = _win_native_readonly(path, None)
        else:
            is_ro = (st.st_mode & stat.S_IWRITE) == 0
    except OSError as exc:
        return "unsealed", "none", _is_unsupported_oserror(exc), str(exc)
    if is_ro:
        return "readonly", "soft", False, None
    return "unsealed", "none", False, None


def seal_status(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    platform_name: str | None = None,
    today: dt.date | None = None,
    runner: CommandRunner | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
    win_attrs_fn: WinAttrsFn | None = None,
) -> dict[str, Any]:
    """Strictly read-only status summary of OS sealing on the ``immutable`` plane."""
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths

    root = runtime_paths.repo_root_of(repo_root)
    plat = _current_platform(platform_name)
    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat

    cfg = runtime_config.load_seal_config(root)
    targets = _collect_immutable_targets(root, vault)

    sealed_readonly = 0
    sealed_append = 0
    within_grace = 0
    unsealed = 0
    unsealed_outside_grace = 0
    hard_count = 0
    soft_count = 0
    unsupported_fs = False
    unsupported_reason: str | None = None
    file_entries: list[dict[str, Any]] = []

    for tgt in targets:
        desired = _desired_tier(tgt.seal_mode, tgt.path, cfg.grace_days, today=today)
        state, level, unsup, unsup_reason = _inspect_file_seal(
            tgt.path,
            plat,
            cfg.mode,
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=chflags_fn,
            win_attrs_fn=win_attrs_fn,
        )
        if unsup and not unsupported_fs:
            unsupported_fs = True
            unsupported_reason = unsup_reason

        if state == "readonly":
            sealed_readonly += 1
        elif state == "append":
            sealed_append += 1

        if level == "hard":
            hard_count += 1
        elif level == "soft":
            soft_count += 1

        is_expected = True
        if cfg.mode == "off":
            if state == "unsealed":
                unsealed += 1
                is_expected = False
        elif cfg.mode == "soft":
            if plat == "darwin":
                if desired == "readonly" and state != "readonly":
                    unsealed += 1
                    unsealed_outside_grace += 1
                    is_expected = False
                elif desired == "append" and state == "unsealed":
                    unsealed += 1
                    is_expected = False
            else:
                # Linux/Windows soft mode has no unprivileged append bit; files within grace remain writable.
                if desired == "readonly":
                    if state != "readonly":
                        unsealed += 1
                        unsealed_outside_grace += 1
                        is_expected = False
                else:
                    if state == "unsealed":
                        within_grace += 1
        else:  # hard
            if level != "hard":
                unsealed += 1
                if desired == "readonly":
                    unsealed_outside_grace += 1
                is_expected = False
            elif desired == "readonly" and state != "readonly":
                unsealed += 1
                unsealed_outside_grace += 1
                is_expected = False

        file_entries.append({
            "path": tgt.rel_vault_posix,
            "binding_mode": tgt.seal_mode,
            "desired_tier": desired,
            "state": state,
            "level": level,
            "compliant": is_expected,
        })

    if not cfg.configured or cfg.mode == "off":
        if hard_count > 0 and unsealed == 0 and soft_count == 0:
            effective_level = "hard"
        elif (sealed_readonly + sealed_append) > 0:
            effective_level = "soft" if unsealed == 0 else "partial"
        else:
            effective_level = "off"
    elif unsupported_fs and (sealed_readonly + sealed_append) == 0:
        effective_level = "unsupported"
    elif len(targets) == 0:
        effective_level = cfg.mode
    elif unsealed == 0:
        if cfg.mode == "hard" and hard_count == len(targets):
            effective_level = "hard"
        elif cfg.mode == "soft":
            effective_level = "soft"
        else:
            effective_level = cfg.mode
    elif (sealed_readonly + sealed_append) > 0:
        effective_level = "partial"
    else:
        effective_level = "unsealed"

    return {
        "configured": cfg.configured,
        "configured_mode": cfg.mode,
        "effective_level": effective_level,
        "grace_days": cfg.grace_days,
        "platform": plat,
        "privileged": is_privileged(platform_name=plat),
        "immutable_files": len(targets),
        "sealed_readonly": sealed_readonly,
        "sealed_append": sealed_append,
        "within_grace": within_grace,
        "unsealed": unsealed,
        "unsealed_outside_grace": unsealed_outside_grace,
        "unsupported_fs": unsupported_fs,
        "unsupported_reason": unsupported_reason,
        "files": file_entries,
    }


def _apply_one_file_seal(
    path: Path,
    plat: str,
    mode: Literal["off", "soft", "hard"],
    desired: Literal["readonly", "append"],
    *,
    runner: CommandRunner,
    stat_fn: StatFn,
    chflags_fn: ChflagsFn,
    chmod_fn: ChmodFn,
    win_attrs_fn: WinAttrsFn | None,
) -> tuple[str, bool, str | None]:
    """Apply or clear seal on one file. Returns ``(action, unsupported_fs, reason)``."""
    try:
        st = stat_fn(path)
        if plat == "darwin":
            cur_flags = int(getattr(st, "st_flags", 0))
            if mode == "off":
                new_flags = cur_flags & ~ALL_SEAL_FLAGS
                if new_flags != cur_flags:
                    chflags_fn(path, new_flags)
                return "unsealed", False, None
            if mode == "soft":
                flag = UF_IMMUTABLE if desired == "readonly" else UF_APPEND
                new_flags = (cur_flags & ~USER_SEAL_FLAGS) | flag
                if new_flags != cur_flags:
                    chflags_fn(path, new_flags)
                return ("sealed_readonly" if desired == "readonly" else "sealed_append"), False, None
            # hard
            flag = SF_IMMUTABLE if desired == "readonly" else SF_APPEND
            new_flags = (cur_flags & ~SYS_SEAL_FLAGS) | flag
            if new_flags != cur_flags:
                chflags_fn(path, new_flags)
            return ("sealed_readonly" if desired == "readonly" else "sealed_append"), False, None

        if plat == "linux":
            if mode == "off":
                if (st.st_mode & 0o200) == 0:
                    chmod_fn(path, (st.st_mode & 0o777) | 0o200)
                return "unsealed", False, None
            if mode == "soft":
                if desired == "readonly":
                    if (st.st_mode & 0o222) != 0:
                        chmod_fn(path, 0o444)
                    return "sealed_readonly", False, None
                if (st.st_mode & 0o200) == 0:
                    chmod_fn(path, (st.st_mode & 0o777) | 0o200)
                return "within_grace_writable", False, None
            # hard: chattr
            if desired == "readonly":
                clr = runner(["chattr", "-a", str(path)])
                if clr.returncode != 0 and _is_unsupported_cmd_output(clr):
                    return "skipped_unsupported", True, (clr.stderr or clr.stdout).strip() or "chattr unsupported"
                proc = runner(["chattr", "+i", str(path)])
            else:
                clr = runner(["chattr", "-i", str(path)])
                if clr.returncode != 0 and _is_unsupported_cmd_output(clr):
                    return "skipped_unsupported", True, (clr.stderr or clr.stdout).strip() or "chattr unsupported"
                proc = runner(["chattr", "+a", str(path)])
            if proc.returncode != 0:
                msg = (proc.stderr or proc.stdout).strip() or f"chattr exited {proc.returncode}"
                if _is_unsupported_cmd_output(proc) or "permission denied" in msg.lower() or "operation not permitted" in msg.lower():
                    return "skipped_unsupported", True, msg
                raise SealError(msg)
            return ("sealed_readonly" if desired == "readonly" else "sealed_append"), False, None

        # Windows ("nt")
        def _set_ro(readonly: bool) -> None:
            if win_attrs_fn is not None:
                win_attrs_fn(path, readonly)
            elif os.name == "nt" and hasattr(ctypes, "windll"):
                _win_native_readonly(path, readonly)
            else:
                proc = runner(["attrib", "+R" if readonly else "-R", str(path)])
                if proc.returncode != 0:
                    msg = (proc.stderr or proc.stdout).strip() or f"attrib exited {proc.returncode}"
                    raise OSError(errno.EACCES, msg)

        if mode == "off":
            _set_ro(False)
            return "unsealed", False, None
        if mode == "soft":
            if desired == "readonly":
                _set_ro(True)
                return "sealed_readonly", False, None
            _set_ro(False)
            return "within_grace_writable", False, None
        # hard: icacls
        p_owner = runner(["icacls", str(path), "/setowner", "Administrators"])
        if p_owner.returncode != 0:
            msg = (p_owner.stderr or p_owner.stdout).strip() or f"icacls /setowner exited {p_owner.returncode}"
            if _is_unsupported_cmd_output(p_owner) or "access is denied" in msg.lower():
                return "skipped_unsupported", True, msg
            raise SealError(msg)
        grant = "Administrators:(R)" if desired == "readonly" else "Administrators:(RX,AD)"
        p_acl = runner(["icacls", str(path), "/inheritance:r", "/grant:r", grant])
        if p_acl.returncode != 0:
            msg = (p_acl.stderr or p_acl.stdout).strip() or f"icacls /grant exited {p_acl.returncode}"
            if _is_unsupported_cmd_output(p_acl) or "access is denied" in msg.lower():
                return "skipped_unsupported", True, msg
            raise SealError(msg)
        return ("sealed_readonly" if desired == "readonly" else "sealed_append"), False, None
    except FileNotFoundError as exc:
        return "skipped_unsupported", True, str(exc)
    except PermissionError as exc:
        return "skipped_unsupported", True, str(exc)
    except OSError as exc:
        if _is_unsupported_oserror(exc) or exc.errno in (errno.EPERM, errno.EACCES):
            return "skipped_unsupported", True, str(exc)
        raise


def _unseal_one_file(
    path: Path,
    plat: str,
    *,
    hard_active: bool,
    runner: CommandRunner,
    stat_fn: StatFn,
    chflags_fn: ChflagsFn,
    chmod_fn: ChmodFn,
    win_attrs_fn: WinAttrsFn | None,
) -> None:
    st = stat_fn(path)
    if plat == "darwin":
        cur_flags = int(getattr(st, "st_flags", 0))
        mask = ALL_SEAL_FLAGS if (hard_active or (cur_flags & SYS_SEAL_FLAGS)) else USER_SEAL_FLAGS
        new_flags = cur_flags & ~mask
        if new_flags != cur_flags:
            chflags_fn(path, new_flags)
        return
    if plat == "linux":
        if hard_active:
            proc = runner(["chattr", "-i", "-a", str(path)])
            if proc.returncode != 0:
                msg = (proc.stderr or proc.stdout).strip() or f"chattr -i -a exited {proc.returncode}"
                if not _is_unsupported_cmd_output(proc):
                    raise SealError(msg)
        if (st.st_mode & 0o200) == 0:
            chmod_fn(path, (st.st_mode & 0o777) | 0o200)
        return
    # Windows ("nt")
    if hard_active:
        proc = runner(["icacls", str(path), "/reset"])
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip() or f"icacls /reset exited {proc.returncode}"
            raise SealError(msg)
    if win_attrs_fn is not None:
        win_attrs_fn(path, False)
    elif os.name == "nt" and hasattr(ctypes, "windll"):
        _win_native_readonly(path, False)
    else:
        proc = runner(["attrib", "-R", str(path)])
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip() or f"attrib -R exited {proc.returncode}"
            raise SealError(msg)


def apply_seal(
    repo_root: Path | None = None,
    *,
    mode: Literal["off", "soft", "hard"] | str | None = None,
    grace_days: int | None = None,
    dry_run: bool = False,
    vault: Path | None = None,
    paths: Iterable[Path | str] | None = None,
    platform_name: str | None = None,
    today: dt.date | None = None,
    runner: CommandRunner | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
    chmod_fn: ChmodFn | None = None,
    win_attrs_fn: WinAttrsFn | None = None,
    privileged_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Apply ``off``/``soft``/``hard`` OS sealing across the ``immutable`` plane."""
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths

    root = runtime_paths.repo_root_of(repo_root)
    plat = _current_platform(platform_name)
    cfg = runtime_config.load_seal_config(root)

    if mode is not None:
        norm_mode = str(mode).strip().lower()
        if norm_mode == "none":
            norm_mode = "off"
        if norm_mode not in runtime_config.SEAL_MODES:
            raise ValueError(f"invalid seal mode {mode!r}; expected one of {runtime_config.SEAL_MODES}")
        target_mode: Literal["off", "soft", "hard"] = norm_mode  # type: ignore[assignment]
    elif cfg.configured:
        target_mode = cfg.mode
    else:
        target_mode = "soft"

    if grace_days is not None:
        if isinstance(grace_days, bool) or not isinstance(grace_days, int) or grace_days < 0:
            raise ValueError("grace_days must be a non-negative integer")
        target_grace_days = grace_days
    else:
        target_grace_days = cfg.grace_days

    priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
    if target_mode == "hard" and not dry_run and not priv_ok:
        raise SealPrivilegeError("hard seal mode requires root (POSIX) or Administrator (Windows) privileges")

    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    act_chmod = chmod_fn or os.chmod

    targets = _collect_immutable_targets(root, vault, explicit_paths=paths)

    persisted_config_path: str | None = None
    if not dry_run and paths is None:
        persisted_config_path = str(_persist_seal_config(root, mode=target_mode, grace_days=target_grace_days))

    sealed_readonly = 0
    sealed_append = 0
    within_grace = 0
    unsealed = 0
    unsupported_fs = False
    unsupported_reason: str | None = None
    actions: list[dict[str, Any]] = []

    for tgt in targets:
        desired = _desired_tier(tgt.seal_mode, tgt.path, target_grace_days, today=today)
        if dry_run:
            if target_mode == "off":
                planned = "would_unseal"
            elif target_mode == "soft" and plat != "darwin" and desired == "append":
                planned = "within_grace_writable"
                within_grace += 1
            elif desired == "readonly":
                planned = "would_seal_readonly"
                sealed_readonly += 1
            else:
                planned = "would_seal_append"
                sealed_append += 1
            actions.append({
                "path": tgt.rel_vault_posix,
                "binding_mode": tgt.seal_mode,
                "desired_tier": desired,
                "action": planned,
            })
            continue

        action, unsup, reason = _apply_one_file_seal(
            tgt.path,
            plat,
            target_mode,
            desired,
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=act_chflags,
            chmod_fn=act_chmod,
            win_attrs_fn=win_attrs_fn,
        )
        if unsup and not unsupported_fs:
            unsupported_fs = True
            unsupported_reason = reason
        if action == "sealed_readonly":
            sealed_readonly += 1
        elif action == "sealed_append":
            sealed_append += 1
        elif action == "within_grace_writable":
            within_grace += 1
        elif action == "unsealed":
            unsealed += 1
        actions.append({
            "path": tgt.rel_vault_posix,
            "binding_mode": tgt.seal_mode,
            "desired_tier": desired,
            "action": action,
            "reason": reason,
        })

    return {
        "ok": True,
        "dry_run": dry_run,
        "mode": target_mode,
        "grace_days": target_grace_days,
        "platform": plat,
        "privileged": priv_ok,
        "requires_privilege": target_mode == "hard",
        "config_path": persisted_config_path,
        "targets": len(targets),
        "sealed_readonly": sealed_readonly,
        "sealed_append": sealed_append,
        "within_grace": within_grace,
        "unsealed": unsealed,
        "unsupported_fs": unsupported_fs,
        "unsupported_reason": unsupported_reason,
        "actions": actions,
    }


def unseal_paths(
    repo_root: Path | None,
    rel_paths: Iterable[Path | str],
    *,
    reason: str = "",
    dry_run: bool = False,
    vault: Path | None = None,
    platform_name: str | None = None,
    runner: CommandRunner | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
    chmod_fn: ChmodFn | None = None,
    win_attrs_fn: WinAttrsFn | None = None,
    privileged_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Explicitly unseal named ``immutable`` paths for audited maintenance."""
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths

    raw_list = list(rel_paths or [])
    if not raw_list:
        raise SealError("unseal requires at least one path")

    root = runtime_paths.repo_root_of(repo_root)
    plat = _current_platform(platform_name)
    cfg = runtime_config.load_seal_config(root)
    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    act_chmod = chmod_fn or os.chmod

    targets = _collect_immutable_targets(root, vault, explicit_paths=raw_list)

    hard_detected = cfg.configured and cfg.mode == "hard"
    if plat == "darwin":
        for tgt in targets:
            flags = int(getattr(act_stat(tgt.path), "st_flags", 0))
            if flags & SYS_SEAL_FLAGS:
                hard_detected = True
                break

    priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
    if hard_detected and not dry_run and not priv_ok:
        raise SealPrivilegeError("unsealing hard-sealed files requires root (POSIX) or Administrator (Windows) privileges")

    results: list[dict[str, Any]] = []
    for tgt in targets:
        if dry_run:
            results.append({"path": tgt.rel_vault_posix, "action": "would_unseal"})
            continue
        _unseal_one_file(
            tgt.path,
            plat,
            hard_active=hard_detected,
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=act_chflags,
            chmod_fn=act_chmod,
            win_attrs_fn=win_attrs_fn,
        )
        results.append({"path": tgt.rel_vault_posix, "action": "unsealed"})

    return {
        "ok": True,
        "dry_run": dry_run,
        "reason": str(reason or "").strip(),
        "platform": plat,
        "hard_detected": hard_detected,
        "privileged": priv_ok,
        "unsealed": results,
    }


def apply_soft_after_write(
    path: Path | str,
    *,
    repo_root: Path | None = None,
    platform_name: str | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
) -> dict[str, Any]:
    """Best-effort post-write append-only seal (``UF_APPEND`` on macOS only).

    On Linux and Windows, unprivileged soft sealing has no append-only bit, so
    this function intentionally performs a no-op during active capture so that
    multi-batch historical backfills to the same date file never fail on a
    subsequent write. Immutable locking beyond ``grace_days`` is handled by
    ``apply_seal``.
    """
    del repo_root
    target = Path(path)
    plat = _current_platform(platform_name)
    if target.is_symlink() or not target.is_file():
        return {"ok": False, "applied": False, "platform": plat, "action": "not_regular_file"}
    if plat != "darwin":
        return {"ok": True, "applied": False, "platform": plat, "action": "noop_append_only_unavailable"}

    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    try:
        cur_flags = int(getattr(act_stat(target), "st_flags", 0))
        if cur_flags & (UF_IMMUTABLE | SF_IMMUTABLE | SF_APPEND):
            return {"ok": True, "applied": False, "platform": plat, "action": "already_stricter"}
        if cur_flags & UF_APPEND:
            return {"ok": True, "applied": True, "platform": plat, "action": "already_append"}
        act_chflags(target, cur_flags | UF_APPEND)
        return {"ok": True, "applied": True, "platform": plat, "action": "applied_uf_append"}
    except OSError as exc:
        return {
            "ok": False,
            "applied": False,
            "platform": plat,
            "unsupported_fs": _is_unsupported_oserror(exc),
            "error": str(exc),
        }


def _find_entry_span(lines: list[str], entry_id: str) -> tuple[int, int, str, list[str]]:
    from lever_secondbrain.capture.writer import ID_LINE_RE

    start_idx: int | None = None
    heading_line = ""
    for idx, line in enumerate(lines):
        m = ID_LINE_RE.match(line)
        if m and m.group(1) == entry_id:
            start_idx = idx
            heading_line = line
            break
    if start_idx is None:
        raise SealError(f"entry_id {entry_id!r} not found in file")

    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if ID_LINE_RE.match(lines[idx]):
            end_idx = idx
            break
    return start_idx, end_idx, heading_line, lines[start_idx:end_idx]


def unseal_and_transform(
    repo_root: Path | None,
    *,
    coordinate: str,
    action: Literal["extract", "redact"],
    reason: str,
    target_dir: Path | None = None,
    dry_run: bool = True,
    vault: Path | None = None,
    privileged_fn: Callable[[], bool] | None = None,
    platform_name: str | None = None,
    runner: CommandRunner | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
    chmod_fn: ChmodFn | None = None,
    win_attrs_fn: WinAttrsFn | None = None,
) -> dict[str, Any]:
    """Audited one-way-door surgery: verify integrity -> unseal -> extract/redact -> reseal chain -> re-seal OS."""
    from lever_secondbrain.capture.writer import load_paths, unescape_entry_body
    from lever_secondbrain.query.reader import parse_meta_comment
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths
    from lever_secondbrain.runtime import planes as runtime_planes
    from lever_secondbrain.runtime import privacy
    from lever_secondbrain.safeguards import integrity as IG

    if action not in ("extract", "redact"):
        raise ValueError(f"invalid transform action {action!r}; expected 'extract' or 'redact'")
    clean_reason = " ".join(str(reason or "").splitlines()).strip()
    if not clean_reason:
        raise SealError("unseal_and_transform requires a non-empty --reason")
    if "#" not in str(coordinate or ""):
        raise SealError("coordinate must be '<rel_path>#<entry_id>'")

    raw_rel, raw_eid = str(coordinate).split("#", 1)
    rel_clean = raw_rel.strip().replace("\\", "/")
    entry_id = raw_eid.strip()
    if not rel_clean or not entry_id:
        raise SealError(f"invalid coordinate: {coordinate!r}")
    if rel_clean.startswith("/") or (len(rel_clean) >= 2 and rel_clean[1] == ":"):
        raise SealError(f"coordinate rel_path must be relative to memory_dir: {coordinate!r}")
    parts = [p for p in rel_clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise SealError(f"path traversal is not allowed in coordinate: {coordinate!r}")
    mem_rel_posix = "/".join(parts)

    root = runtime_paths.repo_root_of(repo_root)
    mdir = runtime_paths.memory_dir(root, vault)
    mdir_resolved = mdir.resolve()
    target_file = mdir / Path(mem_rel_posix)

    if privacy.is_protected_path(target_file, mdir) or privacy.is_protected_path(mem_rel_posix, mdir):
        raise SealError(f"refusing surgical transform on protected path: {mem_rel_posix}")
    if target_file.is_symlink():
        raise SealError(f"refusing surgical transform on symlink: {mem_rel_posix}")
    if not target_file.is_file():
        raise SealError(f"target memory file does not exist: {mem_rel_posix}")
    resolved_target = target_file.resolve(strict=True)
    if not _is_under(resolved_target, mdir_resolved):
        raise SealError(f"coordinate escapes memory directory: {mem_rel_posix}")

    # Step 1: Fail closed on existing integrity tampering BEFORE touching disk
    ig_initialized = IG.state_path(root).exists()
    if ig_initialized:
        iv = IG.verify_integrity(root, vault=vault, advance=False)
        if not iv.get("ok"):
            raise SealIntegrityError(
                "refusing surgical transform: integrity verification failed before mutation "
                f"({iv.get('error') or 'corrupt chain or tampered files'})"
            )

    # Step 2: Parse entry block and check stop markers / export target
    orig_text = resolved_target.read_text(encoding="utf-8")
    had_trailing_nl = orig_text.endswith("\n")
    lines = orig_text.splitlines()
    start_idx, end_idx, heading_line, block_lines = _find_entry_span(lines, entry_id)
    block_text = "\n".join(block_lines)
    if action == "extract" and privacy.has_stop_marker(block_text):
        raise SealError(f"refusing to extract entry containing stop marker: {coordinate}")

    export_dir: Path | None = None
    export_path: Path | None = None
    if action == "extract":
        export_dir = (
            Path(target_dir)
            if target_dir is not None
            else (runtime_paths.spaces_dir(root, vault) / "curated-exports")
        )
        runtime_planes.assert_not_immutable(export_dir, action="extract-out", repo_root=root, vault=vault)
        safe_stem = _SAFE_FILENAME_RE.sub("-", resolved_target.stem).strip("-") or "entry"
        safe_eid = _SAFE_FILENAME_RE.sub("-", entry_id).strip("-") or "id"
        export_path = export_dir / f"{safe_stem}__{safe_eid}.md"
        runtime_planes.assert_not_immutable(export_path, action="extract-out", repo_root=root, vault=vault)

    # Step 3: Privilege check
    plat = _current_platform(platform_name)
    cfg = runtime_config.load_seal_config(root)
    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    act_chmod = chmod_fn or os.chmod

    orig_state, orig_level, _u, _ur = _inspect_file_seal(
        resolved_target,
        plat,
        cfg.mode,
        runner=act_runner,
        stat_fn=act_stat,
        chflags_fn=act_chflags,
        win_attrs_fn=win_attrs_fn,
    )
    hard_active = (cfg.configured and cfg.mode == "hard") or (orig_level == "hard")
    priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
    if hard_active and not dry_run and not priv_ok:
        raise SealPrivilegeError(
            "unseal_and_transform under hard seal requires root (POSIX) or Administrator (Windows) privileges"
        )

    if dry_run:
        return {
            "ok": True,
            "status": "dry_run",
            "dry_run": True,
            "action": action,
            "coordinate": f"{mem_rel_posix}#{entry_id}",
            "target_file": str(resolved_target),
            "export_path": str(export_path) if export_path is not None else None,
            "reason": clean_reason,
            "integrity_initialized": ig_initialized,
            "integrity_ok": True if ig_initialized else None,
            "requires_privilege": hard_active,
            "privileged": priv_ok,
            "would_reseal_integrity": ig_initialized,
            "would_reseal_os": bool((cfg.configured and cfg.mode != "off") or orig_state != "unsealed"),
        }

    # Step 4: Build export payload & tombstoned source content
    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    safe_reason = clean_reason.replace("|", "/").replace("]", ")")
    body_lines = block_lines[1:]
    meta_comment = body_lines[0] if body_lines and parse_meta_comment(body_lines[0]) else None
    raw_body = "\n".join(body_lines[1:] if meta_comment is not None else body_lines)
    unescaped_body = unescape_entry_body(raw_body).strip()

    if action == "extract":
        assert export_dir is not None and export_path is not None
        vdir = vault.resolve() if vault is not None else load_paths(root)["vault"].resolve()
        export_rel = (
            export_path.resolve(strict=False).relative_to(vdir).as_posix()
            if _is_under(export_path.resolve(strict=False), vdir)
            else export_path.name
        )
        tombstone_line = f"[extracted to {export_rel} | ts: {now_iso} | reason: {safe_reason}]"
        export_doc_lines = [
            "---",
            "schema: sb-curated-export-v1",
            f"source_coordinate: {mem_rel_posix}#{entry_id}",
            f"extracted_at: {now_iso}",
            f"reason: {safe_reason}",
            "---",
            "",
            heading_line,
        ]
        if meta_comment is not None:
            export_doc_lines.append(meta_comment)
        if unescaped_body:
            export_doc_lines.append(unescaped_body)
        export_doc = "\n".join(export_doc_lines).rstrip() + "\n"
    else:
        tombstone_line = f"[redacted | ts: {now_iso} | reason: {safe_reason}]"
        export_doc = ""

    new_block = [heading_line]
    if meta_comment is not None:
        new_block.append(meta_comment)
    new_block.append(tombstone_line)
    if end_idx < len(lines):
        new_block.append("")

    updated_lines = lines[:start_idx] + new_block + lines[end_idx:]
    updated_text = "\n".join(updated_lines) + ("\n" if had_trailing_nl or not updated_lines else "")

    # Step 5: Unseal -> Transform -> Reseal Integrity -> Always Re-seal OS in finally
    unseal_paths(
        root,
        [resolved_target],
        reason=clean_reason,
        dry_run=False,
        vault=vault,
        platform_name=plat,
        runner=act_runner,
        stat_fn=act_stat,
        chflags_fn=act_chflags,
        chmod_fn=act_chmod,
        win_attrs_fn=win_attrs_fn,
        privileged_fn=privileged_fn,
    )

    reseal_report: dict[str, Any] | None = None
    try:
        if action == "extract":
            assert export_dir is not None and export_path is not None
            export_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(export_path, export_doc)

        _atomic_write_text(resolved_target, updated_text)

        if ig_initialized:
            reseal_report = IG.reseal_paths(
                root,
                [mem_rel_posix],
                f"{action}: {clean_reason}",
                vault=vault,
            )
    finally:
        if cfg.configured and cfg.mode != "off":
            apply_seal(
                root,
                mode=cfg.mode,
                grace_days=cfg.grace_days,
                dry_run=False,
                vault=vault,
                paths=[resolved_target],
                platform_name=plat,
                runner=act_runner,
                stat_fn=act_stat,
                chflags_fn=act_chflags,
                chmod_fn=act_chmod,
                win_attrs_fn=win_attrs_fn,
                privileged_fn=privileged_fn,
            )
        elif orig_state != "unsealed":
            restore_mode: Literal["soft", "hard"] = "hard" if orig_level == "hard" else "soft"
            apply_seal(
                root,
                mode=restore_mode,
                grace_days=cfg.grace_days,
                dry_run=False,
                vault=vault,
                paths=[resolved_target],
                platform_name=plat,
                runner=act_runner,
                stat_fn=act_stat,
                chflags_fn=act_chflags,
                chmod_fn=act_chmod,
                win_attrs_fn=win_attrs_fn,
                privileged_fn=privileged_fn,
            )

    return {
        "ok": True,
        "status": f"{action}ed",
        "dry_run": False,
        "action": action,
        "coordinate": f"{mem_rel_posix}#{entry_id}",
        "target_file": str(resolved_target),
        "export_path": str(export_path) if export_path is not None else None,
        "reason": clean_reason,
        "tombstone": tombstone_line,
        "integrity_resealed": reseal_report is not None,
        "integrity_chain_seq": reseal_report.get("chain_seq") if reseal_report else None,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cross-platform OS sealing for SecondBrain immutable plane")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print JSON output")

    def add_mode_switch(p: argparse.ArgumentParser) -> None:
        grp = p.add_mutually_exclusive_group()
        grp.add_argument("--dry-run", action="store_true", help="Preview without modifying disk (default)")
        grp.add_argument("--apply", action="store_true", help="Apply changes to disk")

    common(sub.add_parser("status", help="Inspect read-only OS seal status"))

    p_seal = sub.add_parser("seal", help="Apply soft/hard/off OS sealing to immutable plane")
    common(p_seal)
    p_seal.add_argument("--mode", choices=["off", "soft", "hard"], default=None, help="Seal mode (default: soft when unconfigured)")
    p_seal.add_argument("--grace-days", type=int, default=None, help="Append-only grace period in days")
    p_seal.add_argument("--path", dest="paths", action="append", default=None, help="Specific immutable path (repeatable)")
    add_mode_switch(p_seal)

    p_unseal = sub.add_parser("unseal", help="Temporarily unseal specific immutable file(s)")
    common(p_unseal)
    p_unseal.add_argument("--path", dest="paths", action="append", required=True, help="Target path to unseal (repeatable)")
    p_unseal.add_argument("--reason", required=True, help="Audit reason for unsealing")
    add_mode_switch(p_unseal)

    p_ext = sub.add_parser("extract-out", help="Audited extract from immutable to curated + tombstone + reseal")
    common(p_ext)
    p_ext.add_argument("--coordinate", required=True, help="Source coordinate <rel_path>#<entry_id>")
    p_ext.add_argument("--to-dir", type=Path, default=None, help="Destination curated directory")
    p_ext.add_argument("--reason", required=True, help="Audit reason for extraction")
    add_mode_switch(p_ext)

    p_red = sub.add_parser("redact", help="Audited in-place tombstone redaction + integrity reseal + OS re-seal")
    common(p_red)
    p_red.add_argument("--coordinate", required=True, help="Source coordinate <rel_path>#<entry_id>")
    p_red.add_argument("--reason", required=True, help="Audit reason for redaction")
    add_mode_switch(p_red)

    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            rep = seal_status(args.root, vault=args.vault)
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(
                    f"seal configured={rep['configured']} mode={rep['configured_mode']} "
                    f"effective={rep['effective_level']} files={rep['immutable_files']} "
                    f"readonly={rep['sealed_readonly']} append={rep['sealed_append']} unsealed={rep['unsealed']}"
                )
            return 0

        dry_run = not bool(getattr(args, "apply", False))
        if args.cmd == "seal":
            rep = apply_seal(
                args.root,
                mode=args.mode,
                grace_days=args.grace_days,
                dry_run=dry_run,
                vault=args.vault,
                paths=args.paths,
            )
        elif args.cmd == "unseal":
            rep = unseal_paths(
                args.root,
                args.paths,
                reason=args.reason,
                dry_run=dry_run,
                vault=args.vault,
            )
        elif args.cmd == "extract-out":
            rep = unseal_and_transform(
                args.root,
                coordinate=args.coordinate,
                action="extract",
                reason=args.reason,
                target_dir=args.to_dir,
                dry_run=dry_run,
                vault=args.vault,
            )
        else:
            rep = unseal_and_transform(
                args.root,
                coordinate=args.coordinate,
                action="redact",
                reason=args.reason,
                dry_run=dry_run,
                vault=args.vault,
            )

        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(rep, ensure_ascii=False))
        return 0
    except (SealError, ValueError, RuntimeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
