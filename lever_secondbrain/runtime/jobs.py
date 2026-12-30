"""Unified job status ledger, dead-letter isolation, and re-entrancy locks.

State file: ``.runtime/state/jobs_status.json`` with one record per task.
Allowed task states are exactly: idle, running, ok, degraded, failed.
Alert routing is local-only: alerts are written to the record/alert log and
never sent anywhere. ``ok`` (including transient 429s recovered by retry) is
silent; only ``failed`` or two consecutive ``degraded`` runs produce an alert.

Locks use cross-platform file locks (``lever_secondbrain.runtime.filelock``) on
``.runtime/locks/<task>.lock`` so they are released automatically when a
process exits; stale residue (dead pid or expired lease metadata) is detected
and reported on the next acquire/status check.

CLI:
  python3 -m lever_secondbrain.runtime.jobs status [--task NAME] [--root PATH]
  python3 -m lever_secondbrain.runtime.jobs run TASK [--root PATH] -- COMMAND [ARG ...]
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from lever_secondbrain.runtime.filelock import file_lock, try_lock_exclusive, unlock_file
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

STATUSES = ("idle", "running", "ok", "degraded", "failed")
ALERT_DEGRADED_STREAK = 2  # task-specified consecutive-degraded alert threshold
STATE_REL = Path(".runtime") / "state" / "jobs_status.json"
STATE_LOCK_REL = Path(".runtime") / "state" / "jobs_status.lock"
LOCKS_REL = Path(".runtime") / "locks"
LOG_REL = Path(".runtime") / "logs" / "jobs.log"
DEFAULT_STALE_SECONDS = 6 * 3600


class JobError(RuntimeError):
    pass


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def state_path(repo_root: Path) -> Path:
    return Path(repo_root) / STATE_REL


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "jobs": {}}


def _validate_status(status: str) -> str:
    if status not in STATUSES:
        raise JobError("invalid job status %r; expected one of %s" % (status, ", ".join(STATUSES)))
    return status


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _state_lock(root: Path):
    lock_path = Path(root) / STATE_LOCK_REL
    with file_lock(lock_path):
        yield


def _append_log(root: Path, event: dict) -> None:
    path = Path(root) / LOG_REL
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            try:
                from lever_secondbrain.runtime.config import GCConfig, load_gc_config
                from lever_secondbrain.runtime.gc import rotate_log_file

                try:
                    cfg = load_gc_config(Path(root))
                    max_bytes, keep = cfg.log_max_bytes, cfg.log_rotations
                except (OSError, ValueError):
                    defaults = GCConfig()
                    max_bytes, keep = defaults.log_max_bytes, defaults.log_rotations
                rotate_log_file(path, max_bytes=max_bytes, keep=keep)
            except (OSError, ValueError):
                pass
        entry = {"at": _now(), **event}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def _update(root: Path, task: str, mutator) -> dict:
    root = Path(root)
    path = state_path(root)
    with _state_lock(root):
        data = _load(path)
        jobs = data.get("jobs")
        if not isinstance(jobs, dict):
            jobs = {}
            data["jobs"] = jobs
        current = jobs.get(task) if isinstance(jobs.get(task), dict) else {}
        record = mutator(dict(current))
        _validate_status(str(record.get("status")))
        record["task"] = task
        jobs[task] = record
        data["version"] = 1
        data["updated_at"] = _now()
        _atomic_write(path, data)
    return record


def record_job(
    repo_root: Path,
    task: str,
    status: str,
    *,
    failed_items: list | None = None,
    message: str | None = None,
    details: dict | None = None,
    recovered_429: int | None = None,
) -> dict:
    """Update one task record and route alerts according to the status rules."""
    status = _validate_status(status)
    task = str(task or "").strip()
    if not task:
        raise JobError("task name is required")
    generated_alert: list[dict] = []

    def mutate(rec: dict) -> dict:
        now = _now()
        rec["task"] = task
        rec["status"] = status
        rec["updated_at"] = now
        if status == "running":
            rec["started_at"] = now
            rec["finished_at"] = None
            rec["failed_items"] = []
            rec["alert"] = None
        elif status == "idle":
            rec.setdefault("consecutive_degraded", 0)
            rec.setdefault("failed_items", [])
            rec.setdefault("alert", None)
        elif status == "ok":
            rec["finished_at"] = now
            rec["consecutive_degraded"] = 0
            rec["alert"] = None
        elif status == "degraded":
            rec["finished_at"] = now
            streak = int(rec.get("consecutive_degraded", 0)) + 1
            rec["consecutive_degraded"] = streak
            if streak >= ALERT_DEGRADED_STREAK:
                alert = {"level": "degraded", "reason": "consecutive_degraded",
                         "consecutive_degraded": streak, "at": now}
                rec["alert"] = alert
                generated_alert.append(alert)
            else:
                rec["alert"] = None
        elif status == "failed":
            rec["finished_at"] = now
            rec["consecutive_degraded"] = 0
            alert = {"level": "failed", "reason": "task_failed", "at": now}
            rec["alert"] = alert
            generated_alert.append(alert)
        if failed_items is not None:
            rec["failed_items"] = list(failed_items)
        else:
            rec.setdefault("failed_items", [])
        if message is not None:
            rec["message"] = message
        if details is not None:
            rec["details"] = details
        if recovered_429 is not None:
            rec["recovered_429"] = int(recovered_429)
        return rec

    root = Path(repo_root)
    record = _update(root, task, mutate)
    for alert in generated_alert:
        _append_log(root, {"event": "alert", "task": task, "alert": alert})
    if status in ("ok", "degraded", "failed"):
        _append_log(root, {"event": "job_finished", "task": task, "status": status,
                           "alert": record.get("alert"),
                           "failed_items": len(record.get("failed_items") or [])})
    return record


def mark_running(repo_root: Path, task: str, *, message: str | None = None) -> dict:
    return record_job(repo_root, task, "running", message=message)


def finish_job(repo_root: Path, task: str, status: str, **kwargs) -> dict:
    return record_job(repo_root, task, status, **kwargs)


def add_failed_item(repo_root: Path, task: str, item: dict) -> dict:
    """Append one isolated failed unit to the task's dead-letter list."""
    entry = dict(item)
    entry.setdefault("at", _now())

    def mutate(rec: dict) -> dict:
        items = rec.get("failed_items")
        if not isinstance(items, list):
            items = []
        items.append(entry)
        rec["failed_items"] = items
        rec.setdefault("status", "running")
        rec["updated_at"] = _now()
        return rec

    return _update(repo_root, task, mutate)


