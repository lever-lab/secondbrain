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
import hashlib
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
from lever_secondbrain.runtime.toml_compat import load_toml_file, loads as load_toml_str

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
        getattr(errno, "ENOTTY", None),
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
_PRIV_ERROR_FRAGMENTS = (
    "permission denied",
    "operation not permitted",
    "access is denied",
)
_EXCLUDED_WALK_NAMES = frozenset({".DS_Store", ".git", ".runtime"})
_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_WIN_ANY_ACE_RE = re.compile(r"^([^:\r\n]+?):((?:\([^)]+\))+)$")
_WIN_OWNER_LINE_RE = re.compile(r"^\s*Owner\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_TOMBSTONE_MARKERS = ("<!-- sb-extracted", "<!-- sb-redacted")
_TOMBSTONE_LINE_RE = re.compile(r"^(?:\[extracted to |\[redacted \|)")

DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:__|\.md$|[-_.])")
FRONTMATTER_DATE_RE = re.compile(r"^\s*date\s*:\s*[\"']?(\d{4}-\d{2}-\d{2})[\"']?\s*(?:#.*)?$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
ChflagsFn = Callable[[Path, int], None]
ChmodFn = Callable[[Path, int], None]
WinAttrsFn = Callable[[Path, Optional[bool]], bool]
WinOwnerFn = Callable[[Path], Optional[str]]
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


def _win_native_owner_is_admin(path: Path) -> bool | None:
    """Best-effort native Win32 owner check (S-1-5-32-544 = BUILTIN\\Administrators)."""
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        return None
    try:
        advapi32 = ctypes.windll.advapi32
        k32 = ctypes.windll.kernel32
        owner_sid = ctypes.c_void_p()
        sd = ctypes.c_void_p()
        # SE_FILE_OBJECT = 1, OWNER_SECURITY_INFORMATION = 1
        rc = advapi32.GetNamedSecurityInfoW(
            ctypes.c_wchar_p(str(path)),
            1,
            1,
            ctypes.byref(owner_sid),
            None,
            None,
            None,
            ctypes.byref(sd),
        )
        if rc != 0 or not owner_sid.value:
            return None
        try:
            sid_str = ctypes.c_wchar_p()
            if advapi32.ConvertSidToStringSidW(owner_sid, ctypes.byref(sid_str)):
                try:
                    return str(sid_str.value) == "S-1-5-32-544"
                finally:
                    k32.LocalFree(sid_str)
            return None
        finally:
            if sd.value:
                k32.LocalFree(sd)
    except Exception:
        return None


def _is_unsupported_oserror(exc: OSError) -> bool:
    if exc.errno in _UNSUPPORTED_ERRNOS:
        return True
    msg = str(exc).lower()
    return any(frag in msg for frag in _UNSUPPORTED_TEXT_FRAGMENTS)


def _is_unsupported_cmd_output(proc: subprocess.CompletedProcess[str]) -> bool:
    msg = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
    return any(frag in msg for frag in _UNSUPPORTED_TEXT_FRAGMENTS)


def _is_priv_cmd_output(proc: subprocess.CompletedProcess[str]) -> bool:
    msg = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
    return any(frag in msg for frag in _PRIV_ERROR_FRAGMENTS)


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
        raise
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


def _winning_immutable_seal_mode(
    resolved: Path,
    policy: Any,
) -> Literal["readonly", "append_grace"] | None:
    """Return the effective ``seal_mode`` only when ``resolved`` classifies as ``immutable``."""
    from lever_secondbrain.runtime import planes as runtime_planes

    if runtime_planes.classify_path(resolved, policy=policy) != "immutable":
        return None
    best: Any = None
    best_score: tuple[int, int] = (-1, -1)
    for b in policy.bindings:
        if b.plane != "immutable":
            continue
        matched = (resolved == b.path) if b.kind == "file" else _is_under(resolved, b.path)
        if not matched:
            continue
        mode_rank = 2 if b.seal_mode == "readonly" else (1 if b.seal_mode == "append_grace" else 0)
        score = (len(b.path.parts), mode_rank)
        if score > best_score:
            best_score = score
            best = b
    if best is None or best.seal_mode == "none":
        return None
    return best.seal_mode  # type: ignore[return-value]


def _discover_immutable_targets(
    root: Path,
    vault: Path | None,
    *,
    explicit_paths: Iterable[Path | str] | None = None,
) -> tuple[list[_SealTarget], list[dict[str, str]]]:
    from lever_secondbrain.runtime import paths as runtime_paths
    from lever_secondbrain.runtime import planes as runtime_planes
    from lever_secondbrain.runtime import privacy

    policy = runtime_planes.resolve_planes(root, vault)
    vdir = policy.vault_dir
    mdir = runtime_paths.memory_dir(root, vdir).resolve()
    allowed_roots = (vdir.resolve(), policy.repo_root.resolve())
    bindings = [b for b in runtime_planes.plane_paths("immutable", policy=policy) if b.seal_mode != "none"]

    selected: dict[Path, _SealTarget] = {}
    discovery_errors: list[dict[str, str]] = []

    def _rel_error_path(p: Path) -> str:
        if _is_under(p, vdir):
            return p.relative_to(vdir).as_posix()
        if _is_under(p, policy.repo_root):
            return p.relative_to(policy.repo_root).as_posix()
        return str(p)

    def _register(fp: Path, *, strict: bool = False) -> None:
        if fp.name in _EXCLUDED_WALK_NAMES:
            if strict:
                raise SealError(f"refusing excluded system path: {fp!s}")
            return
        try:
            is_sym = fp.is_symlink()
            is_reg = fp.is_file()
        except OSError as exc:
            if strict:
                raise SealError(f"cannot inspect target path {fp!s}: {exc}") from exc
            discovery_errors.append({"path": _rel_error_path(fp), "error": str(exc)})
            return
        if is_sym:
            if strict:
                raise SealError(f"refusing symlink path: {fp!s}")
            return
        if not is_reg:
            if strict:
                raise SealError(f"target path is not a regular file: {fp!s}")
            return
        if privacy.is_protected_path(fp, vdir) or privacy.is_protected_path(fp, policy.repo_root):
            if strict:
                raise SealError(f"refusing protected path: {fp!s}")
            return
        try:
            resolved = fp.resolve(strict=True)
        except OSError as exc:
            if strict:
                raise SealError(f"cannot resolve target path {fp!s}: {exc}") from exc
            discovery_errors.append({"path": _rel_error_path(fp), "error": str(exc)})
            return
        if not any(_is_under(resolved, base) for base in allowed_roots):
            if strict:
                raise SealError(f"target path escapes repository/vault root: {fp!s}")
            return
        if resolved.name in _EXCLUDED_WALK_NAMES:
            if strict:
                raise SealError(f"refusing excluded system path: {resolved!s}")
            return
        try:
            effective_mode = _winning_immutable_seal_mode(resolved, policy)
        except (ValueError, OSError) as exc:
            if strict:
                raise SealError(f"cannot classify target path {fp!s}: {exc}") from exc
            discovery_errors.append({"path": _rel_error_path(fp), "error": str(exc)})
            return
        if effective_mode is None:
            if strict:
                raise SealError(f"target path is not in sealable immutable plane: {fp!s}")
            return
        if resolved in selected:
            return
        rel_posix = (
            resolved.relative_to(vdir).as_posix()
            if _is_under(resolved, vdir)
            else resolved.relative_to(policy.repo_root).as_posix()
        )
        selected[resolved] = _SealTarget(path=resolved, rel_vault_posix=rel_posix, seal_mode=effective_mode)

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
                try:
                    exists = cand.exists()
                except OSError as exc:
                    raise SealError(f"cannot inspect target path {raw!s}: {exc}") from exc
                if exists:
                    chosen = cand
                    break
            if chosen is None:
                raise SealError(f"target path does not exist: {raw!s}")
            if chosen.is_dir():
                raise SealError(f"refusing to seal directory directly: {raw!s}")
            if privacy.is_protected_path(chosen, vdir) or privacy.is_protected_path(chosen, policy.repo_root):
                raise SealError(f"refusing to seal protected path: {raw!s}")
            try:
                resolved = chosen.resolve(strict=True)
            except OSError as exc:
                raise SealError(f"cannot resolve target path {raw!s}: {exc}") from exc
            if not any(_is_under(resolved, base) for base in allowed_roots):
                raise SealError(f"target path escapes repository/vault root: {raw!s}")
            effective_mode = _winning_immutable_seal_mode(resolved, policy)
            if effective_mode is None:
                raise SealError(f"target path is not in sealable immutable plane: {raw!s}")
            _register(resolved, strict=True)
        return sorted(selected.values(), key=lambda t: t.rel_vault_posix), []

    for b in bindings:
        if b.kind == "file":
            _register(b.path)
            continue
        try:
            if not b.path.is_dir() or b.path.is_symlink():
                continue
        except OSError as exc:
            discovery_errors.append({"path": _rel_error_path(b.path), "error": str(exc)})
            continue

        def _on_walk_error(exc: OSError, base_path: Path = b.path) -> None:
            err_name = getattr(exc, "filename", None)
            ep = Path(err_name) if err_name else base_path
            if privacy.is_protected_path(ep, vdir) or privacy.is_protected_path(ep, policy.repo_root):
                return
            discovery_errors.append({"path": _rel_error_path(ep), "error": str(exc)})

        for cur_dir, dirnames, filenames in os.walk(b.path, followlinks=False, onerror=_on_walk_error):
            cur_path = Path(cur_dir)
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d in _EXCLUDED_WALK_NAMES:
                    continue
                cand_d = cur_path / d
                try:
                    is_sym_d = cand_d.is_symlink()
                except OSError as exc:
                    discovery_errors.append({"path": _rel_error_path(cand_d), "error": str(exc)})
                    continue
                if is_sym_d:
                    continue
                if privacy.is_protected_path(cand_d, vdir) or privacy.is_protected_path(cand_d, policy.repo_root):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fn in sorted(filenames):
                if fn in _EXCLUDED_WALK_NAMES:
                    continue
                _register(cur_path / fn)

    return sorted(selected.values(), key=lambda t: t.rel_vault_posix), discovery_errors


def _collect_immutable_targets(
    root: Path,
    vault: Path | None,
    *,
    explicit_paths: Iterable[Path | str] | None = None,
) -> list[_SealTarget]:
    targets, errors = _discover_immutable_targets(root, vault, explicit_paths=explicit_paths)
    if errors:
        first = errors[0]
        raise SealError(f"failed to discover immutable target {first['path']}: {first['error']}")
    return targets


def _format_toml_key(key: str) -> str:
    if _TOML_BARE_KEY_RE.fullmatch(key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _dump_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, dt.time):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_dump_toml_value(v) for v in value) + "]"
    raise SealError(f"unsupported TOML value type: {type(value).__name__}")


