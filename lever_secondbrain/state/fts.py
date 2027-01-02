"""SQLite FTS5/BM25 local search over 01-memory (stdlib only, Python 3.9+).

Chinese text is indexed with a character-spaced ``search_text`` column
(unicode61 tokens); queries convert CJK runs into phrase tokens, so both
Chinese substrings and Latin terms work without extra dependencies.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Iterator

from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.query import reader
from lever_secondbrain.runtime.filelock import lock_file, unlock_file
from lever_secondbrain.runtime.paths import memory_dir, repo_root_of
from lever_secondbrain.runtime.planes import is_entry_suppressed, load_suppressed_entries
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path, redact

_LOGGER = logging.getLogger(__name__)

STATE_REL = Path(".runtime") / "state" / "fts5.sqlite"
SCHEMA_VERSION = "2"
FILTER_VERSION = "3"
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
TOKEN_RUN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")

ROLE_WEIGHTS: dict[str, float] = {
    "user": 1.6,
    "note": 1.3,
    "assistant": 1.0,
    "import": 0.9,
    "record": 0.5,
}
_HUMAN_VOICE_ROLES: tuple[str, ...] = ("user", "note")

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS entries USING fts5(
    coordinate UNINDEXED,
    path UNINDEXED,
    date UNINDEXED,
    time UNINDEXED,
    ts UNINDEXED,
    role UNINDEXED,
    source UNINDEXED,
    stream UNINDEXED,
    session UNINDEXED,
    entry_id UNINDEXED,
    content UNINDEXED,
    search_text,
    tokenize='unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    mtime REAL,
    size INTEGER,
    entries INTEGER,
    indexed_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class StateError(RuntimeError):
    pass


def db_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / STATE_REL


def _entry_columns(conn: sqlite3.Connection) -> set[str]:
    try:
        rows = conn.execute("PRAGMA table_info(entries)").fetchall()
        return {str(r[1]) for r in rows}
    except sqlite3.Error:
        return set()


def _needs_schema_upgrade(db: Path) -> bool:
    if not db.is_file():
        return False
    conn = sqlite3.connect(str(db))
    try:
        cols = _entry_columns(conn)
        if not cols:
            return False
        if "session" not in cols or "ts" not in cols:
            return True
        try:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('schema_version', 'filter_version')"
            ).fetchall()
        except sqlite3.Error:
            return True
        meta = {str(r[0]): str(r[1]) for r in rows}
        return (
            meta.get("schema_version") != SCHEMA_VERSION
            or meta.get("filter_version") != FILTER_VERSION
        )
    finally:
        conn.close()


def _connect(db: Path, *, ensure_schema: bool = True, journal_mode: str = "WAL") -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    if ensure_schema:
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.executescript(SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('filter_version', ?)", (FILTER_VERSION,))
    return conn


def _connect_readonly(db: Path) -> sqlite3.Connection:
    """Open an existing FTS5 database strictly read-only, falling back to immutable=1 on 0555 dirs."""
    base_uri = db.resolve().as_uri()
    has_wal = (db.parent / f"{db.name}-wal").exists()
    suffixes = ("?mode=ro", "?mode=ro&immutable=1") if has_wal else ("?mode=ro&immutable=1", "?mode=ro")
    last_exc: sqlite3.Error | None = None
    for suffix in suffixes:
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"{base_uri}{suffix}", uri=True, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except sqlite3.Error as exc:
            last_exc = exc
            if conn is not None:
                conn.close()
    assert last_exc is not None
    raise last_exc


@contextlib.contextmanager
def _fts_write_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        lock_file(fd, exclusive=True, blocking=True)
        yield
    finally:
        try:
            unlock_file(fd)
        finally:
            os.close(fd)


@contextlib.contextmanager
def _fts_read_lock(db: Path) -> Iterator[None]:
    """Acquire a shared file lock only when the FTS lock file or DB already exists."""
    lock_path = db.parent / ".fts5.lock"
    if not lock_path.exists() and not db.is_file():
        yield
        return
    try:
        flags = os.O_RDONLY if lock_path.exists() else (os.O_CREAT | os.O_RDWR)
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError:
        yield
        return
    try:
        lock_file(fd, exclusive=False, blocking=True)
        yield
    finally:
        try:
            unlock_file(fd)
        finally:
            os.close(fd)


def _cleanup_sqlite_files(db: Path, *, include_main: bool = True) -> None:
    suffixes = ("", "-wal", "-shm") if include_main else ("-wal", "-shm")
    for suffix in suffixes:
        p = Path(str(db) + suffix)
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _sweep_stale_rebuild_files(db_dir: Path) -> None:
    if not db_dir.is_dir():
        return
    for p in db_dir.glob(".fts5.rebuild.*.sqlite*"):
        try:
            if p.is_file() or p.is_symlink():
                p.unlink()
        except OSError:
            pass


def _file_frontmatter_has_stop_marker(
    rel_path: str,
    mdir: Path,
    cache: dict[str, bool],
) -> bool:
    if rel_path in cache:
        return cache[rel_path]
    blocked = False
    rel = Path(rel_path)
    if rel.is_absolute() or is_protected_path(rel, mdir):
        blocked = True
    else:
        raw_target = mdir / rel
        if is_protected_path(raw_target, mdir):
            blocked = True
        else:
            try:
                resolved_mdir = mdir.resolve()
                target = raw_target.resolve()
                target.relative_to(resolved_mdir)
            except (OSError, ValueError):
                blocked = True
            else:
                if is_protected_path(target, mdir):
                    blocked = True
                elif target.is_file():
                    try:
                        with target.open("r", encoding="utf-8", errors="replace") as fh:
                            first = fh.readline()
                            if first.lstrip("\ufeff").rstrip("\r\n") == "---":
                                fm_lines = ["---"]
                                closed = False
                                for line in fh:
                                    stripped_line = line.rstrip("\r\n")
                                    fm_lines.append(stripped_line)
                                    if stripped_line == "---":
                                        closed = True
                                        break
                                if closed and has_stop_marker("\n".join(fm_lines)):
                                    blocked = True
                    except OSError:
                        blocked = True
    cache[rel_path] = blocked
    return blocked


def tokenize_zh(text: str) -> str:
    out = CJK_RE.sub(lambda m: " " + m.group(0) + " ", text or "")
    return re.sub(r"\s+", " ", out).strip()


def build_match(query: str) -> str:
    terms: list[str] = []
    for run in TOKEN_RUN_RE.findall(query or ""):
        if CJK_RE.search(run):
            terms.append('"' + " ".join(run) + '"')
        else:
            terms.append('"' + run.replace('"', '""') + '"')
    return " AND ".join(terms)


def build_relaxed_terms(query: str) -> tuple[list[str], list[str]]:
    """Return (fts_terms, raw_terms) using overlapping 2-grams for CJK runs >= 3 chars."""
    fts_terms: list[str] = []
    raw_terms: list[str] = []
    seen: set[str] = set()
    for run in TOKEN_RUN_RE.findall(query or ""):
        if CJK_RE.search(run):
            if len(run) >= 3:
                for i in range(len(run) - 1):
                    bg = run[i : i + 2]
                    if bg not in seen:
                        seen.add(bg)
                        raw_terms.append(bg)
                        fts_terms.append('"' + " ".join(bg) + '"')
            else:
                if run not in seen:
                    seen.add(run)
                    raw_terms.append(run)
                    fts_terms.append('"' + " ".join(run) + '"')
        else:
            low = run.lower()
            if low not in seen:
                seen.add(low)
                raw_terms.append(low)
                fts_terms.append('"' + run.replace('"', '""') + '"')
    return fts_terms, raw_terms


def _recency_boost(date_str: str, today: dt.date) -> float:
    try:
        d = dt.date.fromisoformat(date_str)
    except ValueError:
        return 1.0
    age_days = max(0, (today - d).days)
    return 1.0 + 0.15 / (1.0 + age_days / 30.0)


def _strip_meta(content: str) -> str:
    lines = content.splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _populate_index(
    conn: sqlite3.Connection,
    mdir: Path,
    *,
    reset: bool,
) -> dict[str, int]:
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    known = {} if reset else {row["path"]: row for row in conn.execute("SELECT path, mtime, size FROM files")}
    seen: set[str] = set()
    files_indexed = 0
    files_skipped = 0
    files_errored = 0
    entries_indexed = 0
    removed_files = 0
    for md in reader.iter_memory_files(mdir):
        rel = md.relative_to(mdir).as_posix()
        seen.add(rel)
        try:
            st = md.stat()
        except OSError as exc:
            _LOGGER.warning("skipping unreadable memory file %s during stat: %s", rel, exc)
            files_skipped += 1
            files_errored += 1
            continue
        prev = known.get(rel)
        if not reset and prev is not None and abs(float(prev["mtime"]) - st.st_mtime) < 1e-6 \
                and int(prev["size"]) == st.st_size:
            files_skipped += 1
            continue
        try:
            hits = reader._parse_file(md, mdir)
        except OSError as exc:
            _LOGGER.warning("skipping unreadable memory file %s during parse: %s", rel, exc)
            files_skipped += 1
            files_errored += 1
            continue
        conn.execute("DELETE FROM entries WHERE path = ?", (rel,))
        rows = []
        for hit in hits:
            body = _strip_meta(hit.content)
            if not body:
                continue
            if has_stop_marker(hit.content) or has_stop_marker(body):
                continue
            if hit.role == "user" and is_injected_user_noise(body):
                continue
            search_text = tokenize_zh(" ".join(p for p in (hit.date, body) if p))
            rows.append((hit.coordinate, rel, hit.date, hit.time, hit.ts or "", hit.role, hit.source,
                         hit.stream, hit.session or "", hit.entry_id, body, search_text))
        if rows:
            conn.executemany(
                "INSERT INTO entries(coordinate, path, date, time, ts, role, source, stream, session, "
                "entry_id, content, search_text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        conn.execute("INSERT OR REPLACE INTO files(path, mtime, size, entries, indexed_at) "
                     "VALUES (?,?,?,?,?)", (rel, st.st_mtime, st.st_size, len(rows), now))
        files_indexed += 1
        entries_indexed += len(rows)
    for rel in sorted(set(known) - seen):
        conn.execute("DELETE FROM entries WHERE path = ?", (rel,))
        conn.execute("DELETE FROM files WHERE path = ?", (rel,))
        removed_files += 1
    conn.commit()
    total_files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    total_entries = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    return {
        "files_indexed": files_indexed,
        "files_skipped": files_skipped,
        "files_errored": files_errored,
        "files_removed": removed_files,
        "entries_indexed": entries_indexed,
        "total_files": total_files,
        "total_entries": total_entries,
    }


def index_memory(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    reset: bool = False,
    dry_run: bool = False,
) -> dict:
    root = repo_root_of(repo_root)
    mdir = memory_dir(root, vault)
    db = db_path(root)
    if dry_run:
        files = reader.iter_memory_files(mdir) if mdir.is_dir() else []
        return {"db": str(db), "dry_run": True, "files_seen": len(files),
                "memory_dir": str(mdir), "exists": db.is_file()}
    if not mdir.is_dir():
        raise StateError("01-memory directory not found: " + str(mdir))

    lock_file = db.parent / ".fts5.lock"
    with _fts_write_lock(lock_file):
        _sweep_stale_rebuild_files(db.parent)
        effective_reset = reset or _needs_schema_upgrade(db)
        if effective_reset:
            fd, tmp_name = tempfile.mkstemp(dir=str(db.parent), prefix=".fts5.rebuild.", suffix=".sqlite")
            os.close(fd)
            tmp_db = Path(tmp_name)
            conn: sqlite3.Connection | None = None
            try:
                # Build in DELETE mode and checkpoint before atomic replace so no
                # orphan -wal/-shm sidecars can corrupt the swapped database.
                conn = _connect(tmp_db, ensure_schema=True, journal_mode="DELETE")
                stats = _populate_index(conn, mdir, reset=True)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
                conn.close()
                conn = None
                _cleanup_sqlite_files(tmp_db, include_main=False)
                os.replace(tmp_db, db)
                _cleanup_sqlite_files(db, include_main=False)
            except Exception:
                if conn is not None:
                    conn.close()
                _cleanup_sqlite_files(tmp_db, include_main=True)
                raise
        else:
            conn = _connect(db, ensure_schema=True, journal_mode="WAL")
            try:
                stats = _populate_index(conn, mdir, reset=False)
            finally:
                conn.close()

    return {
        "db": str(db),
        "dry_run": False,
        "memory_dir": str(mdir),
        **stats,
    }


def _snippet(content: str, query: str, width: int = 320) -> str:
    text = " ".join((content or "").split())
    if len(text) <= width:
        return text
    low = text.lower()
    pos = len(text)
    for run in TOKEN_RUN_RE.findall(query or ""):
        idx = low.find(run.lower())
        if idx >= 0:
            pos = min(pos, idx)
    if pos == len(text):
        _, raw_terms = build_relaxed_terms(query)
        for term in raw_terms:
            idx = low.find(term.lower())
            if idx >= 0:
                pos = min(pos, idx)
    start = max(0, pos - width // 3)
    end = min(len(text), start + width)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return prefix + text[start:end] + suffix


def _adjacent_context(
    rel_path: str,
    entry_id: str,
    session_id: str | None,
    window: int,
    *,
    mdir: Path,
    root: Path,
    redact_output: bool,
    file_cache: dict[str, list[reader.MemoryHit]],
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> dict[str, list[dict]]:
    if window <= 0:
        return {"before": [], "after": []}
    if rel_path not in file_cache:
        rel = Path(rel_path)
        resolved_mdir = mdir.resolve()
        fm_stop_cache: dict[str, bool] = {}
        if rel.is_absolute() or is_protected_path(rel, mdir) or _file_frontmatter_has_stop_marker(rel_path, mdir, fm_stop_cache):
            file_cache[rel_path] = []
        else:
            try:
                target = (mdir / rel).resolve()
                target.relative_to(resolved_mdir)
                if is_protected_path(target, mdir) or not target.is_file():
                    file_cache[rel_path] = []
                else:
                    parsed = reader._parse_file(target, mdir, suppressed=suppressed)
                    file_cache[rel_path] = [
                        h
                        for h in parsed
                        if not (
                            has_stop_marker(h.content)
                            or has_stop_marker(_strip_meta(h.content))
                            or (h.role == "user" and is_injected_user_noise(_strip_meta(h.content)))
                            or (suppressed is not None and is_entry_suppressed(h.entry_id, h.coordinate, suppressed))
                        )
                    ]
            except (OSError, ValueError):
                file_cache[rel_path] = []
    entries = file_cache[rel_path]
    if session_id:
        scoped = [h for h in entries if h.session == session_id]
        if any(h.entry_id == entry_id for h in scoped):
            entries = scoped
    idx = next((i for i, h in enumerate(entries) if h.entry_id == entry_id), None)
    if idx is None:
        return {"before": [], "after": []}

    def fmt(h: reader.MemoryHit) -> dict:
        body = _strip_meta(h.content)
        snip = " ".join(body.split())[:220]
        if redact_output:
            snip = redact(snip, root)
        return {
            "coordinate": h.coordinate,
            "date": h.date,
            "time": h.time,
            "role": h.role,
            "snippet": snip,
        }

    before = [fmt(h) for h in entries[max(0, idx - window) : idx]]
    after = [fmt(h) for h in entries[idx + 1 : idx + 1 + window]]
    return {"before": before, "after": after}


def _parse_role_list(role: str | None) -> list[str] | None:
    if not role:
        return None
    parts = [p.strip().lower() for p in str(role).split(",") if p.strip()]
    if not parts or "all" in parts:
        return None
    return parts


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _read_schema_version(conn: sqlite3.Connection, cols: set[str]) -> str:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        pass
    return "2" if ("session" in cols and "ts" in cols) else "1"


def _read_filter_version(conn: sqlite3.Connection) -> str | None:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'filter_version'").fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        pass
    return None


def search(
    query: str,
    *,
    limit: int = 10,
    date_from: str | None = None,
    date_to: str | None = None,
    role: str | None = None,
    source: str | None = None,
    stream: str | None = None,
    session: str | None = None,
    context: int = 0,
    repo_root: Path | None = None,
    vault: Path | None = None,
    redact_output: bool = True,
) -> dict:
    q = (query or "").strip()
    if not q:
        raise StateError("search query is required")
    root = repo_root_of(repo_root)
    db = db_path(root)
    if not db.is_file():
        raise StateError("FTS5 index not found; run `lever_secondbrain.state.cli index` first: " + str(db))
    match = build_match(q)
    if not match:
        return {"query": q, "match": "", "match_stage": "exact", "count": 0, "hits": []}

    lim = max(1, int(limit))
    roles_list = _parse_role_list(role)
    fetch_limit = max(lim * 5, 50)
    today = dt.date.today()

    with _fts_read_lock(db):
        if not db.is_file():
            raise StateError("FTS5 index not found; run `lever_secondbrain.state.cli index` first: " + str(db))
        conn = _connect_readonly(db)
        try:
            cols = _entry_columns(conn)
            has_v2 = "session" in cols and "ts" in cols
            db_filter_version = _read_filter_version(conn)

            def build_where(
                match_expr: str,
                effective_roles: list[str] | tuple[str, ...] | None = None,
            ) -> tuple[str, list]:
                where = ["entries MATCH ?"]
                params: list = [match_expr]
                if date_from:
                    where.append("date >= ?")
                    params.append(date_from)
                if date_to:
                    where.append("date <= ?")
                    params.append(date_to)
                if effective_roles:
                    placeholders = ",".join("?" for _ in effective_roles)
                    where.append(f"role IN ({placeholders})")
                    params.extend(effective_roles)
                if source:
                    where.append("source LIKE ? ESCAPE '\\'")
                    params.append("%" + _escape_like(source) + "%")
                if stream:
                    where.append("stream = ?")
                    params.append(stream)
                if session and has_v2:
                    where.append("session = ?")
                    params.append(session)
                return " AND ".join(where), params

            if has_v2 and db_filter_version == FILTER_VERSION:
                select_cols = (
                    "coordinate, path, date, time, ts, role, source, stream, session, entry_id, content, "
                    "bm25(entries, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1.0) AS rank "
                )
            elif has_v2:
                select_cols = (
                    "coordinate, path, date, time, ts, role, source, stream, session, entry_id, content, "
                    "bm25(entries, 0, 2.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 1.0) AS rank "
                )
            else:
                select_cols = (
                    "coordinate, path, date, time, '' AS ts, role, source, stream, '' AS session, entry_id, content, "
                    "bm25(entries, 0, 2.0, 0, 0, 0, 1.0, 0, 0, 1.0, 1.0) AS rank "
                )

            def _exec_pool(
                match_expr: str,
                effective_roles: list[str] | tuple[str, ...] | None,
            ) -> list[sqlite3.Row]:
                where_sql, params = build_where(match_expr, effective_roles)
                sql = f"SELECT {select_cols} FROM entries WHERE {where_sql} ORDER BY rank LIMIT ?"
                params.append(fetch_limit)
                return conn.execute(sql, params).fetchall()

            def run_sql(match_expr: str) -> list[sqlite3.Row]:
                if roles_list is not None:
                    return _exec_pool(match_expr, roles_list)
                # Dual-pool anti-starvation: protect human-voice (`user`, `note`) candidates
                # from being crowded out of the top-N BM25 window by long AI/record entries.
                human_rows = _exec_pool(match_expr, _HUMAN_VOICE_ROLES)
                mixed_rows = _exec_pool(match_expr, None)
                merged: list[sqlite3.Row] = []
                seen_coords: set[str] = set()
                for row in human_rows + mixed_rows:
                    coord = str(row["coordinate"])
                    if coord in seen_coords:
                        continue
                    seen_coords.add(coord)
                    merged.append(row)
                return merged

            exact_rows = run_sql(match)
            relaxed_rows: list[sqlite3.Row] = []
            relaxed_match = ""
            raw_terms: list[str] = []
            if len(exact_rows) < lim:
                fts_terms, raw_terms = build_relaxed_terms(q)
                if len(fts_terms) >= 2:
                    relaxed_match = " OR ".join(fts_terms)
                    if relaxed_match != match:
                        relaxed_rows = run_sql(relaxed_match)
        finally:
            conn.close()

    mdir = memory_dir(root, vault)
    suppressed = load_suppressed_entries(root)
    fm_stop_cache: dict[str, bool] = {}

    def _row_allowed(row: sqlite3.Row) -> bool:
        path_val = str(row["path"] or "")
        body_val = str(row["content"] or "")
        eid_val = str(row["entry_id"] or "")
        coord_val = str(row["coordinate"] or "")
        if is_entry_suppressed(eid_val, coord_val, suppressed):
            return False
        if path_val and is_protected_path(Path(path_val), mdir):
            return False
        if path_val and _file_frontmatter_has_stop_marker(path_val, mdir, fm_stop_cache):
            return False
        if has_stop_marker(body_val):
            return False
        if str(row["role"] or "") == "user" and is_injected_user_noise(body_val):
            return False
        return True

    scored: dict[str, tuple[float, str, sqlite3.Row]] = {}
    for row in exact_rows:
        if not _row_allowed(row):
            continue
        coord = str(row["coordinate"])
        base = max(0.001, -float(row["rank"]))
        rweight = ROLE_WEIGHTS.get(str(row["role"]), 1.0)
        boost = _recency_boost(str(row["date"] or ""), today)
        score = base * rweight * boost * 1.5
        scored[coord] = (score, "exact", row)

    if relaxed_rows and raw_terms:
        min_cov = 2 if len(raw_terms) >= 3 else 1
        for row in relaxed_rows:
            if not _row_allowed(row):
                continue
            coord = str(row["coordinate"])
            if coord in scored:
                continue
            body_low = (str(row["content"] or "") + " " + str(row["date"] or "")).lower()
            matched_terms = sum(1 for t in raw_terms if t.lower() in body_low)
            if matched_terms < min_cov:
                continue
            cov_ratio = matched_terms / float(len(raw_terms))
            base = max(0.001, -float(row["rank"]))
            rweight = ROLE_WEIGHTS.get(str(row["role"]), 1.0)
            boost = _recency_boost(str(row["date"] or ""), today)
            score = base * rweight * boost * (0.5 + 0.5 * cov_ratio)
            scored[coord] = (score, "relaxed_2gram", row)

    ranked = sorted(scored.values(), key=lambda item: (-item[0], str(item[2]["date"]), str(item[2]["time"])))[:lim]

    file_cache: dict[str, list[reader.MemoryHit]] = {}
    ctx_win = max(0, int(context))
    hits = []
    stages_used: set[str] = set()
    for final_score, stage, row in ranked:
        stages_used.add(stage)
        body = row["content"]
        snippet = _snippet(body, q)
        if redact_output:
            snippet = redact(snippet, root)
        sess = str(row["session"]) or None
        ts_val = str(row["ts"]) or None
        item: dict = {
            "coordinate": row["coordinate"],
            "path": row["path"],
            "date": row["date"],
            "time": row["time"],
            "ts": ts_val,
            "role": row["role"],
            "source": row["source"],
            "stream": row["stream"],
            "session": sess,
            "entry_id": row["entry_id"],
            "score": round(float(final_score), 4),
            "match_stage": stage,
            "snippet": snippet,
        }
        if ctx_win > 0:
            item["context"] = _adjacent_context(
                str(row["path"]),
                str(row["entry_id"]),
                sess,
                ctx_win,
                mdir=mdir,
                root=root,
                redact_output=redact_output,
                file_cache=file_cache,
                suppressed=suppressed,
            )
        hits.append(item)

    overall_stage = "exact" if stages_used <= {"exact"} else (
        "relaxed_2gram" if stages_used == {"relaxed_2gram"} else "mixed"
    )
    out = {
        "query": q,
        "match": match,
        "match_stage": overall_stage,
        "count": len(hits),
        "hits": hits,
    }
    if relaxed_match and "relaxed_2gram" in stages_used:
        out["relaxed_match"] = relaxed_match
    return out


def status(repo_root: Path | None = None, vault: Path | None = None) -> dict:
    root = repo_root_of(repo_root)
    db = db_path(root)
    out: dict = {"db": str(db), "exists": db.is_file(), "memory_dir": str(memory_dir(root, vault))}
    if not db.is_file():
        return out
    with _fts_read_lock(db):
        if not db.is_file():
            out["exists"] = False
            return out
        conn = _connect_readonly(db)
        try:
            cols = _entry_columns(conn)
            out["schema_version"] = _read_schema_version(conn, cols)
            out["files"] = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            out["entries"] = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            row = conn.execute("SELECT MIN(date) AS min_date, MAX(date) AS max_date FROM entries").fetchone()
            out["date_range"] = [row["min_date"], row["max_date"]]
            out["by_role"] = {r["role"]: r["n"] for r in conn.execute(
                "SELECT role, COUNT(*) AS n FROM entries GROUP BY role ORDER BY role")}
            row = conn.execute("SELECT MAX(indexed_at) AS last FROM files").fetchone()
            out["last_indexed_at"] = row["last"] if row else None
        finally:
            conn.close()
        out["size_bytes"] = db.stat().st_size
    return out
