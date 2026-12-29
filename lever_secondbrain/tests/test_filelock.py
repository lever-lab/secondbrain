#!/usr/bin/env python3
"""Unit tests for pure-stdlib cross-platform file locking (lever_secondbrain.runtime.filelock).

All fixtures are synthetic and run in isolated temporary directories.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.runtime import filelock as FL
from lever_secondbrain.runtime import jobs as J

REPO = Path(__file__).resolve().parents[2]


class FileLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_file_lock_creates_missing_parent_dirs_and_does_not_truncate(self) -> None:
        fresh_lock = self.base / "fresh" / ".runtime" / "locks" / "assets.lock"
        self.assertFalse(fresh_lock.parent.exists())
        with FL.file_lock(fresh_lock) as fh:
            self.assertTrue(fresh_lock.is_file())
            fh.write('{"holder": "fresh"}\n')
            fh.flush()
        self.assertEqual(fresh_lock.read_text(encoding="utf-8"), '{"holder": "fresh"}\n')

        lock_path = self.base / "locks" / "sample.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text('{"holder": "existing"}\n', encoding="utf-8")

        with FL.file_lock(lock_path) as fh:
            fh.seek(0)
            self.assertEqual(fh.read(), '{"holder": "existing"}\n')

        self.assertEqual(lock_path.read_text(encoding="utf-8"), '{"holder": "existing"}\n')

    def test_nonblocking_exclusive_contention_raises_lock_busy_error(self) -> None:
        lock_path = self.base / "busy.lock"
        with FL.file_lock(lock_path):
            with lock_path.open("a+", encoding="utf-8") as second:
                self.assertFalse(FL.try_lock_exclusive(second))
                with self.assertRaises(FL.LockBusyError) as ctx:
                    FL.lock_file(second, exclusive=True, blocking=False)
                self.assertIsInstance(ctx.exception, BlockingIOError)
                self.assertIsInstance(ctx.exception, OSError)
                self.assertEqual(ctx.exception.errno, errno.EAGAIN)

        # Once released, acquiring succeeds again.
        with lock_path.open("a+", encoding="utf-8") as third:
            self.assertTrue(FL.try_lock_exclusive(third))
            FL.unlock_file(third)

    def test_shared_locks_allow_concurrent_readers_and_block_exclusive_writer(self) -> None:
        lock_path = self.base / "shared.lock"
        lock_path.write_text("", encoding="utf-8")
        with lock_path.open("r", encoding="utf-8") as r1, lock_path.open("r", encoding="utf-8") as r2:
            FL.lock_file(r1, exclusive=False, blocking=False)
            try:
                FL.lock_file(r2, exclusive=False, blocking=False)
                try:
                    with lock_path.open("a+", encoding="utf-8") as writer:
                        self.assertFalse(FL.try_lock_exclusive(writer))
                finally:
                    FL.unlock_file(r2)
            finally:
                FL.unlock_file(r1)

        with lock_path.open("a+", encoding="utf-8") as writer:
            self.assertTrue(FL.try_lock_exclusive(writer))
            FL.unlock_file(writer)

    def test_readonly_handle_probe_and_jobs_lock_status_never_creates_missing_file(self) -> None:
        repo_root = self.base / "repo"
        repo_root.mkdir()
        missing = J.lock_path(repo_root, "never_created")
        self.assertFalse(missing.exists())

        st = J.lock_status(repo_root, "never_created")
        self.assertFalse(st["exists"])
        self.assertIs(st["locked"], False)
        self.assertFalse(missing.exists())

        # Create lock file and probe with read-only open("r") both locked and unlocked.
        lock_file = self.base / "ro_probe.lock"
        lock_file.write_text('{"pid": 1}\n', encoding="utf-8")
        with FL.file_lock(lock_file):
            with lock_file.open("r", encoding="utf-8") as ro_fh:
                self.assertFalse(FL.try_lock_exclusive(ro_fh))
        with lock_file.open("r", encoding="utf-8") as ro_fh:
            self.assertTrue(FL.try_lock_exclusive(ro_fh))
            FL.unlock_file(ro_fh)

    def test_raw_fd_and_invalid_type_rejection(self) -> None:
        lock_path = self.base / "rawfd.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            FL.lock_file(fd, exclusive=True, blocking=False)
            FL.unlock_file(fd)
        finally:
            os.close(fd)

        for bad in (True, False, "not-a-fd", None):
            with self.assertRaises(TypeError):
                FL.lock_file(bad)  # type: ignore[arg-type]

    def test_cross_process_lock_contention_and_blocking_release(self) -> None:
        lock_path = self.base / "xproc.lock"
        with subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import sys, time\n"
                    "from lever_secondbrain.runtime.filelock import file_lock\n"
                    "with file_lock(sys.argv[1]):\n"
                    "    print('LOCKED', flush=True)\n"
                    "    time.sleep(0.35)\n"
                ),
                str(lock_path),
            ],
            cwd=str(REPO),
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as child:
            assert child.stdout is not None
            self.assertEqual(child.stdout.readline().strip(), "LOCKED")

            with lock_path.open("a+", encoding="utf-8") as probe:
                self.assertFalse(FL.try_lock_exclusive(probe))

            t0 = time.monotonic()
            with FL.file_lock(lock_path, exclusive=True, blocking=True):
                elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.2)
            child.wait(timeout=5)
            self.assertEqual(child.returncode, 0)

    def test_windows_backend_flags_overlapped_and_error_mapping(self) -> None:
        calls: list[tuple[str, tuple]] = []
        state = {"lock_ok": 1, "unlock_ok": 1, "last_err": 0}

        class FakeKernel32:
            def LockFileEx(self, handle, flags, reserved, nlow, nhigh, ov_ptr):
                ov = ov_ptr._obj
                calls.append(("lock", (handle, flags, reserved, nlow, nhigh, ov.Offset, ov.OffsetHigh)))
                return state["lock_ok"]

            def UnlockFileEx(self, handle, reserved, nlow, nhigh, ov_ptr):
                ov = ov_ptr._obj
                calls.append(("unlock", (handle, reserved, nlow, nhigh, ov.Offset, ov.OffsetHigh)))
                return state["unlock_ok"]

        fake_k32 = FakeKernel32()
        with (
            mock.patch.object(FL.os, "name", "nt"),
            mock.patch.object(FL, "_win_kernel32", return_value=fake_k32),
            mock.patch.object(FL, "_win_get_osfhandle", return_value=4242),
            mock.patch.object(FL, "_win_last_error", side_effect=lambda: state["last_err"]),
        ):
            FL.lock_file(7, exclusive=True, blocking=True)
            FL.lock_file(7, exclusive=True, blocking=False)
            FL.lock_file(7, exclusive=False, blocking=True)
            FL.lock_file(7, exclusive=False, blocking=False)
            FL.unlock_file(7)

            self.assertEqual(
                calls,
                [
                    ("lock", (4242, FL.LOCKFILE_EXCLUSIVE_LOCK, 0, 1, 0, FL._WIN_LOCK_OFFSET, 0)),
                    (
                        "lock",
                        (
                            4242,
                            FL.LOCKFILE_EXCLUSIVE_LOCK | FL.LOCKFILE_FAIL_IMMEDIATELY,
                            0,
                            1,
                            0,
                            FL._WIN_LOCK_OFFSET,
                            0,
                        ),
                    ),
                    ("lock", (4242, 0, 0, 1, 0, FL._WIN_LOCK_OFFSET, 0)),
                    ("lock", (4242, FL.LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, FL._WIN_LOCK_OFFSET, 0)),
                    ("unlock", (4242, 0, 1, 0, FL._WIN_LOCK_OFFSET, 0)),
                ],
            )

            # ERROR_LOCK_VIOLATION (33) and ERROR_IO_PENDING (997) map to LockBusyError (EAGAIN).
            state["lock_ok"] = 0
            for winerr in (FL.ERROR_LOCK_VIOLATION, FL.ERROR_IO_PENDING):
                state["last_err"] = winerr
                with self.assertRaises(FL.LockBusyError) as ctx:
                    FL.lock_file(7, exclusive=True, blocking=False)
                self.assertEqual(ctx.exception.errno, errno.EAGAIN)
                self.assertFalse(FL.try_lock_exclusive(7))

            # Unexpected lock error propagates as OSError (not LockBusyError).
            state["last_err"] = 6  # ERROR_INVALID_HANDLE
            with self.assertRaises(OSError) as ctx:
                FL.lock_file(7, exclusive=True, blocking=False)
            self.assertNotIsInstance(ctx.exception, FL.LockBusyError)

            # ERROR_NOT_LOCKED (158) on unlock is treated as a clean no-op like POSIX flock(LOCK_UN).
            state["unlock_ok"] = 0
            state["last_err"] = FL.ERROR_NOT_LOCKED
            FL.unlock_file(7)

            # Unexpected unlock error propagates as OSError.
            state["last_err"] = 6
            with self.assertRaises(OSError):
                FL.unlock_file(7)


if __name__ == "__main__":
    unittest.main()