def _dump_toml_table(data: dict[str, Any]) -> str:
    lines: list[str] = ["# Managed by lever_secondbrain.runtime.seal", ""]

    def _is_array_of_tables(val: Any) -> bool:
        return isinstance(val, list) and bool(val) and all(isinstance(item, dict) for item in val)

    def _emit_array_items(items: list[dict[str, Any]], header_prefix: list[str]) -> None:
        arr_header = ".".join(_format_toml_key(p) for p in header_prefix)
        for item in items:
            lines.append(f"[[{arr_header}]]")
            item_scalars: list[tuple[str, Any]] = []
            item_subtables: list[tuple[str, dict[str, Any]]] = []
            item_arrays: list[tuple[str, list[dict[str, Any]]]] = []
            for ik, iv in item.items():
                if isinstance(iv, dict):
                    item_subtables.append((ik, iv))
                elif _is_array_of_tables(iv):
                    item_arrays.append((ik, iv))
                else:
                    item_scalars.append((ik, iv))
            for ik, iv in item_scalars:
                lines.append(f"{_format_toml_key(ik)} = {_dump_toml_value(iv)}")
            lines.append("")
            for ik, sub in item_subtables:
                _emit_table(sub, [*header_prefix, ik])
            for ik, nested_arr in item_arrays:
                _emit_array_items(nested_arr, [*header_prefix, ik])

    def _emit_table(tbl: dict[str, Any], prefix: list[str]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        array_tables: list[tuple[str, list[dict[str, Any]]]] = []
        for k, v in tbl.items():
            if isinstance(v, dict):
                subtables.append((k, v))
            elif _is_array_of_tables(v):
                array_tables.append((k, v))
            else:
                scalars.append((k, v))
        if prefix and (scalars or (not subtables and not array_tables)):
            header = ".".join(_format_toml_key(p) for p in prefix)
            lines.append(f"[{header}]")
            for k, v in scalars:
                suffix = (
                    " # quota-ok: offline multi-device backfill grace window (days)"
                    if prefix == ["seal"] and k == "grace_days"
                    else ""
                )
                lines.append(f"{_format_toml_key(k)} = {_dump_toml_value(v)}{suffix}")
            lines.append("")
        for k, sub in subtables:
            _emit_table(sub, [*prefix, k])
        for k, items in array_tables:
            _emit_array_items(items, [*prefix, k])

    for k, v in data.items():
        if not isinstance(v, dict) and not _is_array_of_tables(v):
            lines.append(f"{_format_toml_key(k)} = {_dump_toml_value(v)}")
    if any(not isinstance(v, dict) and not _is_array_of_tables(v) for v in data.values()):
        lines.append("")
    for k, v in data.items():
        if isinstance(v, dict):
            _emit_table(v, [k])
        elif _is_array_of_tables(v):
            _emit_array_items(v, [k])

    return "\n".join(lines).rstrip() + "\n"


def _atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    preserve_stat: os.stat_result | None = None,
    inherit_parent_owner: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            if os.name == "posix":
                raw_fd = fh.fileno()
                euid = os.geteuid() if hasattr(os, "geteuid") else None
                if preserve_stat is not None:
                    target_mode = stat.S_IMODE(preserve_stat.st_mode)
                    if euid == 0:
                        if preserve_stat.st_uid == 0 and (target_mode & 0o044) == 0:
                            target_mode |= 0o044
                        if hasattr(os, "fchown"):
                            try:
                                os.fchown(raw_fd, preserve_stat.st_uid, preserve_stat.st_gid)
                            except OSError:
                                pass
                    if hasattr(os, "fchmod"):
                        try:
                            os.fchmod(raw_fd, target_mode)
                        except OSError:
                            pass
                elif inherit_parent_owner and euid == 0:
                    try:
                        parent_st = os.stat(path.parent)
                    except OSError:
                        parent_st = None
                    if parent_st is not None and parent_st.st_uid != 0 and hasattr(os, "fchown"):
                        try:
                            os.fchown(raw_fd, parent_st.st_uid, parent_st.st_gid)
                        except OSError:
                            if hasattr(os, "fchmod"):
                                try:
                                    os.fchmod(raw_fd, 0o644)
                                except OSError:
                                    pass
                        else:
                            if hasattr(os, "fchmod"):
                                try:
                                    os.fchmod(raw_fd, 0o600)
                                except OSError:
                                    pass
                    elif hasattr(os, "fchmod"):
                        try:
                            os.fchmod(raw_fd, 0o644)
                        except OSError:
                            pass
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    preserve_stat: os.stat_result | None = None,
    inherit_parent_owner: bool = False,
) -> None:
    _atomic_write_bytes(
        path,
        text.encode("utf-8"),
        preserve_stat=preserve_stat,
        inherit_parent_owner=inherit_parent_owner,
    )


