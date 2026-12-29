"""Fast, strictly read-only dynamic capability manifest for SecondBrain (stdlib only).

Summarizes active 01-memory streams, Layer-02 upper spaces, and local index health
without ever mutating disk or leaking absolute host paths, tokens, or secrets.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from lever_secondbrain.assets import registry as asset_registry
from lever_secondbrain.capture.writer import load_builtin_streams, load_stream_configs
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.runtime.paths import (
    assets_dir,
    cognition_dir,
    knowledge_space_dir,
    leverage_dir,
    live_notes_dir,
    memory_dir,
    principles_dir,
    repo_root_of,
    safeguards_dir,
    state_dir,
)
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path
from lever_secondbrain.runtime.toml_compat import load_toml_file
from lever_secondbrain.safeguards import store as SS
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import live_notes as LN
from lever_secondbrain.state import prefs as P

from . import upper_index as UI


def _safe_capture_adapters(root: Path) -> tuple[list[str], list[str]]:
    """Return (adapters, declared_stream_labels) from .runtime/capture_sources.toml."""
    cfg_path = root / ".runtime" / "capture_sources.toml"
    if not cfg_path.is_file():
        return [], []
    try:
        data = load_toml_file(cfg_path)
    except (OSError, ValueError):
        return [], []
    raw = data.get("source", [])
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return [], []
    adapters: set[str] = set()
    stream_labels: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        adapter = str(item.get("adapter") or "").strip()
        if adapter and "/" not in adapter and "\\" not in adapter:
            adapters.add(adapter)
        stream = str(item.get("stream") or "").strip()
        if stream and "/" not in stream and "\\" not in stream:
            stream_labels.add(stream)
    return sorted(adapters), sorted(stream_labels)


def _collect_streams(root: Path, vault: Path | None) -> dict[str, Any]:
    mdir = memory_dir(root, vault)
    builtin = load_builtin_streams(root)
    configs = load_stream_configs(mdir, root)
    folder_to_key = {str(meta.get("dir") or key): key for key, meta in configs.items()}
    diy_declared = sorted(k for k in configs if k not in builtin)

    actual_dirs: list[str] = []
    if mdir.is_dir() and not mdir.is_symlink():
        for child in sorted(mdir.iterdir()):
            if not child.is_dir() or child.is_symlink() or child.name.startswith("."):
                continue
            if is_protected_path(child, mdir):
                continue
            actual_dirs.append(child.name)

    adapters, capture_streams = _safe_capture_adapters(root)

    active_order: list[str] = []

    def add_active(name: str) -> None:
        if name and name not in active_order:
            active_order.append(name)

    for dirname in actual_dirs:
        add_active(folder_to_key.get(dirname, dirname))
    for diy_key in diy_declared:
        add_active(diy_key)
    for cs in capture_streams:
        add_active(folder_to_key.get(cs, cs))
    if not active_order:
        for k in configs:
            add_active(k)

    return {
        "declared": sorted(configs.keys()),
        "diy_streams": diy_declared,
        "directories": actual_dirs,
        "capture_adapters": adapters,
        "active": active_order,
    }


def _safe_fts_status(root: Path, vault: Path | None) -> dict[str, Any]:
    db = F.db_path(root)
    base: dict[str, Any] = {
        "exists": db.is_file(),
        "entries": 0,
        "files": 0,
        "last_indexed_at": None,
    }
    if not db.is_file():
        return base
    try:
        st = F.status(root, vault)
        return {
            "exists": bool(st.get("exists")),
            "entries": int(st.get("entries") or 0),
            "files": int(st.get("files") or 0),
            "last_indexed_at": st.get("last_indexed_at"),
        }
    except (sqlite3.Error, OSError):
        # Strictly read-only URI fallback when .runtime/state/ is 0555.
        conn: sqlite3.Connection | None = None
        try:
            base_uri = db.resolve().as_uri()
            conn = sqlite3.connect(f"{base_uri}?mode=ro&immutable=1", uri=True, timeout=3.0)
            conn.row_factory = sqlite3.Row
            files_n = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            entries_n = int(conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
            row = conn.execute("SELECT MAX(indexed_at) AS last FROM files").fetchone()
            return {
                "exists": True,
                "entries": entries_n,
                "files": files_n,
                "last_indexed_at": row["last"] if row else None,
            }
        except (sqlite3.Error, OSError):
            return base
        finally:
            if conn is not None:
                conn.close()


def _collect_spaces(root: Path, vault: Path | None) -> dict[str, Any]:
    vault_base = vault.resolve() if vault is not None else (root / "vault").resolve()

    # 1. Principles
    pdir = principles_dir(root, vault)
    principles_files = 0
    for md in UI._iter_safe_md_files(pdir, vault_base):
        if md.name in UI._SKIP_PRINCIPLE_NAMES:
            continue
        raw = UI._safe_read_markdown(md, pdir, vault_base)
        if raw and raw.strip():
            principles_files += 1

    # 2. Cognition (formal active + pinned) & active hypotheses
    cdir = cognition_dir(root, vault)
    cognition_formal = 0
    cognition_pinned = 0
    hypotheses_active = 0
    if cdir.is_dir() and not cdir.is_symlink() and not is_protected_path(cdir, vault_base):
        seen_formal: set[Path] = set()
        for fname in KS.FORMAL_NAMES:
            fdir = cdir / fname
            if not fdir.is_dir() or fdir.is_symlink():
                continue
            for md in UI._iter_safe_md_files(fdir, vault_base):
                resolved = md.resolve()
                if resolved in seen_formal:
                    continue
                seen_formal.add(resolved)
                raw = UI._safe_read_markdown(md, fdir, vault_base)
                if not raw or not raw.strip():
                    continue
                raw_meta, _ = KS.parse_page(raw)
                meta = KS.normalize_page_meta(raw_meta)
                if meta["authority"] == "superseded":
                    continue
                cognition_formal += 1
                if meta["pinned"]:
                    cognition_pinned += 1

        use_lang = KS.detect_lang(cdir)
        pool = KS.incubator_path(cdir, use_lang)
        if pool.is_file():
            raw_pool = UI._safe_read_markdown(pool, cdir, vault_base)
            if raw_pool:
                _, items = KS.parse_items(raw_pool)
                if items:
                    hypotheses_active = sum(
                        1
                        for it in items
                        if str(it.get("body") or "").strip() and not has_stop_marker(str(it.get("body") or ""))
                    )
                else:
                    hypotheses_active = sum(
                        1
                        for ln in raw_pool.splitlines()
                        if ln.strip().startswith(("- ", "* ")) and not has_stop_marker(ln)
                    )

    # 3. Live preferences
    prefs_active = 0
    try:
        pref_rep = P.list_prefs(include_all=False, repo_root=root, vault=vault)
        prefs_active = int(pref_rep.get("count") or 0)
    except Exception:
        prefs_active = 0

    # 4. External assets (active only: working / evergreen)
    assets_active = 0
    assets_pinned = 0
    adir = assets_dir(root, vault)
    reg_path = asset_registry.registry_path(root, vault)
    if reg_path.is_file() and UI._safe_read_markdown(reg_path, adir, vault_base) is not None:
        try:
            areg = asset_registry.list_assets(include_retired=False, repo_root=root, vault=vault)
            for item in areg.get("assets") or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("status") or "").lower() not in ("working", "evergreen"):
                    continue
                assets_active += 1
                if item.get("pinned"):
                    assets_pinned += 1
        except Exception:
            pass

    # 5. Safeguards checklist items
    safeguards_checks = 0
    sdir = safeguards_dir(root, vault)
    if sdir.is_dir() and not sdir.is_symlink() and not is_protected_path(sdir, vault_base):
        slang = SS.detect_lang(sdir)
        chk = SS.checklist_path(sdir, slang)
        if chk.is_file():
            raw_chk = UI._safe_read_markdown(chk, sdir, vault_base)
            if raw_chk:
                blocks = SS._blocks(raw_chk, SS.CHECK_START)
                safeguards_checks += sum(1 for b in blocks if not has_stop_marker(b["text"]))
                outside = UI._lines_outside_sb_blocks(raw_chk, SS.CHECK_START)
                safeguards_checks += sum(
                    1
                    for ln in outside
                    if ln.strip().startswith(("- ", "* "))
                    and not ln.strip().startswith(("- [x]", "- [X]"))
                    and not has_stop_marker(ln)
                )

    # 6. Domain knowledge (list non-empty domain folders with counts)
    kspace = knowledge_space_dir(root, vault)
    knowledge_domains: dict[str, int] = {}
    if kspace.is_dir() and not kspace.is_symlink() and not is_protected_path(kspace, vault_base):
        for md in UI._iter_safe_md_files(kspace, vault_base):
            if md.name in UI._SKIP_KNOWLEDGE_NAMES or md.name.startswith("_"):
                continue
            raw = UI._safe_read_markdown(md, kspace, vault_base)
            if not raw or not raw.strip():
                continue
            rel_parts = md.relative_to(kspace).parts
            dom = rel_parts[0] if len(rel_parts) >= 2 else "_root"
            knowledge_domains[dom] = knowledge_domains.get(dom, 0) + 1
    knowledge_domains = dict(sorted(knowledge_domains.items()))

    # 7. Timeline / state views existence
    st_dir = state_dir(root, vault)
    timeline_exists = False
    if st_dir.is_dir() and not st_dir.is_symlink() and not is_protected_path(st_dir, vault_base):
        for fn in UI._STATE_TIMELINE_FILES:
            p = st_dir / fn
            if p.is_file() and UI._safe_read_markdown(p, st_dir, vault_base):
                timeline_exists = True
                break
        if not timeline_exists:
            for tname in UI._TIMELINE_DIR_NAMES:
                tdir = st_dir / tname
                if tdir.is_dir() and not tdir.is_symlink() and not is_protected_path(tdir, vault_base):
                    if any(ch.is_file() and ch.suffix == ".md" for ch in tdir.iterdir()):
                        timeline_exists = True
                        break

    # 8. Leverage files
    ldir = leverage_dir(root, vault)
    leverage_files = 0
    for md in UI._iter_safe_md_files(ldir, vault_base):
        raw = UI._safe_read_markdown(md, ldir, vault_base)
        if raw and raw.strip():
            leverage_files += 1

    # 9. Active live notes (excluding _archived/, protected paths, and ai-stop)
    lndir = live_notes_dir(root, vault)
    live_notes_active = 0
    if lndir.is_dir() and not lndir.is_symlink() and not is_protected_path(lndir, vault_base):
        for child in sorted(lndir.iterdir()):
            if child.name.startswith((".", "_")) or child.is_symlink() or not child.is_file() or child.suffix != ".md":
                continue
            raw = UI._safe_read_markdown(child, lndir, vault_base)
            if not raw or not raw.strip():
                continue
            meta, body = LN.parse_live_note_text(raw)
            if (meta.get("status") or "active").strip().lower() == "archived":
                continue
            if LN._note_is_blocked(meta.get("folder") or "", meta.get("title") or "", body):
                continue
            live_notes_active += 1

    return {
        "principles_files": principles_files,
        "cognition_formal": cognition_formal,
        "cognition_pinned": cognition_pinned,
        "hypotheses_active": hypotheses_active,
        "prefs_active": prefs_active,
        "assets_active": assets_active,
        "assets_pinned": assets_pinned,
        "safeguards_checks": safeguards_checks,
        "knowledge_domains": knowledge_domains,
        "timeline_exists": timeline_exists,
        "leverage_files": leverage_files,
        "live_notes_active": live_notes_active,
    }


def _format_one_liner(streams: dict[str, Any], spaces: dict[str, Any]) -> str:
    stream_part = ",".join(streams.get("active") or []) or "none"
    cog = f"{spaces['cognition_formal']}(pinned={spaces['cognition_pinned']})"
    assets = (
        f"{spaces['assets_active']}(pinned={spaces['assets_pinned']})"
        if spaces["assets_pinned"]
        else str(spaces["assets_active"])
    )
    kdoms = spaces.get("knowledge_domains") or {}
    if kdoms:
        knowledge_part = ",".join(f"{k}:{v}" for k, v in kdoms.items())
    else:
        knowledge_part = "0"
    safeguards_part = f"active({spaces['safeguards_checks']})" if spaces["safeguards_checks"] > 0 else "0"
    bits = [
        f"principles={spaces['principles_files']}",
        f"cognition={cog}",
        f"hyps={spaces['hypotheses_active']}",
        f"prefs={spaces['prefs_active']}",
        f"assets={assets}",
        f"safeguards={safeguards_part}",
        f"knowledge={knowledge_part}",
    ]
    if spaces["timeline_exists"]:
        bits.append("timeline=yes")
    if spaces["leverage_files"] > 0:
        bits.append(f"leverage={spaces['leverage_files']}")
    if spaces.get("live_notes_active", 0) > 0:
        bits.append(f"live_notes={spaces['live_notes_active']}")
    return f"streams: {stream_part} | L2: " + ", ".join(bits)


def build_manifest(
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    """Build a purely read-only capability manifest of the SecondBrain checkout."""
    root = repo_root_of(repo_root)
    streams = _collect_streams(root, vault)
    spaces = _collect_spaces(root, vault)
    fts_stat = _safe_fts_status(root, vault)
    upper_raw = UI.status(root, vault)
    upper_stat = {
        "exists": bool(upper_raw.get("exists")),
        "doc_count": int(upper_raw.get("doc_count") or 0),
        "indexed_at": upper_raw.get("indexed_at"),
    }
    return {
        "streams": streams,
        "spaces": spaces,
        "indexes": {
            "fts5": fts_stat,
            "upper_fts": upper_stat,
        },
        "one_liner": _format_one_liner(streams, spaces),
    }
