"""Pure-stdlib cross-platform advisory/mandatory file locking (Python 3.9+).

Provides a single locking contract across POSIX (macOS / Linux via ``fcntl.flock``)
and Windows (``os.name == "nt"`` via ``kernel32.LockFileEx`` / ``UnlockFileEx``):
  * shared and exclusive locks (blocking or non-blocking)
  * read-only handle probing (``open("r")``) for read-only health/status checks
  * consistent ``LockBusyError`` (subclass of ``BlockingIOError`` / ``OSError`` with
    ``errno.EAGAIN``) on non-blocking contention across all platforms

On Windows, ``LockFileEx`` enforces mandatory byte-range locks; locking a 1-byte
sentinel region beyond normal lock-file metadata (``0x40000000``, length 1) is
documented by Win32, does not grow the file, supports shared/exclusive/non-blocking
and read-only handles, and allows concurrent readers (such as ``jobs.lock_status``)
to inspect small JSON holder metadata stored at offset 0 without tripping
``ERROR_LOCK_VIOLATION``.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
from pathlib import Path
from typing import IO, Any, Iterator, Union

if os.name != "nt":
    import fcntl
else:  # pragma: no cover - Windows-only import
    import msvcrt

LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
LOCKFILE_EXCLUSIVE_LOCK = 0x00000002

ERROR_LOCK_VIOLATION = 33
ERROR_NOT_LOCKED = 158
ERROR_IO_PENDING = 997

_WIN_LOCK_OFFSET = 0x40000000
_WIN_LOCK_LENGTH = 1

FileLike = Union[int, IO[Any]]


class LockBusyError(BlockingIOError):
    """Raised when a non-blocking lock attempt contends with an active holder."""

    def __init__(self, message: str = "Resource temporarily unavailable") -> None:
        super().__init__(errno.EAGAIN, message)


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


_KERNEL32_CACHE: Any = None


def _fileno(fd_or_file: FileLike) -> int:
    if isinstance(fd_or_file, int) and not isinstance(fd_or_file, bool):
        return fd_or_file
    if hasattr(fd_or_file, "fileno"):
        return int(fd_or_file.fileno())
    raise TypeError(f"expected file descriptor or file object, got {type(fd_or_file).__name__}")


def _win_kernel32() -> Any:
    global _KERNEL32_CACHE
    if _KERNEL32_CACHE is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.LockFileEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(_OVERLAPPED),
        ]
        k32.LockFileEx.restype = ctypes.c_int
        k32.UnlockFileEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(_OVERLAPPED),
        ]
        k32.UnlockFileEx.restype = ctypes.c_int
        _KERNEL32_CACHE = k32
    return _KERNEL32_CACHE


def _win_get_osfhandle(fd: int) -> int:
    return int(msvcrt.get_osfhandle(fd))


def _win_last_error() -> int:
    return int(ctypes.get_last_error())


def _win_oserror(winerr: int) -> OSError:
    win_error_ctor = getattr(ctypes, "WinError", None)
    if callable(win_error_ctor):
        return win_error_ctor(winerr)
    return OSError(winerr, f"Windows error {winerr}")


def _make_overlapped() -> _OVERLAPPED:
    ov = _OVERLAPPED()
    ov.Offset = _WIN_LOCK_OFFSET
    ov.OffsetHigh = 0
    return ov


def _lock_windows(fd: int, *, exclusive: bool, blocking: bool) -> None:
    handle = _win_get_osfhandle(fd)
    flags = 0
    if exclusive:
        flags |= LOCKFILE_EXCLUSIVE_LOCK
    if not blocking:
        flags |= LOCKFILE_FAIL_IMMEDIATELY
    ov = _make_overlapped()
    k32 = _win_kernel32()
    ok = k32.LockFileEx(handle, flags, 0, _WIN_LOCK_LENGTH, 0, ctypes.byref(ov))
    if not ok:
        err = _win_last_error()
        if err in (ERROR_LOCK_VIOLATION, ERROR_IO_PENDING):
            raise LockBusyError(f"file lock busy (winerror {err})")
        raise _win_oserror(err)


def _unlock_windows(fd: int) -> None:
    handle = _win_get_osfhandle(fd)
    ov = _make_overlapped()
    k32 = _win_kernel32()
    ok = k32.UnlockFileEx(handle, 0, _WIN_LOCK_LENGTH, 0, ctypes.byref(ov))
    if not ok:
        err = _win_last_error()
        if err == ERROR_NOT_LOCKED:
            return
        raise _win_oserror(err)


def _lock_posix(fd: int, *, exclusive: bool, blocking: bool) -> None:
    flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    if not blocking:
        flags |= fcntl.LOCK_NB
    try:
        fcntl.flock(fd, flags)
    except BlockingIOError as exc:
        raise LockBusyError(str(exc)) from exc
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)):
            raise LockBusyError(str(exc)) from exc
        raise


def _unlock_posix(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_UN)


def lock_file(fd_or_file: FileLike, *, exclusive: bool = True, blocking: bool = True) -> None:
    """Acquire a shared or exclusive file lock on an open descriptor or file object."""
    fd = _fileno(fd_or_file)
    if os.name == "nt":
        _lock_windows(fd, exclusive=exclusive, blocking=blocking)
    else:
        _lock_posix(fd, exclusive=exclusive, blocking=blocking)


def unlock_file(fd_or_file: FileLike) -> None:
    """Release a previously acquired file lock on an open descriptor or file object."""
    fd = _fileno(fd_or_file)
    if os.name == "nt":
        _unlock_windows(fd)
    else:
        _unlock_posix(fd)


def try_lock_exclusive(fd_or_file: FileLike) -> bool:
    """Attempt a non-blocking exclusive lock; return False if busy, True if acquired."""
    try:
        lock_file(fd_or_file, exclusive=True, blocking=False)
        return True
    except LockBusyError:
        return False


@contextlib.contextmanager
def file_lock(
    path: Path | str,
    *,
    exclusive: bool = True,
    blocking: bool = True,
) -> Iterator[IO[str]]:
    """Open ``path`` in ``a+`` mode (never truncating), acquire lock, and release on exit."""
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    try:
        lock_file(fh, exclusive=exclusive, blocking=blocking)
    except BaseException:
        fh.close()
        raise
    try:
        yield fh
    finally:
        try:
            unlock_file(fh)
        finally:
            fh.close()