def _persist_seal_config(root: Path, *, mode: str, grace_days: int) -> Path:
    from lever_secondbrain.runtime import config as runtime_config

    hpath = runtime_config.hardening_config_path(root)
    lock_path = root / ".runtime" / "locks" / "hardening.lock"
    with file_lock(lock_path):
        original_data: dict[str, Any] = {}
        try:
            st = os.lstat(hpath)
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise SealError(f"cannot inspect {hpath.name}: {exc}") from exc

        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise SealError(f"refusing symlinked config file: {hpath}")
            if not stat.S_ISREG(st.st_mode):
                raise SealError(f"refusing non-regular config file: {hpath}")
            try:
                loaded = load_toml_file(hpath)
            except Exception as exc:  # noqa: BLE001
                raise SealError(f"cannot update corrupt {hpath.name}: {exc}") from exc
            if not isinstance(loaded, dict):
                raise SealError(f"invalid {hpath.name}: top-level table expected")
            original_data = dict(loaded)
        data = dict(original_data)
        if "seal" in data and not isinstance(data["seal"], dict):
            raise SealError(
                f"invalid {hpath.name}: [seal] must be a table, got {type(data['seal']).__name__}"
            )
        seal_section = dict(data.get("seal") or {}) if "seal" in data else {}
        seal_section["mode"] = mode
        seal_section["grace_days"] = int(grace_days)

        # Skip rewriting when [seal] already matches (preserves user comments & avoids root churn).
        if st is not None and original_data.get("seal") == seal_section:
            if (
                os.name == "posix"
                and hasattr(os, "geteuid")
                and os.geteuid() == 0
                and st.st_uid == 0
                and (stat.S_IMODE(st.st_mode) & 0o044) == 0
            ):
                try:
                    os.chmod(hpath, stat.S_IMODE(st.st_mode) | 0o044)
                except OSError:
                    pass
            return hpath

        data["seal"] = seal_section

        serialized = _dump_toml_table(data)
        try:
            reparsed = load_toml_str(serialized)
        except Exception as exc:  # noqa: BLE001
            raise SealError(f"refusing to write invalid TOML to {hpath.name}: {exc}") from exc

        orig_non_seal = {k: v for k, v in original_data.items() if k != "seal"}
        new_non_seal = {k: v for k, v in reparsed.items() if k != "seal"}
        if orig_non_seal != new_non_seal or reparsed.get("seal") != seal_section:
            raise SealError(f"refusing to overwrite {hpath.name}: TOML round-trip verification failed")

        _atomic_write_text(
            hpath,
            serialized,
            preserve_stat=st,
            inherit_parent_owner=True,
        )
    return hpath


def _linux_read_attrs(
    path: Path,
    runner: CommandRunner,
) -> tuple[str | None, bool, str | None]:
    """Run ``lsattr -d`` and return ``(attr_flags_str, unsupported_fs, reason)``."""
    try:
        proc = runner(["lsattr", "-d", str(path)])
    except FileNotFoundError:
        return None, True, "lsattr command not found"
    except PermissionError as exc:
        return None, False, str(exc)
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return None, False, str(exc)
        return None, _is_unsupported_oserror(exc), str(exc)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip() or f"lsattr exited {proc.returncode}"
        if _is_priv_cmd_output(proc):
            return None, False, msg
        if _is_unsupported_cmd_output(proc):
            return None, True, msg
        return None, False, msg
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None, False, "empty lsattr output"
    tokens = lines[0].split()
    if len(tokens) < 2 or not re.fullmatch(r"[A-Za-z-]+", tokens[0]):
        return None, False, f"malformed lsattr output: {lines[0]!r}"
    return tokens[0], False, None


def _win_owner_matches_admin(owner: str) -> bool:
    norm = owner.strip().lower()
    return norm == "administrators" or norm.endswith("\\administrators") or norm == "s-1-5-32-544"


