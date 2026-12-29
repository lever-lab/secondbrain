"""Machine-readable registry of SecondBrain core pipelines and periodic jobs.

Pure stdlib, Python 3.9+. Consumed by ``engine.runtime.health`` for staleness
monitoring and by ``engine.tests`` for contract drift checks.
"""

from __future__ import annotations

from dataclasses import dataclass

CORE_MEMORY_STREAMS: tuple[str, ...] = ("dialogue", "note", "writing", "reference")
CAPTURE_SOURCE_KINDS: tuple[str, ...] = ("stream", "snapshot_diff", "batch_import", "summary_pointer")


@dataclass(frozen=True)
class JobContract:
    name: str
    pipeline: str
    task_keys: tuple[str, ...]
    max_age_hours: int | None
    modes: tuple[str, ...]


@dataclass(frozen=True)
class PipelineContract:
    name: str
    cli_module: str
    cli_subcommands: tuple[str, ...]
    skills: tuple[str, ...]
    modes: tuple[str, ...]
    extra_clis: tuple[tuple[str, tuple[str, ...]], ...] = ()


PIPELINES: tuple[PipelineContract, ...] = (
    PipelineContract(
        "store", "engine.state.cli",
        ("index", "search", "query", "sync-hindsight", "recall", "status", "pref", "live-notes"),
        ("skills/secondbrain/SKILL.md",), ("deterministic", "api"),
        extra_clis=(
            ("engine.views.cli", ("build", "timeline", "rollup-milestones")),
            ("engine.assets.cli", (
                "mounts", "register", "list", "search", "resolve",
                "promote", "retire", "pin", "unpin", "check", "gc-plan",
            )),
            ("engine.media.cli", ("resolve", "list", "check")),
        ),
    ),
    PipelineContract(
        "capture", "engine.capture.cli",
        ("list", "run", "tick", "discover"),
        ("skills/secondbrain-memory/SKILL.md",), ("deterministic",),
        extra_clis=(("engine.capture.sync", ("emit", "ingest", "flush")),),
    ),
    PipelineContract(
        "query", "engine.query.cli",
        ("date", "range", "search", "get", "session", "sessions"),
        ("skills/secondbrain-memory/SKILL.md",), ("deterministic",),
        extra_clis=(
            ("engine.recall.cli", ("brief", "recall", "preflight", "trace", "manifest", "index")),
            ("engine.mcp.server", ()),
        ),
    ),
    PipelineContract(
        "cognition", "engine.knowledge.cli",
        (
            "init", "capture", "capture-scan", "extract", "prepare", "apply",
            "remove", "consolidate", "confirm", "supersede", "feedback",
            "unexclude", "pin", "unpin", "list", "brief", "status",
        ),
        ("skills/cognition-extract/SKILL.md",), ("deterministic", "api", "agent-hosted"),
    ),
    PipelineContract(
        "safeguards", "engine.safeguards.cli",
        ("init", "record", "close", "checklist-add", "checklist-remove",
         "audit", "daily-review", "monthly-audit", "promote-scan", "integrity", "status"),
        (), ("deterministic", "api"),
    ),
    PipelineContract(
        "backup", "engine.backup.cli",
        ("run", "snapshot", "sync", "verify", "status"),
        (), ("deterministic",),
    ),
)

PERIODIC_JOBS: tuple[JobContract, ...] = (
    JobContract("capture-scan", "cognition", ("capture-scan",), 36, ("deterministic",)),
    JobContract("daily-digest", "store", ("daily-digest",), 36, ("api",)),
    JobContract("daily-review", "safeguards", ("daily-review",), 36, ("deterministic",)),
    JobContract("promote-scan", "safeguards", ("promote-scan",), 36, ("deterministic",)),
    JobContract("fts-index", "store", ("fts-index",), 36, ("deterministic",)),
    JobContract("upper-index", "store", ("upper-index",), 36, ("deterministic",)),
    JobContract("integrity-check", "safeguards", ("integrity-check",), 36, ("deterministic",)),
    JobContract("backup", "backup", ("backup",), 36, ("deterministic",)),
    JobContract("cognition-extract", "cognition", ("knowledge.extract", "weekly-extract"), 240, ("api", "agent-hosted")),
    JobContract("safeguards-audit", "safeguards", ("safeguards.audit", "monthly-audit"), 960, ("api",)),
    JobContract("rollup-milestones", "store", ("rollup-milestones",), 960, ("deterministic",)),
    JobContract("assets-audit", "store", ("assets-audit",), 960, ("deterministic",)),
    JobContract("media-audit", "store", ("media-audit",), 960, ("deterministic",)),
)