def load_status(repo_root: Path, task: str | None = None) -> dict:
    root = Path(repo_root)
    data = _load(state_path(root))
    jobs = data.get("jobs") if isinstance(data.get("jobs"), dict) else {}
    if task is not None:
        rec = jobs.get(task) if isinstance(jobs.get(task), dict) else None
        return {"task": task, "job": rec, "exists": rec is not None}
    alerts = []
    for name, rec in sorted(jobs.items()):
        if isinstance(rec, dict) and rec.get("alert"):
            alerts.append({"task": name, "alert": rec["alert"]})
    return {"state_file": str(state_path(root)), "jobs": jobs, "alerts": alerts,
            "count": len(jobs)}


# ---------------------------------------------------------------- locks

def lock_path(repo_root: Path, task: str) -> Path:
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(task))
    return Path(repo_root) / LOCKS_REL / (safe + ".lock")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_uint32(0)
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok) and exit_code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_lock_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stale_reason(meta: dict, *, stale_after: int | None) -> str | None:
    if not meta:
        return None
    pid = meta.get("pid")
    if isinstance(pid, int) and pid > 0 and not _pid_alive(pid):
        return "dead_pid"
    started = meta.get("started_at")
    if stale_after is not None and isinstance(started, str):
        try:
            ts = dt.datetime.fromisoformat(started).timestamp()
        except ValueError:
            ts = None
        if ts is not None and (time.time() - ts) > float(stale_after):
            return "expired"
    return None