def _parse_win_icacls(
    path: Path,
    stdout: str,
    *,
    win_owner_fn: WinOwnerFn | None,
) -> tuple[str, str, str | None]:
    """Parse ``icacls`` output + affirmative owner verification.

    Returns ``(state, level, unverified_reason)``.
    ``state`` is ``readonly`` | ``append`` | ``unsealed`` | ``unverified``.
    """
    owner_match = _WIN_OWNER_LINE_RE.search(stdout or "")
    if win_owner_fn is not None:
        owner_val = win_owner_fn(path)
        if owner_val is None:
            return "unverified", "none", "unable to confirm Windows file owner (Administrators required)"
        if not _win_owner_matches_admin(owner_val):
            return "unverified", "none", f"file owner is {owner_val!r}, expected Administrators"
    elif owner_match is not None:
        owner_val = owner_match.group(1).strip()
        if not _win_owner_matches_admin(owner_val):
            return "unverified", "none", f"file owner is {owner_val!r}, expected Administrators"
    else:
        native_ok = _win_native_owner_is_admin(path)
        if native_ok is not True:
            return "unverified", "none", "unable to confirm file owner is Administrators (S-1-5-32-544)"

    # Strip the target path prefix so special characters in the path (like "(R)") never match ACEs
    path_str = str(path)
    resolved_str = str(path.resolve(strict=False))
    parsed_aces: list[tuple[str, str]] = []
    for raw_ln in (stdout or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.lower().startswith("successfully processed") or _WIN_OWNER_LINE_RE.match(ln):
            continue
        for prefix in (resolved_str, path_str):
            if ln.lower().startswith(prefix.lower()):
                ln = ln[len(prefix) :].strip()
                break
        if not ln:
            continue
        # Every non-empty ACE line must parse cleanly as <principal>:(token)... (principals may contain spaces)
        m_ace = _WIN_ANY_ACE_RE.fullmatch(ln)
        if m_ace is None:
            return "unverified", "none", f"ambiguous icacls ACE line: {ln!r}"
        principal = m_ace.group(1).strip()
        rights = m_ace.group(2)
        if not principal or "(" in principal or ")" in principal:
            return "unverified", "none", f"ambiguous icacls ACE line: {ln!r}"
        parsed_aces.append((principal, rights))

    if not parsed_aces:
        return "unverified", "none", "empty icacls ACL output"

    admin_aces = [
        rights
        for principal, rights in parsed_aces
        if principal.lower() in ("administrators", "builtin\\administrators")
    ]
    if not admin_aces:
        return "unsealed", "none", None

    # Validate every ACE principal and permission token consistently
    _KNOWN_ACL_TOKENS = frozenset({"R", "X", "RX", "W", "M", "F", "AD", "WD", "WO", "DC", "D", "DE", "I", "OI", "CI", "IO", "NP", "GR", "GW", "GE", "GA"})
    _WRITE_ACL_TOKENS = frozenset({"F", "M", "W", "WD", "WO", "AD", "DC", "D", "DE", "GW", "GA"})
    for principal, rights in parsed_aces:
        p_norm = principal.lower()
        tokens = [tok.strip("()").upper() for tok in re.findall(r"\([^)]+\)", rights)]
        ace_parts: set[str] = set()
        for tok in tokens:
            for part in tok.split(","):
                part_clean = part.strip()
                if part_clean:
                    ace_parts.add(part_clean)
        unknown = ace_parts - _KNOWN_ACL_TOKENS
        if unknown:
            return "unverified", "none", f"unsupported icacls token(s) {sorted(unknown)} on {principal!r}"
        if p_norm in ("administrators", "builtin\\administrators"):
            continue
        if ace_parts & _WRITE_ACL_TOKENS or not ace_parts.issubset({"R", "RX"}):
            return "unverified", "none", f"non-Administrators principal {principal!r} has ACL {rights}"

    rights_joined = "".join(admin_aces).upper()
    tokens = [tok.strip("()").upper() for tok in re.findall(r"\([^)]+\)", rights_joined)]
    parts_set: set[str] = set()
    for tok in tokens:
        for part in tok.split(","):
            p = part.strip()
            if p:
                parts_set.add(p)

    # Reject inherited/ambiguous ACL flags when checking strict hard-seal state
    if parts_set & {"I", "OI", "CI", "IO", "NP", "DENY"}:
        return "unverified", "none", f"unexpected/inherited Administrators ACL flags: {rights_joined}"
    if parts_set & {"F", "M", "W", "WD", "GA", "GW"}:
        return "unsealed", "none", None
    if parts_set in ({"RX", "AD"}, {"R", "X", "AD"}):
        return "append", "hard", None
    if parts_set == {"R"}:
        return "readonly", "hard", None
    return "unverified", "none", f"ambiguous Administrators ACL rights: {rights_joined}"


def _inspect_file_seal(
    path: Path,
    plat: str,
    configured_mode: str,
    *,
    runner: CommandRunner,
    stat_fn: StatFn,
    chflags_fn: ChflagsFn | None,
    win_attrs_fn: WinAttrsFn | None,
    win_owner_fn: WinOwnerFn | None = None,
) -> tuple[str, str, bool, str | None]:
    """Return ``(state, level, unsupported_fs, reason)``.

    ``state`` is one of ``readonly`` | ``append`` | ``unsealed`` | ``unverified``.
    ``level`` is one of ``hard`` | ``soft`` | ``none``.
    """
    try:
        st = stat_fn(path)
    except OSError as exc:
        return "unverified", "none", _is_unsupported_oserror(exc), str(exc)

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
            attrs, unsup, reason = _linux_read_attrs(path, runner)
            if attrs is None:
                return "unverified", "none", unsup, reason
            if "i" in attrs:
                return "readonly", "hard", False, None
            if "a" in attrs:
                return "append", "hard", False, None
        if (st.st_mode & 0o222) == 0:
            return "readonly", "soft", False, None
        return "unsealed", "none", False, None

    # Windows ("nt")
    if configured_mode == "hard":
        try:
            proc = runner(["icacls", str(path)])
        except FileNotFoundError:
            return "unverified", "none", True, "icacls command not found"
        except OSError as exc:
            return "unverified", "none", True, str(exc)
        if proc.returncode != 0:
            return "unverified", "none", True, (proc.stderr or proc.stdout).strip() or "icacls failed"
        w_state, w_level, w_reason = _parse_win_icacls(path, proc.stdout or "", win_owner_fn=win_owner_fn)
        if w_level == "hard":
            return w_state, w_level, False, None
        if w_state == "unverified":
            return w_state, w_level, False, w_reason

    try:
        if win_attrs_fn is not None:
            is_ro = bool(win_attrs_fn(path, None))
        elif os.name == "nt" and hasattr(ctypes, "windll"):
            is_ro = _win_native_readonly(path, None)
        else:
            is_ro = (st.st_mode & stat.S_IWRITE) == 0
    except OSError as exc:
        return "unverified", "none", _is_unsupported_oserror(exc), str(exc)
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
    win_owner_fn: WinOwnerFn | None = None,
) -> dict[str, Any]:
    """Strictly read-only status summary of OS sealing on the ``immutable`` plane."""
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths

    root = runtime_paths.repo_root_of(repo_root)
    plat = _current_platform(platform_name)
    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat

    cfg = runtime_config.load_seal_config(root)
    targets, discovery_errors = _discover_immutable_targets(root, vault)

    sealed_readonly = 0
    sealed_append = 0
    within_grace = 0
    unsealed = len(discovery_errors)
    unverified = len(discovery_errors)
    unsealed_outside_grace = len(discovery_errors)
    hard_count = 0
    soft_count = 0
    unsupported_fs = False
    unsupported_reason: str | None = None
    status_errors: list[dict[str, str]] = [dict(e) for e in discovery_errors]
    file_entries: list[dict[str, Any]] = []

    for tgt in targets:
        desired: Literal["readonly", "append"] | str
        tier_error: str | None = None
        try:
            desired = _desired_tier(tgt.seal_mode, tgt.path, cfg.grace_days, today=today)
        except OSError as exc:
            desired = "unknown"
            tier_error = str(exc)

        state, level, unsup, inspect_reason = _inspect_file_seal(
            tgt.path,
            plat,
            cfg.mode,
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=chflags_fn,
            win_attrs_fn=win_attrs_fn,
            win_owner_fn=win_owner_fn,
        )
        file_error = tier_error or (inspect_reason if state == "unverified" or unsup else None)

        if unsup and not unsupported_fs:
            unsupported_fs = True
            unsupported_reason = inspect_reason or tier_error

        if state == "unverified" or tier_error is not None:
            unverified += 1
            unsealed += 1
            if tgt.seal_mode == "readonly" or desired == "readonly":
                unsealed_outside_grace += 1
            is_expected = False
            if file_error:
                status_errors.append({"path": tgt.rel_vault_posix, "error": file_error})
        else:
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

        entry_rec: dict[str, Any] = {
            "path": tgt.rel_vault_posix,
            "binding_mode": tgt.seal_mode,
            "desired_tier": desired,
            "state": state,
            "level": level,
            "compliant": is_expected,
        }
        if file_error:
            entry_rec["error"] = file_error
        file_entries.append(entry_rec)

    if not cfg.configured or cfg.mode == "off":
        if hard_count > 0 and unsealed == 0 and soft_count == 0:
            effective_level = "hard"
        elif (sealed_readonly + sealed_append) > 0:
            effective_level = "soft" if unsealed == 0 else "partial"
        else:
            effective_level = "off"
    elif unsupported_fs and (sealed_readonly + sealed_append) == 0:
        effective_level = "unsupported"
    elif len(targets) == 0 and not discovery_errors:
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
        "unverified": unverified,
        "unsealed_outside_grace": unsealed_outside_grace,
        "unsupported_fs": unsupported_fs,
        "unsupported_reason": unsupported_reason,
        "discovery_errors": discovery_errors,
        "errors": status_errors,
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
    win_owner_fn: WinOwnerFn | None = None,
    privileged: bool = False,
    hard_expected: bool = False,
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
                post_st = stat_fn(path)
                post_flags = int(getattr(post_st, "st_flags", 0))
                if post_flags & ALL_SEAL_FLAGS:
                    raise SealError(f"chflags did not clear seal flags on {path}: {hex(post_flags)}")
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
                attrs, unsup, attr_reason = _linux_read_attrs(path, runner)
                if attrs is None:
                    if hard_expected or not unsup:
                        raise SealError(f"failed to inspect Linux attributes on {path}: {attr_reason}")
                elif "i" in attrs or "a" in attrs:
                    if not privileged:
                        raise SealPrivilegeError(
                            f"unsealing Linux hard attributes on {path} requires root privileges"
                        )
                    proc = runner(["chattr", "-i", "-a", str(path)])
                    if proc.returncode != 0:
                        msg = (proc.stderr or proc.stdout).strip() or f"chattr -i -a exited {proc.returncode}"
                        if _is_priv_cmd_output(proc):
                            raise SealPrivilegeError(msg)
                        raise SealError(msg)
                    after_attrs, after_unsup, after_reason = _linux_read_attrs(path, runner)
                    if after_unsup or after_attrs is None:
                        raise SealError(f"failed to verify chattr removal on {path}: {after_reason}")
                    if "i" in after_attrs or "a" in after_attrs:
                        raise SealError(f"chattr -i -a did not clear flags on {path}: {after_attrs!r}")
                if (st.st_mode & 0o200) == 0:
                    chmod_fn(path, (st.st_mode & 0o777) | 0o200)
                    post_st = stat_fn(path)
                    if (post_st.st_mode & 0o200) == 0:
                        raise SealError(f"chmod did not restore write bit on {path}")
                return "unsealed", False, None

            if mode == "soft":
                if desired == "readonly":
                    if (st.st_mode & 0o222) != 0:
                        chmod_fn(path, (st.st_mode & 0o777) & ~0o222)
                    return "sealed_readonly", False, None
                if (st.st_mode & 0o200) == 0:
                    chmod_fn(path, (st.st_mode & 0o777) | 0o200)
                return "within_grace_writable", False, None

            # hard: chattr with prior attribute preservation & lsattr verification
            attrs, unsup, reason = _linux_read_attrs(path, runner)
            if unsup:
                return "skipped_unsupported", True, reason
            if attrs is None:
                raise SealError(f"failed to inspect Linux attributes on {path}: {reason}")
            had_i = "i" in attrs
            had_a = "a" in attrs
            want_char = "i" if desired == "readonly" else "a"
            clear_flag = "-a" if want_char == "i" else "-i"
            add_flag = f"+{want_char}"

            if (had_i and want_char == "a") or (had_a and want_char == "i"):
                clr = runner(["chattr", clear_flag, str(path)])
                if clr.returncode != 0:
                    msg = (clr.stderr or clr.stdout).strip() or f"chattr {clear_flag} exited {clr.returncode}"
                    if _is_unsupported_cmd_output(clr):
                        return "skipped_unsupported", True, msg
                    if _is_priv_cmd_output(clr):
                        raise SealPrivilegeError(msg)
                    raise SealError(f"failed to clear {clear_flag} on {path}: {msg}")

                restore_flag = "+a" if had_a else "+i"
                restore_char = "a" if had_a else "i"
                try:
                    proc = runner(["chattr", add_flag, str(path)])
                    if proc.returncode != 0:
                        msg = (proc.stderr or proc.stdout).strip() or f"chattr {add_flag} exited {proc.returncode}"
                        raise SealError(f"chattr {add_flag} failed ({msg})")
                    post_attrs, post_unsup, post_reason = _linux_read_attrs(path, runner)
                    if post_unsup or post_attrs is None or want_char not in post_attrs:
                        raise SealError(
                            f"lsattr verification failed after chattr {add_flag} on {path}: "
                            f"{post_reason or post_attrs!r}"
                        )
                except SealError as switch_err:
                    rb = runner(["chattr", restore_flag, str(path)])
                    rb_attrs, rb_unsup, rb_reason = _linux_read_attrs(path, runner)
                    if rb.returncode != 0 or rb_unsup or rb_attrs is None or restore_char not in rb_attrs:
                        rb_msg = (rb.stderr or rb.stdout).strip() or rb_reason or f"lsattr={rb_attrs!r}"
                        raise SealError(
                            f"{switch_err} and rollback {restore_flag} failed/unverified ({rb_msg})"
                        ) from switch_err
                    raise SealError(
                        f"{switch_err}; prior {restore_flag} attribute restored and verified"
                    ) from switch_err
            else:
                if (want_char == "i" and not had_i) or (want_char == "a" and not had_a):
                    proc = runner(["chattr", add_flag, str(path)])
                    if proc.returncode != 0:
                        msg = (proc.stderr or proc.stdout).strip() or f"chattr {add_flag} exited {proc.returncode}"
                        if _is_unsupported_cmd_output(proc) or _is_priv_cmd_output(proc):
                            return "skipped_unsupported", True, msg
                        raise SealError(msg)

                post_attrs, post_unsup, post_reason = _linux_read_attrs(path, runner)
                if post_unsup or post_attrs is None or want_char not in post_attrs:
                    raise SealError(
                        f"lsattr verification failed after chattr {add_flag} on {path}: "
                        f"{post_reason or post_attrs!r}"
                    )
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
            hard_acl_present = False
            probe_err: str | None = None
            try:
                probe = runner(["icacls", str(path)])
            except FileNotFoundError as exc:
                if hard_expected:
                    raise SealError(f"icacls command not found while removing hard ACLs on {path}") from exc
                probe = None
            except OSError as exc:
                if hard_expected or not _is_unsupported_oserror(exc):
                    raise SealError(f"icacls probe failed on {path}: {exc}") from exc
                probe = None

            if probe is not None:
                if probe.returncode != 0:
                    msg = (probe.stderr or probe.stdout).strip() or f"icacls exited {probe.returncode}"
                    if hard_expected or not _is_unsupported_cmd_output(probe):
                        raise SealError(f"icacls probe failed on {path}: {msg}")
                else:
                    w_state, w_level, w_reason = _parse_win_icacls(
                        path, probe.stdout or "", win_owner_fn=win_owner_fn
                    )
                    if w_level == "hard":
                        hard_acl_present = True
                    elif w_state == "unverified":
                        reason_l = str(w_reason or "").lower()
                        is_inconclusive = any(
                            tok in reason_l
                            for tok in ("unable to confirm", "ambiguous", "empty", "unsupported")
                        )
                        if hard_expected or is_inconclusive:
                            probe_err = w_reason
                        if "administrators:(" in (probe.stdout or "").lower():
                            hard_acl_present = True
                    if probe_err is not None and not hard_acl_present:
                        raise SealError(f"inconclusive icacls state on {path}: {probe_err}")

            if hard_acl_present:
                if not privileged:
                    raise SealPrivilegeError(
                        f"removing Windows hard ACLs on {path} requires Administrator privileges"
                    )
                reset_proc = runner(["icacls", str(path), "/reset"])
                if reset_proc.returncode != 0:
                    msg = (reset_proc.stderr or reset_proc.stdout).strip() or f"icacls /reset exited {reset_proc.returncode}"
                    raise SealError(msg)
                verify_proc = runner(["icacls", str(path)])
                if verify_proc.returncode != 0:
                    raise SealError(f"failed to verify icacls /reset on {path}")
                post_state, post_level, post_reason = _parse_win_icacls(
                    path, verify_proc.stdout or "", win_owner_fn=win_owner_fn
                )
                post_reason_l = str(post_reason or "").lower()
                if post_level == "hard" or (
                    post_state == "unverified"
                    and not post_reason_l.startswith("non-administrators principal ")
                    and not post_reason_l.startswith("file owner is ")
                ):
                    raise SealError(
                        f"icacls /reset verification failed on {path}: state={post_state}, reason={post_reason}"
                    )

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
            rb_reset = runner(["icacls", str(path), "/reset"])
            rb_note = "ACL reset attempted" if rb_reset.returncode == 0 else f"ACL reset also failed ({rb_reset.returncode})"
            raise SealError(f"icacls /grant failed after /setowner Administrators ({msg}); {rb_note}")
        verify_proc = runner(["icacls", str(path)])
        if verify_proc.returncode != 0:
            msg = (verify_proc.stderr or verify_proc.stdout).strip() or f"icacls verify exited {verify_proc.returncode}"
            raise SealError(f"failed to verify Windows hard ACL after icacls /grant on {path}: {msg}")
        post_state, post_level, post_reason = _parse_win_icacls(
            path, verify_proc.stdout or "", win_owner_fn=win_owner_fn
        )
        if post_level != "hard" or post_state != desired:
            raise SealError(
                f"icacls verification failed on {path}: expected state={desired!r}/hard, "
                f"got state={post_state!r}/level={post_level!r} ({post_reason})"
            )
        return ("sealed_readonly" if desired == "readonly" else "sealed_append"), False, None
    except SealPrivilegeError:
        raise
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
            post_flags = int(getattr(stat_fn(path), "st_flags", 0))
            if post_flags & mask:
                raise SealError(f"chflags did not clear seal flags on {path}: {hex(post_flags)}")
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
    win_owner_fn: WinOwnerFn | None = None,
    privileged_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Apply ``off``/``soft``/``hard`` OS sealing across the ``immutable`` plane."""
    from lever_secondbrain.capture.writer import load_paths
    from lever_secondbrain.runtime import config as runtime_config
    from lever_secondbrain.runtime import paths as runtime_paths

    root = runtime_paths.repo_root_of(repo_root)
    plat = _current_platform(platform_name)

    if mode is not None:
        norm_mode = str(mode).strip().lower()
        if norm_mode == "none":
            norm_mode = "off"
        if norm_mode not in runtime_config.SEAL_MODES:
            raise ValueError(f"invalid seal mode {mode!r}; expected one of {runtime_config.SEAL_MODES}")
    else:
        norm_mode = None

    if grace_days is not None:
        if isinstance(grace_days, bool) or not isinstance(grace_days, int) or grace_days < 0:
            raise ValueError("grace_days must be a non-negative integer")

    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    act_chmod = chmod_fn or os.chmod

    def _run_apply() -> dict[str, Any]:
        cfg = runtime_config.load_seal_config(root)
        if norm_mode is not None:
            target_mode: Literal["off", "soft", "hard"] = norm_mode  # type: ignore[assignment]
        elif cfg.configured:
            target_mode = cfg.mode
        else:
            raise ValueError(
                "OS sealing is not configured in .runtime/hardening.toml; "
                "specify --mode soft|hard|off explicitly"
            )

        target_grace_days = grace_days if grace_days is not None else cfg.grace_days

        priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
        if target_mode == "hard" and not dry_run and not priv_ok:
            raise SealPrivilegeError("hard seal mode requires root (POSIX) or Administrator (Windows) privileges")

        targets, discovery_errors = _discover_immutable_targets(root, vault, explicit_paths=paths)

        hard_transition_off = target_mode == "off" and cfg.configured and cfg.mode == "hard"
        if hard_transition_off and not dry_run and not priv_ok:
            raise SealPrivilegeError(
                "transitioning from hard seal to off requires root (POSIX) or Administrator (Windows) privileges"
            )

        if discovery_errors and not dry_run and target_mode in ("hard", "off"):
            first_err = discovery_errors[0]
            raise SealError(
                f"cannot apply {target_mode} seal while immutable target discovery failed "
                f"({first_err['path']}: {first_err['error']})"
            )

        sealed_readonly = 0
        sealed_append = 0
        within_grace = 0
        unsealed = 0
        unsupported_fs = bool(discovery_errors)
        unsupported_reason: str | None = (
            f"{discovery_errors[0]['path']}: {discovery_errors[0]['error']}"
            if discovery_errors
            else None
        )
        actions: list[dict[str, Any]] = []
        had_incomplete_off = False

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
                win_owner_fn=win_owner_fn,
                privileged=priv_ok,
                hard_expected=hard_transition_off,
            )
            if unsup and not unsupported_fs:
                unsupported_fs = True
                unsupported_reason = reason
            if hard_transition_off and (unsup or action != "unsealed"):
                had_incomplete_off = True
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

        if not dry_run and hard_transition_off and (had_incomplete_off or unsupported_fs or discovery_errors):
            return {
                "ok": False,
                "dry_run": False,
                "mode": target_mode,
                "grace_days": target_grace_days,
                "platform": plat,
                "privileged": priv_ok,
                "requires_privilege": False,
                "config_path": None,
                "targets": len(targets),
                "sealed_readonly": sealed_readonly,
                "sealed_append": sealed_append,
                "within_grace": within_grace,
                "unsealed": unsealed,
                "unsupported_fs": unsupported_fs,
                "unsupported_reason": unsupported_reason or "incomplete hard-to-off transition",
                "discovery_errors": discovery_errors,
                "actions": actions,
            }

        # Persist configuration ONLY AFTER all file transitions succeed cleanly
        persisted_config_path: str | None = None
        if not dry_run and paths is None:
            persisted_config_path = str(_persist_seal_config(root, mode=target_mode, grace_days=target_grace_days))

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
            "discovery_errors": discovery_errors,
            "actions": actions,
        }

    if dry_run:
        return _run_apply()
    cache_dir = load_paths(root)["cache"]
    apply_lock = cache_dir / "locks" / "seal_apply.lock"
    with file_lock(apply_lock):
        return _run_apply()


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
    win_owner_fn: WinOwnerFn | None = None,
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

    per_file_hard: dict[Path, bool] = {}
    for tgt in targets:
        file_hard = False
        if plat == "darwin":
            flags = int(getattr(act_stat(tgt.path), "st_flags", 0))
            file_hard = bool(flags & SYS_SEAL_FLAGS)
        elif plat == "linux":
            attrs, _unsup, _r = _linux_read_attrs(tgt.path, act_runner)
            if attrs is not None:
                file_hard = ("i" in attrs) or ("a" in attrs)
            elif cfg.configured and cfg.mode == "hard":
                file_hard = True
        else:
            _st, lvl, _u, _r = _inspect_file_seal(
                tgt.path,
                plat,
                "hard",
                runner=act_runner,
                stat_fn=act_stat,
                chflags_fn=chflags_fn,
                win_attrs_fn=win_attrs_fn,
                win_owner_fn=win_owner_fn,
            )
            file_hard = (lvl == "hard")
            if not file_hard and cfg.configured and cfg.mode == "hard":
                if _st == "unverified":
                    file_hard = True
        per_file_hard[tgt.path] = file_hard

    hard_detected = any(per_file_hard.values())
    priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
    if hard_detected and not dry_run and not priv_ok:
        raise SealPrivilegeError("unsealing hard-sealed files requires root (POSIX) or Administrator (Windows) privileges")

    results: list[dict[str, Any]] = []
    for tgt in targets:
        if dry_run:
            results.append({"path": tgt.rel_vault_posix, "action": "would_unseal", "hard": per_file_hard[tgt.path]})
            continue
        _unseal_one_file(
            tgt.path,
            plat,
            hard_active=per_file_hard[tgt.path],
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=act_chflags,
            chmod_fn=act_chmod,
            win_attrs_fn=win_attrs_fn,
        )
        results.append({"path": tgt.rel_vault_posix, "action": "unsealed", "hard": per_file_hard[tgt.path]})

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


def _split_bytes_lines(data: bytes) -> list[bytes]:
    """Split raw bytes strictly on LF (keeping CRLF/LF bytes intact, never altering Unicode separators)."""
    if not data:
        return []
    out: list[bytes] = []
    start = 0
    while True:
        idx = data.find(b"\n", start)
        if idx == -1:
            if start < len(data):
                out.append(data[start:])
            break
        out.append(data[start : idx + 1])
        start = idx + 1
    return out


def _strip_eol_bytes(line: bytes) -> tuple[bytes, bytes]:
    if line.endswith(b"\r\n"):
        return line[:-2], b"\r\n"
    if line.endswith(b"\n"):
        return line[:-1], b"\n"
    return line, b""


def _find_entry_span_bytes(raw_lines: list[bytes], entry_id: str) -> tuple[int, int, str, list[bytes]]:
    from lever_secondbrain.capture.writer import ID_LINE_RE

    start_idx: int | None = None
    heading_text = ""
    for idx, raw_line in enumerate(raw_lines):
        core, _eol = _strip_eol_bytes(raw_line)
        try:
            decoded = core.decode("utf-8")
        except UnicodeDecodeError:
            continue
        m = ID_LINE_RE.match(decoded)
        if m and m.group(1) == entry_id:
            start_idx = idx
            heading_text = decoded
            break
    if start_idx is None:
        raise SealError(f"entry_id {entry_id!r} not found in file")

    end_idx = len(raw_lines)
    for idx in range(start_idx + 1, len(raw_lines)):
        core, _eol = _strip_eol_bytes(raw_lines[idx])
        try:
            decoded = core.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if ID_LINE_RE.match(decoded):
            end_idx = idx
            break
    return start_idx, end_idx, heading_text, raw_lines[start_idx:end_idx]


def _is_already_transformed(block_text: str, body_lines: list[str]) -> bool:
    if any(marker in block_text for marker in _TOMBSTONE_MARKERS):
        return True
    for ln in body_lines:
        if _TOMBSTONE_LINE_RE.match(ln.strip()):
            return True
    return False


def _create_unique_export_file(
    export_dir: Path,
    safe_stem: str,
    safe_eid: str,
    payload: bytes,
    *,
    root: Path,
    vault: Path | None,
) -> Path:
    from lever_secondbrain.runtime import planes as runtime_planes

    export_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(export_dir), prefix=f".{safe_stem}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    primary_exc: BaseException | None = None
    unlink_exc: OSError | None = None
    published_path: Path | None = None

    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())

        for suffix in ("", *(f"__{i}" for i in range(2, 1000))):
            candidate = export_dir / f"{safe_stem}__{safe_eid}{suffix}.md"
            plane = runtime_planes.classify_path(candidate, repo_root=root, vault=vault)
            if plane != "curated":
                raise runtime_planes.PlaneViolationError(
                    f"extract destination file must classify as 'curated', got {plane!r}: {candidate}"
                )
            try:
                os.link(str(tmp_path), str(candidate))
                published_path = candidate
                break
            except FileExistsError:
                continue
            except OSError as link_exc:
                # Fallback only when filesystem lacks hardlinks (EXDEV/ENOTSUP/EOPNOTSUPP)
                if link_exc.errno in _UNSUPPORTED_ERRNOS or link_exc.errno == getattr(errno, "EXDEV", None) or getattr(link_exc, "winerror", None) == 1:
                    try:
                        ex_fd = os.open(str(candidate), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    except FileExistsError:
                        continue
                    try:
                        with os.fdopen(ex_fd, "wb") as ex_fh:
                            ex_fh.write(payload)
                            ex_fh.flush()
                            os.fsync(ex_fh.fileno())
                    except BaseException:
                        try:
                            candidate.unlink()
                        except OSError:
                            pass
                        raise
                    published_path = candidate
                    break
                raise

        if published_path is None:
            raise SealError(f"could not allocate unique export filename in {export_dir}")
    except BaseException as exc:
        primary_exc = exc
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            unlink_exc = exc

    if primary_exc is not None and unlink_exc is not None:
        raise SealError(f"{primary_exc}; failed to remove staged temp export {tmp_path}: {unlink_exc}") from primary_exc
    if primary_exc is not None:
        raise primary_exc
    if unlink_exc is not None:
        if published_path is not None and published_path.exists():
            try:
                published_path.unlink()
            except OSError as pub_ul_exc:
                raise SealError(
                    f"failed to remove staged temp export {tmp_path} ({unlink_exc}) and "
                    f"cleanup of {published_path} failed ({pub_ul_exc})"
                ) from unlink_exc
        raise SealError(f"failed to remove staged temp export {tmp_path}: {unlink_exc}") from unlink_exc
    assert published_path is not None
    return published_path


def _verify_effective_seal(
    target: Path,
    plat: str,
    restore_mode: Literal["off", "soft", "hard"],
    grace_days: int,
    *,
    binding_seal_mode: Literal["readonly", "append_grace"] = "append_grace",
    today: dt.date | None,
    runner: CommandRunner,
    stat_fn: StatFn,
    chflags_fn: ChflagsFn | None,
    win_attrs_fn: WinAttrsFn | None,
    win_owner_fn: WinOwnerFn | None,
) -> str | None:
    """Return None if effective protection matches ``restore_mode``, else an error description."""
    if restore_mode == "off":
        return None
    desired = _desired_tier(binding_seal_mode, target, grace_days, today=today)
    state, level, unsup, reason = _inspect_file_seal(
        target,
        plat,
        restore_mode,
        runner=runner,
        stat_fn=stat_fn,
        chflags_fn=chflags_fn,
        win_attrs_fn=win_attrs_fn,
        win_owner_fn=win_owner_fn,
    )
    if unsup:
        return f"unsupported filesystem during re-seal verification: {reason}"
    if state == "unverified":
        return f"re-seal verification failed: {reason}"
    if restore_mode == "hard":
        if level != "hard":
            return f"expected hard seal level, got {level!r} (state={state!r})"
        if state != desired:
            return f"expected hard state {desired!r}, got {state!r}"
        return None
    # soft
    if plat == "darwin":
        if state != desired:
            return f"expected soft chflags state {desired!r}, got {state!r}"
        return None
    if desired == "readonly" and state != "readonly":
        return f"expected soft readonly state, got {state!r}"
    return None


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
    today: dt.date | None = None,
    runner: CommandRunner | None = None,
    stat_fn: StatFn | None = None,
    chflags_fn: ChflagsFn | None = None,
    chmod_fn: ChmodFn | None = None,
    win_attrs_fn: WinAttrsFn | None = None,
    win_owner_fn: WinOwnerFn | None = None,
) -> dict[str, Any]:
    """Audited one-way-door surgery: lock -> verify -> unseal -> extract/redact -> reseal chain -> re-seal OS."""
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
    paths = load_paths(root)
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

    # Curated destination validation (rejects both immutable and ephemeral destinations)
    export_dir: Path | None = None
    export_path_preview: Path | None = None
    safe_stem = _SAFE_FILENAME_RE.sub("-", resolved_target.stem).strip("-") or "entry"
    safe_eid = _SAFE_FILENAME_RE.sub("-", entry_id).strip("-") or "id"
    if action == "extract":
        export_dir = (
            Path(target_dir)
            if target_dir is not None
            else (runtime_paths.spaces_dir(root, vault) / "curated-exports")
        )
        dir_plane = runtime_planes.classify_path(export_dir, repo_root=root, vault=vault)
        if dir_plane != "curated":
            raise runtime_planes.PlaneViolationError(
                f"extract destination directory must classify as 'curated', got {dir_plane!r}: {export_dir}"
            )
        export_path_preview = export_dir / f"{safe_stem}__{safe_eid}.md"
        file_plane = runtime_planes.classify_path(export_path_preview, repo_root=root, vault=vault)
        if file_plane != "curated":
            raise runtime_planes.PlaneViolationError(
                f"extract destination file must classify as 'curated', got {file_plane!r}: {export_path_preview}"
            )

    plat = _current_platform(platform_name)
    cfg = runtime_config.load_seal_config(root)
    act_runner = runner or _default_runner
    act_stat = stat_fn or os.stat
    act_chflags = chflags_fn or _default_chflags
    act_chmod = chmod_fn or os.chmod

    def _prepare_payload() -> tuple[bytes, Callable[[Optional[Path]], tuple[bytes, str]], str, bytes, str, bool, bool]:
        ig_initialized = IG.state_path(root).exists()
        if ig_initialized:
            iv = IG.verify_integrity(root, vault=vault, advance=False)
            if not iv.get("ok"):
                raise SealIntegrityError(
                    "refusing surgical transform: integrity verification failed before mutation "
                    f"({iv.get('error') or 'corrupt chain or tampered files'})"
                )

        orig_bytes = resolved_target.read_bytes()
        raw_lines = _split_bytes_lines(orig_bytes)
        start_idx, end_idx, _heading_line, block_raw_lines = _find_entry_span_bytes(raw_lines, entry_id)
        block_text = b"".join(block_raw_lines).decode("utf-8")
        if action == "extract" and privacy.has_stop_marker(block_text):
            raise SealError(f"refusing to extract entry containing stop marker: {coordinate}")

        _head_core, entry_eol = _strip_eol_bytes(block_raw_lines[0])
        if not entry_eol:
            entry_eol = b"\n"

        after_heading_raw = block_raw_lines[1:]
        after_heading_lines = [_strip_eol_bytes(ln)[0].decode("utf-8") for ln in after_heading_raw]
        if _is_already_transformed(block_text, after_heading_lines):
            raise SealError(f"entry {coordinate} was already transformed; refusing repeated {action}")

        has_meta = bool(after_heading_lines and parse_meta_comment(after_heading_lines[0]))
        meta_line_raw = after_heading_raw[0] if has_meta else None
        body_raw_slice = after_heading_raw[1:] if has_meta else after_heading_raw

        # Strip ONLY a single inter-entry trailing blank line when another entry follows
        body_for_export_raw = list(body_raw_slice)
        if end_idx < len(raw_lines) and body_for_export_raw and _strip_eol_bytes(body_for_export_raw[-1])[0] == b"":
            body_for_export_raw.pop()

        orig_state, orig_level, _u, _ur = _inspect_file_seal(
            resolved_target,
            plat,
            "hard" if plat in ("linux", "nt") else cfg.mode,
            runner=act_runner,
            stat_fn=act_stat,
            chflags_fn=chflags_fn,
            win_attrs_fn=win_attrs_fn,
            win_owner_fn=win_owner_fn,
        )
        hard_active = (cfg.configured and cfg.mode == "hard") or (orig_level == "hard")
        priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
        if hard_active and not dry_run and not priv_ok:
            raise SealPrivilegeError(
                "unseal_and_transform under hard seal requires root (POSIX) or Administrator (Windows) privileges"
            )

        now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        safe_reason = clean_reason.replace("|", "/").replace("]", ")").replace("-->", "-- >")
        marker_comment = f"<!-- sb-{action}ed | ts: {now_iso} -->"

        if action == "extract":
            export_header_lines = [
                "---",
                "schema: sb-curated-export-v1",
                f"source_coordinate: {mem_rel_posix}#{entry_id}",
                f"extracted_at: {now_iso}",
                f"reason: {safe_reason}",
                "---",
                "",
            ]
            export_chunks: list[bytes] = [
                (ln.encode("utf-8") + entry_eol) for ln in export_header_lines
            ]
            export_chunks.append(block_raw_lines[0])
            if not block_raw_lines[0].endswith((b"\r\n", b"\n")):
                export_chunks.append(entry_eol)
            if meta_line_raw is not None:
                export_chunks.append(meta_line_raw)
                if not meta_line_raw.endswith((b"\r\n", b"\n")):
                    export_chunks.append(entry_eol)
            for raw_ln in body_for_export_raw:
                core_b, ln_eol = _strip_eol_bytes(raw_ln)
                unescaped_ln = unescape_entry_body(core_b.decode("utf-8"))
                export_chunks.append(unescaped_ln.encode("utf-8") + ln_eol)
            export_bytes = b"".join(export_chunks)
        else:
            export_bytes = b""

        vdir = vault.resolve() if vault is not None else paths["vault"].resolve()

        def _build_updated_bytes(actual_export_path: Path | None) -> tuple[bytes, str]:
            if action == "extract":
                assert actual_export_path is not None
                resolved_exp = actual_export_path.resolve(strict=False)
                export_rel = (
                    resolved_exp.relative_to(vdir).as_posix()
                    if _is_under(resolved_exp, vdir)
                    else actual_export_path.name
                )
                tombstone_line = f"[extracted to {export_rel} | ts: {now_iso} | reason: {safe_reason}]"
            else:
                tombstone_line = f"[redacted | ts: {now_iso} | reason: {safe_reason}]"

            last_retained = meta_line_raw if meta_line_raw is not None else block_raw_lines[0]
            new_block_bytes: list[bytes] = [block_raw_lines[0]]
            if meta_line_raw is not None:
                new_block_bytes.append(meta_line_raw)
            if not last_retained.endswith((b"\r\n", b"\n")):
                new_block_bytes.append(entry_eol)
            new_block_bytes.append(marker_comment.encode("utf-8") + entry_eol)
            new_block_bytes.append(tombstone_line.encode("utf-8") + entry_eol)
            if end_idx < len(raw_lines):
                new_block_bytes.append(entry_eol)

            updated_bytes = b"".join(raw_lines[:start_idx]) + b"".join(new_block_bytes) + b"".join(raw_lines[end_idx:])
            return updated_bytes, tombstone_line

        return orig_bytes, _build_updated_bytes, orig_state, export_bytes, orig_level, hard_active, ig_initialized

    if dry_run:
        _orig_b, _build_upd, orig_state, _exp_b, _orig_lvl, hard_active, ig_initialized = _prepare_payload()
        priv_ok = privileged_fn() if privileged_fn is not None else is_privileged(platform_name=plat)
        return {
            "ok": True,
            "status": "dry_run",
            "dry_run": True,
            "action": action,
            "coordinate": f"{mem_rel_posix}#{entry_id}",
            "target_file": str(resolved_target),
            "export_path": str(export_path_preview) if export_path_preview is not None else None,
            "reason": clean_reason,
            "integrity_initialized": ig_initialized,
            "integrity_ok": True if ig_initialized else None,
            "requires_privilege": hard_active,
            "privileged": priv_ok,
            "would_reseal_integrity": ig_initialized,
            "would_reseal_os": bool((cfg.configured and cfg.mode != "off") or orig_state != "unsealed"),
        }

    # Acquire the exact same capture lock used by capture.writer.append_entries() using canonical realpath
    lock_dir = paths["cache"] / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_key = hashlib.sha256(str(resolved_target).encode("utf-8")).hexdigest()[:16]
    capture_lock_path = lock_dir / f"capture-{lock_key}.lock"

    with file_lock(capture_lock_path):
        orig_bytes, build_updated_bytes, orig_state, export_bytes, orig_level, _hard, ig_initialized = _prepare_payload()

        created_export_path: Path | None = None
        tombstone_line = ""
        source_replaced = False
        reseal_report: dict[str, Any] | None = None
        primary_exc: BaseException | None = None
        restore_exc: BaseException | None = None

        try:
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
                win_owner_fn=win_owner_fn,
                privileged_fn=privileged_fn,
            )

            if action == "extract":
                assert export_dir is not None
                created_export_path = _create_unique_export_file(
                    export_dir,
                    safe_stem,
                    safe_eid,
                    export_bytes,
                    root=root,
                    vault=vault,
                )

            updated_bytes, tombstone_line = build_updated_bytes(created_export_path)
            _atomic_write_bytes(resolved_target, updated_bytes)
            source_replaced = True

            if ig_initialized:
                reseal_report = IG.reseal_paths(
                    root,
                    [mem_rel_posix],
                    f"{action}: {clean_reason}",
                    vault=vault,
                )
                if not isinstance(reseal_report, dict) or not reseal_report.get("ok"):
                    raise SealIntegrityError("integrity.reseal_paths did not report ok=True")
        except BaseException as exc:
            primary_exc = exc
            rollback_failed = False
            if source_replaced:
                try:
                    _atomic_write_bytes(resolved_target, orig_bytes)
                except BaseException as rb_exc:
                    rollback_failed = True
                    recovery_note = (
                        f"; preserved export copy for recovery at {created_export_path}"
                        if created_export_path is not None
                        else ""
                    )
                    primary_exc = SealError(
                        f"{exc}; failed to roll back source bytes: {rb_exc}{recovery_note}"
                    )
            if not rollback_failed and created_export_path is not None and created_export_path.exists():
                try:
                    created_export_path.unlink()
                except OSError as ul_exc:
                    primary_exc = SealError(
                        f"{primary_exc}; failed to remove staged export file {created_export_path}: {ul_exc}"
                    )
        finally:
            restore_mode: Literal["off", "soft", "hard"] | None = None
            if cfg.configured and cfg.mode != "off":
                restore_mode = cfg.mode
            elif orig_state != "unsealed":
                restore_mode = "hard" if orig_level == "hard" else "soft"

            if restore_mode is not None:
                try:
                    os_rep = apply_seal(
                        root,
                        mode=restore_mode,
                        grace_days=cfg.grace_days,
                        dry_run=False,
                        vault=vault,
                        paths=[resolved_target],
                        platform_name=plat,
                        today=today,
                        runner=act_runner,
                        stat_fn=act_stat,
                        chflags_fn=act_chflags,
                        chmod_fn=act_chmod,
                        win_attrs_fn=win_attrs_fn,
                        win_owner_fn=win_owner_fn,
                        privileged_fn=privileged_fn,
                    )
                    if not os_rep.get("ok") or os_rep.get("unsupported_fs"):
                        raise SealError(
                            f"failed to restore {restore_mode} OS seal: "
                            f"{os_rep.get('unsupported_reason') or 'unsupported_fs'}"
                        )
                    for act_item in os_rep.get("actions") or []:
                        if act_item.get("action") == "skipped_unsupported":
                            raise SealError(
                                f"failed to restore {restore_mode} OS seal on {act_item.get('path')}: "
                                f"{act_item.get('reason')}"
                            )
                    tgt_list = _collect_immutable_targets(root, vault, explicit_paths=[resolved_target])
                    tgt_seal_mode: Literal["readonly", "append_grace"] = (
                        tgt_list[0].seal_mode if tgt_list else "append_grace"
                    )
                    verify_err = _verify_effective_seal(
                        resolved_target,
                        plat,
                        restore_mode,
                        cfg.grace_days,
                        binding_seal_mode=tgt_seal_mode,
                        today=today,
                        runner=act_runner,
                        stat_fn=act_stat,
                        chflags_fn=chflags_fn,
                        win_attrs_fn=win_attrs_fn,
                        win_owner_fn=win_owner_fn,
                    )
                    if verify_err is not None:
                        raise SealError(verify_err)
                except BaseException as r_exc:
                    restore_exc = r_exc

        if primary_exc is None and restore_exc is not None and source_replaced:
            # Attempt full rollback (source + integrity) because required OS protection was not restored
            rb_errors: list[str] = []
            try:
                try:
                    unseal_paths(
                        root,
                        [resolved_target],
                        reason=f"rollback: {clean_reason}",
                        dry_run=False,
                        vault=vault,
                        platform_name=plat,
                        runner=act_runner,
                        stat_fn=act_stat,
                        chflags_fn=act_chflags,
                        chmod_fn=act_chmod,
                        win_attrs_fn=win_attrs_fn,
                        win_owner_fn=win_owner_fn,
                        privileged_fn=privileged_fn,
                    )
                except BaseException:
                    pass
                _atomic_write_bytes(resolved_target, orig_bytes)
            except BaseException as rb_exc:
                rb_errors.append(f"source rollback failed: {rb_exc}")
            if not rb_errors and reseal_report is not None:
                try:
                    rb_ig = IG.reseal_paths(
                        root,
                        [mem_rel_posix],
                        f"rollback after OS re-seal failure ({action}): {clean_reason}",
                        vault=vault,
                    )
                    if not isinstance(rb_ig, dict) or not rb_ig.get("ok"):
                        raise SealIntegrityError("integrity rollback reseal_paths did not return ok=True")
                except BaseException as ig_rb_exc:
                    rb_errors.append(f"integrity rollback failed: {ig_rb_exc}")
            if rb_errors:
                recovery_note = (
                    f"; preserved export copy for recovery at {created_export_path}"
                    if created_export_path is not None
                    else ""
                )
                raise SealError(
                    f"OS re-seal failed ({restore_exc}); {'; '.join(rb_errors)}{recovery_note}"
                ) from restore_exc
            if created_export_path is not None and created_export_path.exists():
                try:
                    created_export_path.unlink()
                except OSError as ul_exc:
                    raise SealError(
                        f"OS re-seal failed ({restore_exc}); source rolled back but export cleanup failed ({ul_exc})"
                    ) from restore_exc
            raise SealError(f"OS re-seal failed ({restore_exc}); source and integrity rolled back") from restore_exc

        if primary_exc is not None and restore_exc is not None:
            raise SealError(f"{primary_exc}; OS re-seal failed: {restore_exc}") from primary_exc
        if primary_exc is not None:
            raise primary_exc
        if restore_exc is not None:
            raise restore_exc

    return {
        "ok": True,
        "status": f"{action}ed",
        "dry_run": False,
        "action": action,
        "coordinate": f"{mem_rel_posix}#{entry_id}",
        "target_file": str(resolved_target),
        "export_path": str(created_export_path) if created_export_path is not None else None,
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
    p_seal.add_argument(
        "--mode",
        choices=["off", "soft", "hard"],
        default=None,
        help="Seal mode (required when .runtime/hardening.toml is unconfigured; defaults to configured mode otherwise)",
    )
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
        return 0 if rep.get("ok", True) else 2
    except (SealError, ValueError, RuntimeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
