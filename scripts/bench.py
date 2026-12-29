#!/usr/bin/env python3
"""Zero-LLM reproducible engineering benchmark for SecondBrain (stdlib only, Python 3.9+).

Synthesizes bilingual (English + Chinese) sb-mem-v2 records in an isolated temporary
vault, measures full/incremental FTS5 and upper-space indexing latency, FTS5 and
sb_recall P50/P95 query latency, SQLite footprint, peak traced memory, deterministic
retrieval hit@1 / hit@5 / MRR, and verifies 0 leaks for ai-stop and protected zones.

Usage:
  python3 scripts/bench.py [--entries 10000] [--queries 40] [--json] [--markdown]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import platform
import sqlite3
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lever_secondbrain.capture.writer import CaptureEntry, append_entries, append_entry, format_entry_ts
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime.init import init_workspace
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.safeguards import integrity as INT
from lever_secondbrain.state import fts as FTS

STOP_CANARY = "SB_BENCH_STOP_CANARY_8801"
PROTECTED_CANARY = "SB_BENCH_PROTECTED_CANARY_8802"

# Deterministic bilingual golden queries paired with unique needle sentences.
GOLDEN_NEEDLES: tuple[tuple[str, str, str], ...] = (
    ("en_01", "quartz telemetry pipeline rollback", "Decided to keep quartz telemetry pipeline rollback strictly deterministic with atomic checkpoints."),
    ("en_02", "obsidian vault symlink guard", "Verified that obsidian vault symlink guard blocks directory traversal before reading bytes."),
    ("en_03", "stateless streamable mcp origin", "Hardened stateless streamable mcp origin checks so non-empty Origin headers always return 403."),
    ("en_04", "prefix sha256 tamper chain", "Enabled prefix sha256 tamper chain over 01-memory plaintext logs without mutating history."),
    ("en_05", "dual pool human voice ranking", "Tuned dual pool human voice ranking so long assistant outputs never starve short user quotes."),
    ("en_06", "encrypted age zstd restore drill", "Completed encrypted age zstd restore drill inside an isolated sandbox with dual checksums."),
    ("en_07", "cognition confirmed authority lock", "Locked cognition confirmed authority lock in code so automated jobs only write auto drafts."),
    ("en_08", "windowless task scheduler pythonw", "Configured windowless task scheduler pythonw for silent background capture ticks on Windows."),
    ("en_09", "live notes one way freeze", "Moved finalized draft from live notes one way freeze into immutable writings stream."),
    ("en_10", "zero dependency stdlib microkernel", "Preserved zero dependency stdlib microkernel across macOS, Linux, and Windows on Python 3.9+."),
    ("zh_01", "\u6676\u632f\u9065\u6d4b\u56de\u6eda\u68c0\u67e5\u70b9", "\u62cd\u677f\uff1a\u6676\u632f\u9065\u6d4b\u56de\u6eda\u68c0\u67e5\u70b9\u5fc5\u987b\u8d70\u539f\u5b50\u66ff\u6362\uff0c\u7edd\u4e0d\u534a\u9014\u8986\u76d6\u539f\u6587\u3002"),
    ("zh_02", "\u7b26\u53f7\u94fe\u63a5\u9003\u9038\u9632\u62a4\u7f51", "\u5df2\u9a8c\u8bc1\u7b26\u53f7\u94fe\u63a5\u9003\u9038\u9632\u62a4\u7f51\u5728\u6253\u5f00\u6587\u4ef6\u524d\u62e6\u622a\u8d8a\u754c\u8def\u5f84\u3002"),
    ("zh_03", "\u53cc\u6c60\u4eba\u58f0\u9632\u7a00\u91ca\u521d\u7b5b", "\u5f00\u542f\u53cc\u6c60\u4eba\u58f0\u9632\u7a00\u91ca\u521d\u7b5b\u540e\uff0c\u77ed\u53e5\u7528\u6237\u539f\u8bdd\u4e0d\u518d\u88ab\u957f\u56de\u590d\u6df9\u6ca1\u3002"),
    ("zh_04", "\u7eaf\u6587\u672c\u524d\u7f00\u54c8\u5e0c\u94fe", "\u7eaf\u6587\u672c\u524d\u7f00\u54c8\u5e0c\u94fe\u4ec5\u6821\u9a8c\u8bb0\u5fc6\u539f\u6863\u53ea\u8ffd\u52a0\u4e0d\u7be1\u6539\uff0c\u96f6\u7834\u574f\u6027\u3002"),
    ("zh_05", "\u6d3b\u5907\u5fd8\u5f55\u5355\u5411\u5c01\u5b58", "\u5b9a\u7a3f\u7b14\u8bb0\u901a\u8fc7\u6d3b\u5907\u5fd8\u5f55\u5355\u5411\u5c01\u5b58\u5e42\u7b49\u5199\u5165\u4e0d\u53ef\u53d8\u5e95\u5ea7\u3002"),
    ("zh_06", "\u52a0\u5bc6\u51b7\u5907\u6c99\u76d2\u8fd8\u539f\u6f14\u7ec3", "\u6708\u5ea6\u52a0\u5bc6\u51b7\u5907\u6c99\u76d2\u8fd8\u539f\u6f14\u7ec3\u901a\u8fc7\u5185\u5916\u53cc\u6821\u9a8c\u548c\u9a8c\u771f\u3002"),
    ("zh_07", "\u4eba\u673a\u5199\u6743\u4ee3\u7801\u7ea7\u786c\u9501", "\u4eba\u673a\u5199\u6743\u4ee3\u7801\u7ea7\u786c\u9501\u786e\u4fdd AI \u6c38\u4e0d\u8986\u76d6\u5df2\u786e\u8ba4\u8ba4\u77e5\u9875\u3002"),
    ("zh_08", "\u65e0\u635f\u5408\u5e76\u5bbf\u4e3b\u914d\u7f6e\u5907\u4efd", "\u65e0\u635f\u5408\u5e76\u5bbf\u4e3b\u914d\u7f6e\u5907\u4efd\u5148\u5199 .bak \u518d\u539f\u5b50\u66ff\u6362\uff0c\u4fdd\u7559\u539f\u6709\u670d\u52a1\u3002"),
    ("zh_09", "\u6d01\u51c0\u5ba4\u8de8\u5e73\u53f0\u7aef\u5230\u7aef", "\u6d01\u51c0\u5ba4\u8de8\u5e73\u53f0\u7aef\u5230\u7aef\u9a8c\u8bc1\u516d\u5927\u4e3b\u529b\u5bbf\u4e3b\u7684\u771f\u5b9e\u65e5\u5fd7\u51b7\u542f\u52a8\u3002"),
    ("zh_10", "\u7eaf\u6807\u51c6\u5e93\u96f6\u4f9d\u8d56\u5fae\u5185\u6838", "\u575a\u6301\u7eaf\u6807\u51c6\u5e93\u96f6\u4f9d\u8d56\u5fae\u5185\u6838\uff0c\u65e0\u9700 API Key \u5373\u53ef\u8dd1\u901a\u6838\u5fc3\u95ed\u73af\u3002"),
)

_FILLER_TOPICS_EN = (
    "local capture cursor mtime verification and incremental offset tracking",
    "markdown frontmatter schema compatibility across daily dialogue streams",
    "filesystem locking semantics on macOS Linux and Windows hosts",
    "periodic nightly digest scheduling and job status observability",
    "plain text attachments pointer validation without copying binary blobs",
    "structured timeline milestones grouped by domain tags and weeks",
)

_FILLER_TOPICS_ZH = (
    "\u672c\u5730\u589e\u91cf\u6e38\u6807\u4e0e\u5b57\u8282\u504f\u79fb\u91cf\u65ad\u70b9\u7eed\u91c7\u6821\u9a8c",
    "\u7eaf\u6587\u672c\u8bb0\u5fc6\u539f\u6863\u53ea\u8ffd\u52a0\u683c\u5f0f\u4e0e\u5750\u6807\u56de\u6eaf\u5951\u7ea6",
    "\u8de8\u5e73\u53f0\u6587\u4ef6\u9501\u4e0e\u539f\u5b50\u66ff\u6362\u9632\u5e76\u53d1\u51b2\u7a81",
    "\u591c\u95f4\u5b9a\u65f6\u95ed\u73af\u4e0e\u53ea\u8bfb\u4f53\u68c0\u72b6\u6001\u89c2\u6d4b",
    "\u5916\u6302\u591a\u5a92\u4f53\u903b\u8f91\u6307\u9488\u4e0e\u53ea\u8bfb\u6302\u8f7d\u8fb9\u754c",
    "\u591a\u5c3a\u5ea6\u4e2a\u4eba\u65f6\u95f4\u8f74\u4e0e\u5927\u4e8b\u8bb0\u6c47\u603b",
)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = min(len(ordered) - 1, int(math.ceil(rank)))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _build_corpus(sandbox: Path, total_entries: int) -> dict[str, str]:
    """Generate deterministic bilingual sb-mem-v2 corpus and return needle_id -> coordinate."""
    base_day = dt.date(2026, 10, 1)
    tz = dt.datetime.now().astimezone().tzinfo
    num_days = max(1, min(60, max(1, total_entries // 200)))
    needle_count = min(len(GOLDEN_NEEDLES), max(1, total_entries))
    filler_count = max(0, total_entries - needle_count)

    by_day: dict[int, list[CaptureEntry]] = {}
    roles = ("user", "assistant", "assistant", "note", "record")
    sources = ("codex", "agy", "dsh", "workbuddy", "claude-code", "qwen")

    for i in range(filler_count):
        day_idx = i % num_days
        day = base_day + dt.timedelta(days=day_idx)
        sec_offset = (i // num_days) * 7 % 80000
        ts = dt.datetime(day.year, day.month, day.day, 8, 0, 0, tzinfo=tz) + dt.timedelta(seconds=sec_offset)
        role = roles[i % len(roles)]
        source = sources[i % len(sources)]
        kind = "note" if role == "note" else "dialogue"
        if i % 2 == 0:
            topic = _FILLER_TOPICS_EN[i % len(_FILLER_TOPICS_EN)]
            content = f"Synthetic engineering note #{i} covering {topic} in module batch-{day_idx:02d}."
        else:
            topic = _FILLER_TOPICS_ZH[i % len(_FILLER_TOPICS_ZH)]
            content = f"\u5408\u6210\u5de5\u7a0b\u8bb0\u5f55 #{i}\uff1a\u56f4\u7ed5{topic}\u7684\u6279\u6b21 batch-{day_idx:02d} \u8ba8\u8bba\u3002"
        by_day.setdefault(day_idx, []).append(
            CaptureEntry(
                timestamp=ts,
                source=source,
                role=role,
                kind=kind,
                session=f"bench-sess-{day_idx:02d}-{i % 5}",
                entry_id=f"bench-f-{i:06d}",
                content=content,
            )
        )

    needle_entries: list[tuple[str, CaptureEntry]] = []
    for idx, (nid, _query, body) in enumerate(GOLDEN_NEEDLES[:needle_count]):
        day_idx = idx % num_days
        day = base_day + dt.timedelta(days=day_idx)
        ts = dt.datetime(day.year, day.month, day.day, 18, idx % 50, 15, tzinfo=tz)
        entry = CaptureEntry(
            timestamp=ts,
            source=sources[idx % len(sources)],
            role="user",
            kind="dialogue",
            session=f"bench-needle-{idx:02d}",
            entry_id=f"bench-n-{nid}",
            content=body,
        )
        needle_entries.append((nid, entry))
        by_day.setdefault(day_idx, []).append(entry)

    # Flush batched day writes through the real sb-mem-v2 writer.
    id_to_coord: dict[str, str] = {}
    for day_idx in sorted(by_day):
        results = append_entries(by_day[day_idx], repo_root=sandbox)
        for entry, res in zip(by_day[day_idx], results):
            if entry.entry_id.startswith("bench-n-"):
                id_to_coord[entry.entry_id[len("bench-n-") :]] = res.coordinate

    # Inject ai-stop entry + protected directory file to verify 0 leakage.
    probe_ts = dt.datetime(2026, 12, 20, 12, 0, 0, tzinfo=tz)
    append_entry(
        CaptureEntry(
            timestamp=probe_ts,
            source="bench-stop",
            role="note",
            kind="note",
            entry_id="bench-stop-canary",
            content=f"ai-stop: true\n{STOP_CANARY}",
        ),
        repo_root=sandbox,
    )
    prot_dir = sandbox / "vault" / "01-memory" / "\u53d7\u4fdd\u62a4\u8d44\u6599"
    prot_dir.mkdir(parents=True, exist_ok=True)
    (prot_dir / "2026-12-20__bench-protected.md").write_text(
        "---\n"
        "schema: sb-mem-v2\n"
        "date: 2026-12-20\n"
        "source: bench-protected\n"
        "stream: note\n"
        "---\n\n"
        "## [12:05] note \u00b7 id:bench-prot-canary\n"
        f"<!-- ts: {format_entry_ts(probe_ts)} -->\n"
        f"{PROTECTED_CANARY}\n",
        encoding="utf-8",
    )

    # Seed upper-space pages (cognition + safeguards) so upper_index and sb_recall are exercised end-to-end.
    formal_dir = sandbox / "vault" / "02-spaces" / "cognition" / "formal"
    formal_dir.mkdir(parents=True, exist_ok=True)
    for i in range(10):
        (formal_dir / f"bench-cognition-{i:02d}.md").write_text(
            f"---\ntitle: Bench Cognition {i}\nauthority: confirmed\nupdated: 2026-12-20\n---\n\n"
            f"# Bench Cognition {i}\n\n"
            f"Deterministic microkernel judgment #{i} about local plaintext sovereignty.\n",
            encoding="utf-8",
        )
    return id_to_coord


def run_benchmark(*, entries: int = 10000, queries: int = 40) -> dict[str, Any]:
    if entries < 1:
        raise ValueError("--entries must be >= 1")
    if queries < 1:
        raise ValueError("--queries must be >= 1")

    tracemalloc.start()
    try:
        with tempfile.TemporaryDirectory(prefix="sb-bench-") as tmp_str:
            sandbox = (Path(tmp_str) / "repo").resolve()
            (sandbox / "lever_secondbrain").mkdir(parents=True)
            (sandbox / ".runtime").mkdir(parents=True)
            (sandbox / "lever_secondbrain" / "paths.toml").write_text(
                (REPO_ROOT / "lever_secondbrain" / "paths.toml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            init_workspace(repo_root=sandbox, lang="en", template_source_root=REPO_ROOT)

            t_gen0 = time.perf_counter()
            needle_coords = _build_corpus(sandbox, entries)
            gen_ms = (time.perf_counter() - t_gen0) * 1000.0

            # 1. Full FTS5 build
            t0 = time.perf_counter()
            fts_full = FTS.index_memory(repo_root=sandbox, reset=True)
            fts_full_ms = (time.perf_counter() - t0) * 1000.0

            # 2. Upper-space FTS5 build
            t1 = time.perf_counter()
            upper_full = UI.index_upper(repo_root=sandbox, reset=True)
            upper_full_ms = (time.perf_counter() - t1) * 1000.0

            # 3. Incremental FTS5 update (+50 entries on a new date)
            inc_tz = dt.datetime.now().astimezone().tzinfo
            inc_entries = [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 10, i % 60, i % 60, tzinfo=inc_tz),
                    source="codex",
                    role="user",
                    kind="dialogue",
                    session="bench-inc-01",
                    entry_id=f"bench-inc-{i:04d}",
                    content=f"Incremental batch update entry #{i} for FTS5 latency benchmark.",
                )
                for i in range(50)
            ]
            append_entries(inc_entries, repo_root=sandbox)
            t2 = time.perf_counter()
            fts_inc = FTS.index_memory(repo_root=sandbox, reset=False)
            fts_inc_ms = (time.perf_counter() - t2) * 1000.0

            # 3b. Plaintext 01-memory prefix SHA-256 integrity chain init + verify
            t_int_init = time.perf_counter()
            int_init = INT.init_integrity(repo_root=sandbox)
            integrity_init_ms = (time.perf_counter() - t_int_init) * 1000.0

            t_int_ver = time.perf_counter()
            int_ver = INT.verify_integrity(repo_root=sandbox)
            integrity_verify_ms = (time.perf_counter() - t_int_ver) * 1000.0

            # 4. FTS5 search latency + deterministic hit@1 / hit@5 / MRR
            active_needles = [(nid, q) for nid, q, _ in GOLDEN_NEEDLES if nid in needle_coords]
            fts_latencies_ms: list[float] = []
            recall_latencies_ms: list[float] = []
            hit1 = 0
            hit5 = 0
            mrr_sum = 0.0

            for nid, q in active_needles:
                expected_coord = needle_coords[nid]
                ts_a = time.perf_counter()
                res = FTS.search(q, limit=5, repo_root=sandbox)
                fts_latencies_ms.append((time.perf_counter() - ts_a) * 1000.0)
                coords = [str(h.get("coordinate") or "") for h in (res.get("hits") or [])]
                if coords and coords[0] == expected_coord:
                    hit1 += 1
                if expected_coord in coords[:5]:
                    hit5 += 1
                    mrr_sum += 1.0 / (coords[:5].index(expected_coord) + 1)

                ts_b = time.perf_counter()
                RS.recall(repo_root=sandbox, query=q, memory_limit=5, record_audit=False)
                recall_latencies_ms.append((time.perf_counter() - ts_b) * 1000.0)

            # Additional latency iterations to reach requested query count
            extra_needed = max(0, queries - len(active_needles))
            for idx in range(extra_needed):
                _nid, q = active_needles[idx % len(active_needles)]
                ts_a = time.perf_counter()
                FTS.search(q, limit=5, repo_root=sandbox)
                fts_latencies_ms.append((time.perf_counter() - ts_a) * 1000.0)
                ts_b = time.perf_counter()
                RS.recall(repo_root=sandbox, query=q, memory_limit=5, record_audit=False)
                recall_latencies_ms.append((time.perf_counter() - ts_b) * 1000.0)

            # 5. Zero-leak privacy verification
            stop_fts_hits = len(FTS.search(STOP_CANARY, repo_root=sandbox).get("hits") or [])
            stop_recall_hits = int(RS.recall(repo_root=sandbox, query=STOP_CANARY, record_audit=False).get("total_hits") or 0)
            prot_fts_hits = len(FTS.search(PROTECTED_CANARY, repo_root=sandbox).get("hits") or [])
            prot_recall_hits = int(RS.recall(repo_root=sandbox, query=PROTECTED_CANARY, record_audit=False).get("total_hits") or 0)
            ai_stop_leaks = stop_fts_hits + stop_recall_hits
            protected_dir_leaks = prot_fts_hits + prot_recall_hits

            fts_db_bytes = FTS.db_path(sandbox).stat().st_size if FTS.db_path(sandbox).is_file() else 0
            upper_db_bytes = UI.db_path(sandbox).stat().st_size if UI.db_path(sandbox).is_file() else 0
            _cur_mem, peak_mem_bytes = tracemalloc.get_traced_memory()

            n_eval = max(1, len(active_needles))
            indexed_total = int(fts_full.get("entries_indexed") or 0)
            throughput = indexed_total / max(0.001, fts_full_ms / 1000.0)

            ok = (
                (ai_stop_leaks == 0)
                and (protected_dir_leaks == 0)
                and (indexed_total >= entries)
                and bool(int_init.get("ok"))
                and bool(int_ver.get("ok"))
            )
            return {
                "ok": ok,
                "environment": {
                    "os": platform.system(),
                    "os_release": platform.release(),
                    "machine": platform.machine(),
                    "python_version": platform.python_version(),
                    "sqlite_version": sqlite3.sqlite_version,
                },
                "corpus": {
                    "requested_entries": entries,
                    "indexed_entries_full": indexed_total,
                    "incremental_added_entries": int(fts_inc.get("entries_indexed") or 0),
                    "upper_docs_indexed": int(upper_full.get("doc_count") or 0),
                    "corpus_generate_ms": round(gen_ms, 2),
                },
                "timings_ms": {
                    "fts5_full_index_ms": round(fts_full_ms, 2),
                    "fts5_full_throughput_entries_per_sec": round(throughput, 1),
                    "upper_index_ms": round(upper_full_ms, 2),
                    "fts5_incremental_50_ms": round(fts_inc_ms, 2),
                    "integrity_init_ms": round(integrity_init_ms, 2),
                    "integrity_verify_ms": round(integrity_verify_ms, 2),
                    "fts5_search_p50_ms": round(_percentile(fts_latencies_ms, 50), 2),
                    "fts5_search_p95_ms": round(_percentile(fts_latencies_ms, 95), 2),
                    "sb_recall_p50_ms": round(_percentile(recall_latencies_ms, 50), 2),
                    "sb_recall_p95_ms": round(_percentile(recall_latencies_ms, 95), 2),
                },
                "footprint": {
                    "fts5_sqlite_bytes": fts_db_bytes,
                    "fts5_sqlite_mib": round(fts_db_bytes / (1024 * 1024), 2),
                    "upper_fts_sqlite_bytes": upper_db_bytes,
                    "upper_fts_sqlite_kib": round(upper_db_bytes / 1024.0, 2),
                    "peak_traced_memory_mib": round(peak_mem_bytes / (1024 * 1024), 2),
                },
                "retrieval_accuracy": {
                    "queries_evaluated": len(active_needles),
                    "hit_at_1": round(hit1 / n_eval, 4),
                    "hit_at_5": round(hit5 / n_eval, 4),
                    "mrr": round(mrr_sum / n_eval, 4),
                },
                "privacy_invariants": {
                    "ai_stop_leaks": ai_stop_leaks,
                    "protected_dir_leaks": protected_dir_leaks,
                },
            }
    finally:
        tracemalloc.stop()


def format_markdown(rep: dict[str, Any]) -> str:
    env = rep["environment"]
    t = rep["timings_ms"]
    fp = rep["footprint"]
    acc = rep["retrieval_accuracy"]
    priv = rep["privacy_invariants"]
    corpus = rep["corpus"]
    lines = [
        f"Environment: {env['os']} ({env['machine']}), Python {env['python_version']}, SQLite {env['sqlite_version']} — {corpus['indexed_entries_full']:,} bilingual entries (zero LLM, pure stdlib).",
        "",
        "| Metric | Measured Result |",
        "| --- | --- |",
        f"| Full FTS5 Index ({corpus['indexed_entries_full']:,} entries) | {t['fts5_full_index_ms']:.1f} ms ({t['fts5_full_throughput_entries_per_sec']:,.0f} entries/s) |",
        f"| Incremental FTS5 Update (+50 entries) | {t['fts5_incremental_50_ms']:.1f} ms |",
        f"| Upper-Space Index Build ({corpus['upper_docs_indexed']} docs) | {t['upper_index_ms']:.1f} ms |",
        f"| `01-memory` SHA-256 Prefix Integrity Init / Verify | {t['integrity_init_ms']:.1f} ms / {t['integrity_verify_ms']:.1f} ms |",
        f"| FTS5 Search Latency (P50 / P95) | {t['fts5_search_p50_ms']:.2f} ms / {t['fts5_search_p95_ms']:.2f} ms |",
        f"| `sb_recall` Multi-Layer Latency (P50 / P95) | {t['sb_recall_p50_ms']:.2f} ms / {t['sb_recall_p95_ms']:.2f} ms |",
        f"| SQLite Footprint (`fts5.sqlite` / `upper_fts.sqlite`) | {fp['fts5_sqlite_mib']:.2f} MiB / {fp['upper_fts_sqlite_kib']:.1f} KiB |",
        f"| Peak Traced Python Memory | {fp['peak_traced_memory_mib']:.2f} MiB |",
        f"| Synthetic Bilingual Coordinate Accuracy (`hit@1` / `hit@5` / `MRR`) | {acc['hit_at_1']*100:.1f}% / {acc['hit_at_5']*100:.1f}% / {acc['mrr']:.4f} |",
        f"| `ai-stop` & Protected-Zone Leaks | {priv['ai_stop_leaks']} / {priv['protected_dir_leaks']} |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Zero-LLM reproducible engineering benchmark for SecondBrain")
    parser.add_argument("--entries", type=int, default=10000, help="Number of synthetic bilingual entries (default: 10000)")
    parser.add_argument("--queries", type=int, default=40, help="Number of latency queries to execute (default: 40)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print structured JSON")
    parser.add_argument("--markdown", action="store_true", help="Print Markdown summary table")
    args = parser.parse_args(argv)

    rep = run_benchmark(entries=args.entries, queries=args.queries)
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(format_markdown(rep))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