class JobLock:
    """Non-blocking exclusive cross-platform file lock; auto-released on process exit."""

    def __init__(self, repo_root: Path, task: str, *, stale_after: int | None = DEFAULT_STALE_SECONDS):
        self.root = Path(repo_root)
        self.task = task
        self.path = lock_path(self.root, task)
        self.stale_after = stale_after
        self.acquired = False
        self.stale_detected = False
        self.stale_reason: str | None = None
        self.holder: dict = {}
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = self.path.open("a+", encoding="utf-8")
        if not try_lock_exclusive(fh):
            self.holder = _read_lock_meta(self.path)
            fh.close()
            self.acquired = False
            return False
        self._fh = fh
        self.acquired = True
        try:
            fh.seek(0)
            raw_prev = fh.read()
            parsed = json.loads(raw_prev) if raw_prev.strip() else {}
            previous = parsed if isinstance(parsed, dict) else {}
        except (OSError, ValueError):
            previous = {}
        if previous:
            reason = _stale_reason(previous, stale_after=self.stale_after)
            if reason:
                self.stale_detected = True
                self.stale_reason = reason
                self.holder = previous
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"task": self.task, "pid": os.getpid(), "started_at": _now()},
                            ensure_ascii=False, sort_keys=True))
        fh.flush()
        os.fsync(fh.fileno())
        return True

    def release(self) -> None:
        if self._fh is not None:
            try:
                try:
                    # Clear holder metadata on clean exit so only crashed runs leave stale PID info.
                    self._fh.seek(0)
                    self._fh.truncate()
                    self._fh.flush()
                except OSError:
                    pass
                unlock_file(self._fh)
            finally:
                self._fh.close()
                self._fh = None
        self.acquired = False

    def __enter__(self) -> "JobLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def lock_status(repo_root: Path, task: str, *, stale_after: int | None = DEFAULT_STALE_SECONDS) -> dict:
    path = lock_path(repo_root, task)
    out: dict = {"task": task, "lock_path": str(path), "exists": path.exists(),
                 "locked": False, "stale": False, "stale_reason": None, "holder": {}}
    if not out["exists"]:
        return out
    try:
        with path.open("r", encoding="utf-8") as fh:
            try:
                raw_text = fh.read()
                parsed = json.loads(raw_text) if raw_text.strip() else {}
                meta = parsed if isinstance(parsed, dict) else {}
            except (OSError, ValueError):
                meta = {}
            if not try_lock_exclusive(fh):
                out["locked"] = True
                out["holder"] = meta
                return out
            unlock_file(fh)
    except FileNotFoundError:
        out["exists"] = False
        return out
    except OSError as exc:
        out["locked"] = None
        out["error"] = str(exc)
        return out
    out["holder"] = meta
    reason = _stale_reason(meta, stale_after=stale_after)
    if reason:
        out["stale"] = True
        out["stale_reason"] = reason
    return out


def run_locked(repo_root: Path, task: str, command: list[str], *,
               stale_after: int | None = DEFAULT_STALE_SECONDS) -> dict:
    """Run one command under the task lock and record its lifecycle in jobs_status."""
    root = Path(repo_root)
    if not command:
        raise JobError("command is required")
    lock = JobLock(root, task, stale_after=stale_after)
    if not lock.acquire():
        return {"task": task, "status": "skipped_locked", "locked": True,
                "holder": lock.holder, "exit_code": 0}
    try:
        mark_running(root, task)
        if lock.stale_detected:
            _append_log(root, {"event": "stale_lock_recovered", "task": task,
                               "reason": lock.stale_reason, "holder": lock.holder})
        exe = command[0]
        resolved = shutil.which(exe) or exe
        started = time.perf_counter()
        proc = subprocess.run([resolved, *command[1:]], cwd=str(root))  # noqa: S603
        elapsed = round(time.perf_counter() - started, 2)
        status = "ok" if proc.returncode == 0 else "failed"
        rec = finish_job(root, task, status, details={"exit_code": proc.returncode, "elapsed_s": elapsed})
        return {"task": task, "status": status, "locked": False, "exit_code": proc.returncode,
                "elapsed_s": elapsed, "job": rec}
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="SecondBrain unified job status and locked runner")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    st = sub.add_parser("status", help="Show job status records and alerts")
    st.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    st.add_argument("--task", default=None)
    st.add_argument("--locks", action="store_true", help="Include lock status for each known task")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    has_dash = "--" in raw_argv
    if has_dash:
        dash_idx = raw_argv.index("--")
        head_argv = raw_argv[:dash_idx]
        tail_cmd: list[str] | None = raw_argv[dash_idx + 1 :]
    else:
        head_argv = raw_argv
        tail_cmd = None

    rn = sub.add_parser("run", help="Run a command under a non-blocking per-task lock")
    rn.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    rn.add_argument("task")
    if not has_dash:
        rn.add_argument("command", nargs=argparse.REMAINDER,
                        help="Command to run (prefix with -- to separate it from options)")

    args = parser.parse_args(head_argv)
    if has_dash and args.cmd != "run" and tail_cmd:
        parser.error(f"unrecognized arguments: {' '.join(tail_cmd)}")

    root = repo_root_of(args.root)
    if args.cmd == "status":
        out = load_status(root, args.task)
        if args.locks:
            jobs = out.get("jobs") or ({args.task: {"task": args.task}} if args.task else {})
            out["locks"] = {name: lock_status(root, name) for name in jobs}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    command = list(tail_cmd) if tail_cmd is not None else list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("ERROR: command is required after --", file=sys.stderr)
        return 2
    try:
        out = run_locked(root, args.task, command)
    except JobError as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return int(out.get("exit_code", 0)) if out.get("status") != "skipped_locked" else 0


if __name__ == "__main__":
    sys.exit(main())
