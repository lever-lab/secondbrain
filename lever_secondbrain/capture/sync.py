"""Multi-machine write path: edge outbox packets -> primary hub ingest (single writer).

Edge machines never write vault/01-memory directly. They append standardized JSONL
packets to a local outbox; packets are transported (Syncthing, rsync, ...) into the
hub's incoming/<machine_id>/ folder, and only the hub writes through writer.py.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.dialogue import load_records, parse_timestamp
from lever_secondbrain.capture.adapters.platforms.common import read_jsonl_text
from lever_secondbrain.capture.validator import validate_file
from lever_secondbrain.capture.writer import VALID_ROLES, CaptureEntry, append_entry, load_paths, sanitize_slug
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

PACKET_SCHEMA = "sb-packet-v1"
PACKET_FIELDS = ("machine_id", "stream", "source", "session", "role", "timestamp", "id", "content", "origin")


def default_outbox_dir(repo_root: Path | None = None) -> Path:
    return load_paths(repo_root)["runtime"] / "outbox"


def default_incoming_dir(repo_root: Path | None = None) -> Path:
    return load_paths(repo_root)["runtime"] / "incoming"


def make_packet(
    *,
    machine_id: str,
    content: str,
    timestamp: dt.datetime | str | None = None,
    stream: str = "dialogue",
    source: str = "dialogue",
    role: str = "user",
    session: str | None = None,
    entry_id: str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    if isinstance(timestamp, dt.datetime):
        ts = timestamp
    elif isinstance(timestamp, str):
        ts = parse_timestamp(timestamp)
    else:
        ts = dt.datetime.now()
    if role not in VALID_ROLES:
        raise ValueError(f"invalid role: {role}")
    if not content or not content.strip():
        raise ValueError("content must not be empty")
    return {
        "schema": PACKET_SCHEMA,
        "machine_id": sanitize_slug(machine_id, field="machine_id"),
        "stream": stream,
        "source": source,
        "session": session,
        "role": role,
        "timestamp": ts.replace(microsecond=0).isoformat(),
        "id": entry_id or f"{ts.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:12]}",
        "content": content,
        "origin": origin,
    }


def emit_outbox(
    packet: dict[str, Any],
    outbox_dir: Path | None = None,
    repo_root: Path | None = None,
) -> Path:
    """Append one packet to <outbox>/<machine_id>/<YYYY-MM-DD>.jsonl (offline-safe, append-only)."""
    machine = sanitize_slug(str(packet.get("machine_id") or ""), field="machine_id")
    day = parse_timestamp(packet["timestamp"]).strftime("%Y-%m-%d")
    folder = (outbox_dir or default_outbox_dir(repo_root)) / machine
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.jsonl"
    line = json.dumps(packet, ensure_ascii=False) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def packet_to_entry(packet: Any, machine_hint: str | None = None) -> CaptureEntry:
    if not isinstance(packet, dict):
        raise ValueError("packet must be a JSON object")
    content = packet.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("missing content")
    role = str(packet.get("role") or "user")
    if role not in VALID_ROLES:
        raise ValueError(f"invalid role: {role}")
    entry_id = packet.get("id")
    machine = packet.get("machine_id") or machine_hint
    session = packet.get("session") or packet.get("session_id")
    return CaptureEntry(
        timestamp=parse_timestamp(packet.get("timestamp")),
        source=str(packet.get("source") or "dialogue"),
        role=role,  # type: ignore[arg-type]
        content=content,
        kind=str(packet.get("stream") or "dialogue"),
        entry_id=str(entry_id) if entry_id is not None else None,
        origin=str(packet["origin"]) if packet.get("origin") else None,
        session=str(session) if session else None,
        machine_id=str(machine) if machine else None,
    )


def _unique_dest(folder: Path, name: str) -> Path:
    dest = folder / name
    n = 1
    while dest.exists():
        dest = folder / f"{Path(name).stem}.{n}{Path(name).suffix}"
        n += 1
    return dest


def write_packet_atomic(dest_dir: Path, filename: str, content: str) -> Path:
    """Atomically write a packet file into ``dest_dir`` via mkstemp + os.replace."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filename
    fd, tmp_name = tempfile.mkstemp(
        dir=str(dest_dir),
        prefix=f".{filename}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return dest


def _ingest_incoming_body(
    incoming: Path,
    repo_root: Path | None,
    dry_run: bool,
    report: dict[str, Any],
) -> dict[str, Any]:
    touched: set[Path] = set()
    for packet_file in sorted(incoming.glob("*/*.jsonl")):
        machine = packet_file.parent.name
        if machine.startswith("_"):
            continue
        try:
            raw_text = read_jsonl_text(packet_file)
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as exc:
            report["files_scanned"] += 1
            records = []
            file_errors = [f"{machine}/{packet_file.name}: unreadable packet file ({exc})"]
        else:
            report["files_scanned"] += 1
            file_errors = []
            try:
                records = load_records(raw_text)
            except ValueError as exc:
                records = []
                file_errors.append(f"{machine}/{packet_file.name}: unreadable packet file ({exc})")
        for index, record in enumerate(records, start=1):
            report["records"] += 1
            try:
                entry = packet_to_entry(record, machine_hint=machine)
                if dry_run:
                    report["would_write"] += 1
                    continue
                result = append_entry(entry, repo_root=repo_root)
            except (ValueError, TypeError) as exc:
                file_errors.append(f"{machine}/{packet_file.name}:{index}: {exc}")
                continue
            if result.status == "written":
                report["written"] += 1
                touched.add(result.path)
            else:
                report["duplicates"] += 1
        if dry_run:
            report["errors"].extend(file_errors)
            continue
        if file_errors:
            # Keep failed packets (never lose data); move to _failed for inspection.
            report["errors"].extend(file_errors)
            report["files_failed"] += 1
            dest_dir = incoming / "_failed" / machine
        else:
            report["files_processed"] += 1
            dest_dir = incoming / "_processed" / machine
        dest_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(packet_file, _unique_dest(dest_dir, packet_file.name))
        except FileNotFoundError:
            pass
    for path in sorted(touched):
        _, errs = validate_file(path)
        if errs:
            report["validation_failed"] += 1
            report["errors"].extend(errs)
        else:
            report["validation_passed"] += 1
    report["ok"] = not report["errors"]
    return report


def ingest_incoming(
    incoming_dir: Path | None = None,
    repo_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Hub: ingest every incoming/<machine_id>/*.jsonl through writer.py, idempotently."""
    incoming = incoming_dir or default_incoming_dir(repo_root)
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "files_scanned": 0,
        "records": 0,
        "written": 0,
        "duplicates": 0,
        "would_write": 0,
        "files_processed": 0,
        "files_failed": 0,
        "validation_passed": 0,
        "validation_failed": 0,
        "errors": [],
    }
    if not incoming.is_dir():
        return report | {"ok": True}
    if dry_run:
        return _ingest_incoming_body(incoming, repo_root, dry_run, report)
    lock_path = load_paths(repo_root)["runtime"] / "locks" / "ingest.lock"
    with file_lock(lock_path):
        return _ingest_incoming_body(incoming, repo_root, dry_run, report)


class HubUnreachable(Exception):
    """Network/connection failure talking to the hub."""


class HubRejected(Exception):
    """Hub responded with an error status (auth, validation, server error)."""

    def __init__(self, status: int, body: object) -> None:
        super().__init__(f"hub returned {status}: {body}")
        self.status = status
        self.body = body


def post_ingest(
    hub_url: str,
    machine_id: str,
    records: list[dict[str, Any]],
    ingest_token: str | None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """POST a batch to <hub>/v1/ingest. Raises HubUnreachable or HubRejected."""
    import urllib.error
    import urllib.request

    body = json.dumps({"machine_id": machine_id, "records": records}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(hub_url.rstrip("/") + "/v1/ingest", data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if ingest_token:
        req.add_header("Authorization", f"Bearer {ingest_token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except ValueError:
            detail = {"error": str(exc.reason)}
        if exc.code >= 500 and exc.code != 422:
            raise HubUnreachable(f"hub error {exc.code}") from exc
        raise HubRejected(exc.code, detail) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise HubUnreachable(str(exc)) from exc


def entry_to_packet(entry: Any, machine_id: str) -> dict[str, Any]:
    return make_packet(
        machine_id=machine_id,
        content=entry.content,
        timestamp=entry.timestamp,
        stream=entry.kind,
        source=entry.source,
        role=entry.role,
        session=entry.session,
        entry_id=entry.entry_id,
        origin=entry.origin,
    )


def queue_packets(packets: list[dict[str, Any]], outbox_dir: Path | None = None, repo_root: Path | None = None) -> list[Path]:
    return [emit_outbox(p, outbox_dir, repo_root) for p in packets]


def send_or_queue(
    packets: list[dict[str, Any]],
    *,
    hub_url: str,
    machine_id: str,
    ingest_token: str | None,
    outbox_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Send packets to the hub; on connection failure, queue them locally (zero loss)."""
    try:
        result = post_ingest(hub_url, machine_id, packets, ingest_token)
    except HubUnreachable as exc:
        queue_packets(packets, outbox_dir, repo_root)
        return {"remote_ok": False, "fallback_to_outbox": True, "queued": len(packets), "reason": str(exc)}
    except HubRejected as exc:
        # Auth/validation failures are not connectivity problems: keep data locally and report.
        queue_packets(packets, outbox_dir, repo_root)
        return {
            "remote_ok": False,
            "fallback_to_outbox": True,
            "queued": len(packets),
            "reason": str(exc),
            "rejected": True,
        }
    return {
        "remote_ok": bool(result.get("ok")),
        "fallback_to_outbox": False,
        "written": result.get("written", 0),
        "duplicates": result.get("duplicates", 0),
        "errors": result.get("errors", []),
    }


def flush_outbox(
    hub_url: str,
    ingest_token: str | None,
    outbox_dir: Path | None = None,
    repo_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Push queued outbox/<machine_id>/*.jsonl to the hub; move flushed files to outbox/_flushed/."""
    outbox = outbox_dir or default_outbox_dir(repo_root)
    report: dict[str, Any] = {
        "dry_run": dry_run, "files": 0, "records": 0, "flushed_files": 0,
        "written": 0, "duplicates": 0, "failed_files": 0, "errors": [],
    }
    if not outbox.is_dir():
        return report | {"ok": True}
    for packet_file in sorted(outbox.glob("*/*.jsonl")):
        machine = packet_file.parent.name
        if machine.startswith("_"):
            continue
        report["files"] += 1
        try:
            records = load_records(read_jsonl_text(packet_file))
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            report["failed_files"] += 1
            report["errors"].append(f"{machine}/{packet_file.name}: unreadable ({exc})")
            continue
        report["records"] += len(records)
        if dry_run:
            continue
        try:
            result = post_ingest(hub_url, machine, records, ingest_token)
        except (HubUnreachable, HubRejected) as exc:
            report["failed_files"] += 1
            report["errors"].append(f"{machine}/{packet_file.name}: {exc}")
            continue
        if not result.get("ok"):
            report["failed_files"] += 1
            report["errors"].append(f"{machine}/{packet_file.name}: hub reported errors {result.get('errors')}")
            continue
        report["written"] += int(result.get("written", 0))
        report["duplicates"] += int(result.get("duplicates", 0))
        dest_dir = outbox / "_flushed" / machine
        dest_dir.mkdir(parents=True, exist_ok=True)
        os.replace(packet_file, _unique_dest(dest_dir, packet_file.name))
        report["flushed_files"] += 1
    report["ok"] = not report["errors"]
    return report


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio(include_stdin=True)
    parser = argparse.ArgumentParser(description="Multi-machine capture sync: edge outbox and hub ingest")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_emit = sub.add_parser("emit", help="Edge: append one capture packet to the local outbox")
    p_emit.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_emit.add_argument("--machine", required=True, help="Edge machine id")
    p_emit.add_argument("--stream", default="dialogue")
    p_emit.add_argument("--source", default="dialogue")
    p_emit.add_argument("--role", default="user")
    p_emit.add_argument("--session", default=None)
    p_emit.add_argument("--time", default=None, help="ISO timestamp (default: now)")
    p_emit.add_argument("--id", dest="entry_id", default=None)
    p_emit.add_argument("--origin", default=None)
    p_emit.add_argument("--outbox-dir", type=Path, default=None)
    p_emit.add_argument("text", nargs="*", help="Content; omit to read stdin")

    p_in = sub.add_parser("ingest", help="Hub: ingest incoming/<machine_id>/*.jsonl via writer.py")
    p_in.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_in.add_argument("--incoming-dir", type=Path, default=None)
    p_in.add_argument("--dry-run", action="store_true")

    p_flush = sub.add_parser("flush", help="Edge: push queued outbox packets to the hub POST /v1/ingest")
    p_flush.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_flush.add_argument("--remote", default=None, help="Hub base URL (default: config hub_url)")
    p_flush.add_argument("--ingest-token", default=None, help="Ingest token (default: config ingest_token)")
    p_flush.add_argument("--outbox-dir", type=Path, default=None)
    p_flush.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "emit":
        content = " ".join(args.text) if args.text else sys.stdin.read()
        try:
            packet = make_packet(
                machine_id=args.machine, content=content, timestamp=args.time, stream=args.stream,
                source=args.source, role=args.role, session=args.session, entry_id=args.entry_id,
                origin=args.origin,
            )
            path = emit_outbox(packet, args.outbox_dir, args.root)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(f"queued\t{path}\t{packet['id']}")
        return 0

    if args.cmd == "flush":
        from lever_secondbrain.runtime.config import load_config

        cfg = load_config({"hub_url": args.remote, "ingest_token": args.ingest_token}, repo_root=args.root)
        if not cfg["hub_url"]:
            print("ERROR: no hub URL (pass --remote or set hub_url)", file=sys.stderr)
            return 2
        flushed = flush_outbox(cfg["hub_url"], cfg["ingest_token"], args.outbox_dir, args.root, args.dry_run)
        print(
            f"[{'dry-run' if args.dry_run else 'flush'}] files={flushed['files']} records={flushed['records']} "
            f"flushed_files={flushed['flushed_files']} written={flushed['written']} "
            f"duplicates={flushed['duplicates']} failed_files={flushed['failed_files']} errors={len(flushed['errors'])}"
        )
        for err in flushed["errors"][:20]:
            print(f"ERROR: {err}", file=sys.stderr)
        return 0 if flushed["ok"] else 1

    report = ingest_incoming(args.incoming_dir, args.root, args.dry_run)
    print(
        f"[{'dry-run' if args.dry_run else 'ingest'}] files={report['files_scanned']} records={report['records']} "
        f"written={report['written']} duplicates={report['duplicates']} would_write={report['would_write']} "
        f"processed={report['files_processed']} failed={report['files_failed']} "
        f"validation_passed={report['validation_passed']} validation_failed={report['validation_failed']} "
        f"errors={len(report['errors'])}"
    )
    for err in report["errors"][:20]:
        print(f"ERROR: {err}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
