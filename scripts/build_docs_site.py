#!/usr/bin/env python3
"""Assemble a bilingual MkDocs Material build tree for GitHub Pages (stdlib only).

Keeps core lever_secondbrain/ and pyproject.toml 100% zero-dependency: MkDocs Material is
installed exclusively inside the ephemeral GitHub Actions Pages build runner.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import shutil
import sys
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lever_secondbrain import __version__
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

DEFAULT_SITE_URL = "https://lever-lab.github.io/secondbrain/"
DEFAULT_REPO_URL = "https://github.com/lever-lab/secondbrain"
SITE_DESCRIPTION = (
    "Local-first Markdown shared memory & digital asset MCP server for "
    "Claude Code, Cursor & Codex (lever-secondbrain). Pure Python stdlib, 0 deps, 0 API keys."
)

_EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "data:", "media://", "asset://")
_REF_LINK_RE = re.compile(r"^([ \t]{0,3}\[[^\]]+\]:[ \t]*)(\S+)(.*)$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _rewrite_inline_links_in_line(
    line: str,
    orig_rel: str,
    staged_map: dict[str, str],
    repo_root: Path,
    repo_url: str,
    site_url_map: dict[str, str] | None = None,
) -> str:
    """Rewrite Markdown `](target)` destinations outside inline code spans."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            ticks = line[i:j]
            close = line.find(ticks, j)
            if close == -1:
                out.append(line[i:])
                break
            out.append(line[i : close + len(ticks)])
            i = close + len(ticks)
            continue

        if ch == "]" and i + 1 < n and line[i + 1] == "(":
            # Parse destination up to matching `)` (handling one level of parens or optional title).
            j = i + 2
            depth = 1
            while j < n and depth > 0:
                if line[j] == "(":
                    depth += 1
                elif line[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth == 0:
                inside = line[i + 2 : j]
                m_dest = re.match(r"^(\s*)(<[^>]+>|\S+)(.*)$", inside)
                if m_dest:
                    lead, raw_dest, tail = m_dest.group(1), m_dest.group(2), m_dest.group(3)
                    new_dest = _rewrite_target(raw_dest, orig_rel, staged_map, repo_root, repo_url, site_url_map)
                    out.append(f"]({lead}{new_dest}{tail})")
                    i = j + 1
                    continue

        out.append(ch)
        i += 1
    return "".join(out)


def _collect_markdown_files(repo_root: Path) -> list[str]:
    """Return sorted repo-relative POSIX paths of all staged Markdown docs."""
    candidates: list[str] = []
    for name in ("README.md", "README.zh-CN.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md"):
        if (repo_root / name).is_file():
            candidates.append(name)

    for sub in ("docs", "docs/zh-CN", "docs/archive", "docs/archive/zh-CN"):
        sub_dir = repo_root / sub
        if not sub_dir.is_dir():
            continue
        for path in sorted(sub_dir.iterdir()):
            if path.is_file() and path.suffix.lower() == ".md":
                candidates.append(path.relative_to(repo_root).as_posix())
    return candidates


def _staged_rel_path(orig_rel: str) -> str:
    if orig_rel == "README.md":
        return "index.md"
    return orig_rel


def _rewrite_target(
    raw_target: str,
    orig_rel: str,
    staged_map: dict[str, str],
    repo_root: Path,
    repo_url: str,
    site_url_map: dict[str, str] | None = None,
) -> str:
    target = raw_target.strip()
    if not target:
        return raw_target
    if target.startswith("<") and target.endswith(">"):
        inner = target[1:-1]
        rewritten = _rewrite_target(inner, orig_rel, staged_map, repo_root, repo_url, site_url_map)
        return f"<{rewritten}>"
    if site_url_map and target.startswith(("http://", "https://")):
        base_url, frag_suffix = (target.split("#", 1)[0], "#" + target.split("#", 1)[1]) if "#" in target else (target, "")
        norm_url = base_url.rstrip("/") + "/"
        dest = site_url_map.get(norm_url)
        if dest and dest != "index.md":
            cur_staged_dir = posixpath.dirname(staged_map[orig_rel])
            rel = posixpath.relpath(dest, cur_staged_dir or ".")
            return f"{rel}{frag_suffix}"
    if target.startswith("#") or target.startswith(_EXTERNAL_SCHEMES):
        return raw_target

    if "#" in target:
        path_part, frag = target.split("#", 1)
        frag_suffix = "#" + frag
    else:
        path_part, frag_suffix = target, ""

    if not path_part:
        return raw_target

    orig_dir = posixpath.dirname(orig_rel)
    resolved = posixpath.normpath(posixpath.join(orig_dir, path_part)) if orig_dir else posixpath.normpath(path_part)
    if resolved.startswith(".."):
        return raw_target

    cur_staged_dir = posixpath.dirname(staged_map[orig_rel])

    if resolved in staged_map:
        dest = staged_map[resolved]
        rel = posixpath.relpath(dest, cur_staged_dir or ".")
        return f"{rel}{frag_suffix}"

    fs_target = repo_root / resolved
    if fs_target.exists():
        kind = "tree" if fs_target.is_dir() else "blob"
        return f"{repo_url.rstrip('/')}/{kind}/main/{resolved}{frag_suffix}"

    return raw_target


def rewrite_markdown_links(
    text: str,
    orig_rel: str,
    staged_map: dict[str, str],
    repo_root: Path,
    repo_url: str,
    site_url: str = DEFAULT_SITE_URL,
) -> str:
    """Rewrite Markdown links while leaving fenced and inline code untouched."""
    clean_site_url = site_url.rstrip("/") + "/"
    site_url_map: dict[str, str] = {
        _staged_page_url(clean_site_url, dest).rstrip("/") + "/": dest
        for dest in staged_map.values()
    }
    if clean_site_url != DEFAULT_SITE_URL:
        for dest in staged_map.values():
            site_url_map[_staged_page_url(DEFAULT_SITE_URL, dest).rstrip("/") + "/"] = dest

    out_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            token = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = token[0]
                fence_len = len(token)
            elif token[0] == fence_char and len(token) >= fence_len and stripped.strip() == token:
                in_fence = False
                fence_char = ""
                fence_len = 0
            out_lines.append(line)
            continue

        if in_fence:
            out_lines.append(line)
            continue

        ref_match = _REF_LINK_RE.match(stripped)
        if ref_match:
            new_url = _rewrite_target(ref_match.group(2), orig_rel, staged_map, repo_root, repo_url, site_url_map)
            eol = line[len(stripped):]
            out_lines.append(f"{ref_match.group(1)}{new_url}{ref_match.group(3)}{eol}")
            continue

        out_lines.append(_rewrite_inline_links_in_line(line, orig_rel, staged_map, repo_root, repo_url, site_url_map))

    return "".join(out_lines)


def _staged_page_url(clean_site_url: str, dest_rel: str) -> str:
    """Compute MkDocs directory-style canonical URL for a staged Markdown file."""
    if dest_rel in ("index.md", "README.md"):
        return clean_site_url
    if dest_rel.endswith("/README.md") or dest_rel.endswith("/index.md"):
        prefix = dest_rel.rsplit("/", 1)[0]
        return f"{clean_site_url}{prefix}/"
    if dest_rel.endswith(".md"):
        return f"{clean_site_url}{dest_rel[:-3]}/"
    return f"{clean_site_url}{dest_rel}"


def _build_hreflang_pairs(clean_site_url: str, staged_values: set[str]) -> dict[str, dict[str, str]]:
    """Build src_uri -> {en, zh} canonical URL pairs for all bilingual pages."""
    pairs: dict[str, dict[str, str]] = {}

    def register(en_rel: str, zh_rel: str) -> None:
        if en_rel in staged_values and zh_rel in staged_values:
            pair = {
                "en": _staged_page_url(clean_site_url, en_rel),
                "zh": _staged_page_url(clean_site_url, zh_rel),
            }
            pairs[en_rel] = pair
            pairs[zh_rel] = pair

    register("index.md", "README.zh-CN.md")
    for rel in sorted(staged_values):
        if rel.startswith("docs/archive/") and not rel.startswith("docs/archive/zh-CN/"):
            name = rel[len("docs/archive/"):]
            register(rel, f"docs/archive/zh-CN/{name}")
        elif rel.startswith("docs/") and not rel.startswith("docs/zh-CN/") and "/" not in rel[len("docs/"):]:
            name = rel[len("docs/"):]
            register(rel, f"docs/zh-CN/{name}")
    return pairs


def _render_main_override(
    site_url: str,
    repo_url: str,
    staged_values: set[str],
    google_verification: str = "",
    bing_verification: str = "",
) -> str:
    clean_site_url = site_url.rstrip("/") + "/"
    og_image = f"{clean_site_url}assets/social-preview.jpg"
    hreflang_pairs = _build_hreflang_pairs(clean_site_url, staged_values)
    hreflang_json = json.dumps(hreflang_pairs, ensure_ascii=False, sort_keys=True)
    json_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "SoftwareApplication",
            "name": "SecondBrain",
            "applicationCategory": "DeveloperApplication",
            "operatingSystem": "macOS, Linux, Windows",
            "programmingLanguage": "Python",
            "softwareVersion": __version__,
            "license": "https://www.gnu.org/licenses/agpl-3.0.en.html",
            "url": clean_site_url,
            "codeRepository": repo_url.rstrip("/"),
            "description": SITE_DESCRIPTION,
            "author": {
                "@type": "Organization",
                "name": "Lever Lab",
                "url": "https://github.com/lever-lab",
            },
            "image": og_image,
        },
        ensure_ascii=False,
        indent=2,
    )

    extra_verify_lines: list[str] = []
    if google_verification.strip():
        extra_verify_lines.append(
            f'  <meta name="google-site-verification" content="{html.escape(google_verification.strip(), quote=True)}">'
        )
    if bing_verification.strip():
        extra_verify_lines.append(
            f'  <meta name="msvalidate.01" content="{html.escape(bing_verification.strip(), quote=True)}">'
        )
    verify_block = ("\n" + "\n".join(extra_verify_lines)) if extra_verify_lines else ""

    return (
        '{% extends "base.html" %}\n\n'
        "{% block extrahead %}\n"
        "  {{ super() }}\n"
        f"  {{% set hreflang_pairs = {hreflang_json} %}}\n"
        "  {% if page and page.file and page.file.src_uri in hreflang_pairs %}\n"
        "    {% set _hl = hreflang_pairs[page.file.src_uri] %}\n"
        '    <link rel="alternate" hreflang="en" href="{{ _hl.en }}">\n'
        '    <link rel="alternate" hreflang="zh-Hans" href="{{ _hl.zh }}">\n'
        '    <link rel="alternate" hreflang="x-default" href="{{ _hl.en }}">\n'
        "  {% endif %}"
        f"{verify_block}\n"
        '  <meta property="og:type" content="website">\n'
        '  <meta property="og:site_name" content="SecondBrain">\n'
        '  <meta property="og:title" content="{% if page and page.title %}{{ page.title }} · SecondBrain{% else %}SecondBrain — Personal Memory & Digital Asset Kernel{% endif %}">\n'
        f'  <meta property="og:description" content="{html.escape(SITE_DESCRIPTION, quote=True)}">\n'
        '  <meta property="og:url" content="{{ page.canonical_url or config.site_url }}">\n'
        f'  <meta property="og:image" content="{og_image}">\n'
        '  <meta property="og:image:width" content="1280">\n'
        '  <meta property="og:image:height" content="640">\n'
        '  <meta name="twitter:card" content="summary_large_image">\n'
        '  <meta name="twitter:title" content="{% if page and page.title %}{{ page.title }} · SecondBrain{% else %}SecondBrain — Personal Memory & Digital Asset Kernel{% endif %}">\n'
        f'  <meta name="twitter:description" content="{html.escape(SITE_DESCRIPTION, quote=True)}">\n'
        f'  <meta name="twitter:image" content="{og_image}">\n'
        '  <script type="application/ld+json">\n'
        f"{json_ld}\n"
        "  </script>\n"
        "{% endblock %}\n"
    )


def _nav_entry(label: str, rel: str, staged_values: set[str]) -> str | None:
    if rel in staged_values:
        return f"      - {json.dumps(label, ensure_ascii=False)}: {rel}"
    return None


def _render_mkdocs_yml(
    site_url: str,
    repo_url: str,
    staged_values: set[str],
) -> str:
    clean_site_url = site_url.rstrip("/") + "/"
    clean_repo_url = repo_url.rstrip("/")

    sections: list[tuple[str, list[tuple[str, str]]]] = [
        (
            "Home",
            [
                ("Overview", "index.md"),
                ("Documentation Hub", "docs/README.md"),
                ("Public Roadmap", "docs/ROADMAP.md"),
                ("Changelog", "CHANGELOG.md"),
            ],
        ),
        (
            "Get Started",
            [
                ("Use Cases & Playbooks", "docs/USE_CASES.md"),
                ("Comparisons (vs mem0 / Obsidian)", "docs/COMPARISONS.md"),
                ("AI-Assisted Onboarding", "docs/AGENT_ONBOARDING.md"),
                ("User Manual & Playbook", "docs/USER_MANUAL.md"),
                ("Deployment & Remote MCP", "docs/DEPLOYMENT.md"),
                ("Adapter & DIY Guide", "docs/ADAPTER_AND_DIY_GUIDE.md"),
            ],
        ),
        (
            "Architecture & Specs",
            [
                ("Architecture Blueprint", "docs/ARCHITECTURE_REDESIGN_DRAFT.md"),
                ("Evolution & 13 ADRs", "docs/EVOLUTION_AND_ADR.md"),
                ("Core Interface Map", "docs/INTERFACES.md"),
                ("Governance & Dual Channels", "docs/GOVERNANCE_AND_CHANNELS.md"),
                ("Capture Design", "docs/CAPTURE_DESIGN.md"),
                ("Retrieval Design", "docs/RETRIEVAL_DESIGN.md"),
                ("Encrypted Backup", "docs/BACKUP_DESIGN.md"),
                ("External Media Contract", "docs/MEDIA_DESIGN.md"),
                ("External Model Config", "docs/MODEL_CONFIG.md"),
                ("Agent Access Design", "docs/AGENT_ACCESS.md"),
                ("References & Lineage", "docs/REFERENCES.md"),
                ("Control Plane (Deferred)", "docs/CONTROL_PLANE_DESIGN.md"),
            ],
        ),
        (
            "Security & Governance",
            [
                ("Hardening & Lifecycle GC", "docs/HARDENING.md"),
                ("Security & Privacy Model", "SECURITY.md"),
                ("Contributing & Microkernel Policy", "CONTRIBUTING.md"),
                ("Archive: Stage 2 Views", "docs/archive/VIEWS_DESIGN.md"),
                ("Archive: Stage 3 Knowledge", "docs/archive/KNOWLEDGE_DESIGN.md"),
                ("Archive: Stage 4 Safeguards", "docs/archive/SAFEGUARDS_DESIGN.md"),
            ],
        ),
        (
            "简体中文",
            [
                ("项目总览", "README.zh-CN.md"),
                ("文档中心", "docs/zh-CN/README.md"),
                ("高频使用场景", "docs/zh-CN/USE_CASES.md"),
                ("横向方案对比", "docs/zh-CN/COMPARISONS.md"),
                ("AI 一句话装机", "docs/zh-CN/AGENT_ONBOARDING.md"),
                ("用户手册与进阶玩法", "docs/zh-CN/USER_MANUAL.md"),
                ("部署与多机中继", "docs/zh-CN/DEPLOYMENT.md"),
                ("格式规范与 DIY 指南", "docs/zh-CN/ADAPTER_AND_DIY_GUIDE.md"),
                ("公开工程路线图", "docs/zh-CN/ROADMAP.md"),
                ("顶层架构蓝图", "docs/zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md"),
                ("演进脉络与 13 项 ADR", "docs/zh-CN/EVOLUTION_AND_ADR.md"),
                ("核心接口总表", "docs/zh-CN/INTERFACES.md"),
                ("安全封存与清理治理", "docs/zh-CN/HARDENING.md"),
                ("治理与快慢双通道", "docs/zh-CN/GOVERNANCE_AND_CHANNELS.md"),
                ("采集与存储设计", "docs/zh-CN/CAPTURE_DESIGN.md"),
                ("检索层与统一读面", "docs/zh-CN/RETRIEVAL_DESIGN.md"),
                ("加密冷备与验真", "docs/zh-CN/BACKUP_DESIGN.md"),
                ("外挂多媒体契约", "docs/zh-CN/MEDIA_DESIGN.md"),
                ("外置模型配置", "docs/zh-CN/MODEL_CONFIG.md"),
                ("Agent 接入设计", "docs/zh-CN/AGENT_ACCESS.md"),
                ("参考借鉴与溯源", "docs/zh-CN/REFERENCES.md"),
                ("控制面与控制台（暂缓）", "docs/zh-CN/CONTROL_PLANE_DESIGN.md"),
                ("归档：视图层设计", "docs/archive/zh-CN/VIEWS_DESIGN.md"),
                ("归档：认知与知识层设计", "docs/archive/zh-CN/KNOWLEDGE_DESIGN.md"),
                ("归档：防呆与复盘层设计", "docs/archive/zh-CN/SAFEGUARDS_DESIGN.md"),
            ],
        ),
    ]

    nav_lines: list[str] = ["nav:"]
    for sec_title, items in sections:
        rendered_items = [
            entry for label, rel in items if (entry := _nav_entry(label, rel, staged_values)) is not None
        ]
        if rendered_items:
            nav_lines.append(f"  - {json.dumps(sec_title, ensure_ascii=False)}:")
            nav_lines.extend(rendered_items)

    nav_yaml = "\n".join(nav_lines)

    return f"""site_name: SecondBrain
site_url: {clean_site_url}
site_description: {json.dumps(SITE_DESCRIPTION, ensure_ascii=False)}
site_author: Lever Lab
repo_url: {clean_repo_url}
repo_name: lever-lab/secondbrain
docs_dir: docs_src
site_dir: site

theme:
  name: material
  custom_dir: overrides
  language: en
  font: false
  palette:
    - media: "(prefers-color-scheme: dark)"
      scheme: slate
      primary: black
      accent: teal
      toggle:
        icon: material/brightness-4
        name: Switch to light mode
    - media: "(prefers-color-scheme: light)"
      scheme: default
      primary: indigo
      accent: teal
      toggle:
        icon: material/brightness-7
        name: Switch to dark mode
  features:
    - navigation.tabs
    - navigation.sections
    - navigation.top
    - navigation.indexes
    - search.suggest
    - search.highlight
    - content.code.copy

plugins:
  - search:
      lang:
        - en
        - zh

markdown_extensions:
  - tables
  - admonition
  - pymdownx.details
  - pymdownx.superfences:
      custom_fences:
        - name: mermaid
          class: mermaid
          format: !!python/name:pymdownx.superfences.fence_code_format
  - toc:
      permalink: true

extra:
  social:
    - icon: fontawesome/brands/github
      link: {clean_repo_url}

{nav_yaml}
"""


def _build_well_known_payloads(clean_site_url: str, repo_url: str) -> dict[str, dict[str, object]]:
    """Build standard AI Catalog v0.9 and MCP Server Card JSON documents."""
    clean_repo_url = repo_url.rstrip("/")
    card_url = f"{clean_site_url}mcp-server-card.json"
    server_card: dict[str, object] = {
        "name": "io.github.lever-lab/secondbrain",
        "displayName": "SecondBrain",
        "version": __version__,
        "description": SITE_DESCRIPTION,
        "documentationUrl": clean_site_url,
        "repository": {
            "url": clean_repo_url,
            "source": "github",
        },
        "packages": [
            {
                "registryType": "pypi",
                "identifier": "lever-secondbrain",
                "version": __version__,
                "transport": {"type": "stdio"},
            }
        ],
        "tools": [
            {"name": "sb_brief", "description": "Read-only compact orientation brief (preferences, pinned context, capabilities)."},
            {"name": "sb_recall", "description": "Read-only partitioned multi-layer retrieval across principles, spaces, and memory."},
            {"name": "sb_preflight", "description": "Read-only pre-action guardrail check against safeguards, reviews, and principles."},
            {"name": "sb_trace", "description": "Read-only verbatim traceback by session, range, date, daily, coordinate, or timeline."},
            {"name": "sb_capture", "description": "Controlled fast-channel capture for explicit user thoughts or live preferences."},
        ],
    }
    ai_catalog: dict[str, object] = {
        "specVersion": "0.9",
        "host": {
            "displayName": "Lever Lab — SecondBrain",
            "identifier": "did:web:lever-lab.github.io:secondbrain",
            "documentationUrl": clean_site_url,
        },
        "entries": [
            {
                "identifier": "urn:air:lever-lab.github.io:secondbrain:mcp",
                "displayName": "SecondBrain (lever-secondbrain)",
                "version": __version__,
                "type": "application/mcp-server-card+json",
                "description": SITE_DESCRIPTION,
                "tags": [
                    "mcp",
                    "mcp-server",
                    "second-brain",
                    "ai-memory",
                    "agent-memory",
                    "shared-memory",
                    "claude-code",
                    "cursor",
                    "codex",
                    "obsidian-compatible",
                    "local-first",
                    "markdown",
                    "sqlite-fts5",
                    "python",
                    "zero-dependencies",
                ],
                "url": card_url,
                "extensions": {
                    "io.modelcontextprotocol.registry": {
                        "name": "io.github.lever-lab/secondbrain",
                        "pypi": "lever-secondbrain",
                        "repository": clean_repo_url,
                    }
                },
            }
        ],
    }
    return {
        "ai-catalog.json": ai_catalog,
        "mcp-server-card.json": server_card,
    }


def build_docs_site(
    repo_root: Path,
    out_dir: Path,
    *,
    site_url: str = DEFAULT_SITE_URL,
    repo_url: str = DEFAULT_REPO_URL,
    google_verification: str = "",
    bing_verification: str = "",
) -> dict[str, object]:
    """Assemble staged docs_src/, overrides/main.html, and mkdocs.yml into out_dir."""
    repo_root = repo_root.resolve()
    out_dir = out_dir.resolve()
    docs_src = out_dir / "docs_src"
    overrides_dir = out_dir / "overrides"

    if out_dir.exists():
        shutil.rmtree(out_dir)
    docs_src.mkdir(parents=True, exist_ok=True)
    overrides_dir.mkdir(parents=True, exist_ok=True)

    md_files = _collect_markdown_files(repo_root)
    staged_map = {orig: _staged_rel_path(orig) for orig in md_files}
    staged_values = set(staged_map.values())

    for orig_rel, dest_rel in staged_map.items():
        raw = (repo_root / orig_rel).read_text(encoding="utf-8")
        rewritten = rewrite_markdown_links(raw, orig_rel, staged_map, repo_root, repo_url, site_url=site_url)
        dest_path = docs_src / dest_rel
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_text(rewritten, encoding="utf-8")

    # Copy llms.txt to site root for AI agent discovery.
    llms_src = repo_root / "llms.txt"
    llms_copied = False
    if llms_src.is_file():
        llms_text = llms_src.read_text(encoding="utf-8")
        clean_site_url = site_url.rstrip("/") + "/"
        if clean_site_url not in llms_text:
            llms_text = llms_text.rstrip() + f"\n\n## Documentation Site\n\n- {clean_site_url}\n- Sitemap: {clean_site_url}sitemap.xml\n"
        (docs_src / "llms.txt").write_text(llms_text, encoding="utf-8")
        llms_copied = True

    # Write robots.txt pointing crawlers to MkDocs-generated sitemap.xml.
    clean_site_url = site_url.rstrip("/") + "/"
    (docs_src / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {clean_site_url}sitemap.xml\n",
        encoding="utf-8",
    )

    # Write standard AI Catalog v0.9 & MCP Server Card payloads to docs_src/ root
    # (served at <site_url>ai-catalog.json so GitHub Pages upload-pages-artifact never strips dotdirs).
    well_known_files: list[str] = []
    for fname, payload in _build_well_known_payloads(clean_site_url, repo_url).items():
        (docs_src / fname).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        well_known_files.append(fname)

    # Copy static assets (e.g., social-preview.jpg) if present.
    assets_src = repo_root / "docs" / "assets"
    assets_copied: list[str] = []
    if assets_src.is_dir():
        assets_dst = docs_src / "assets"
        assets_dst.mkdir(parents=True, exist_ok=True)
        for asset in sorted(assets_src.iterdir()):
            if asset.is_file():
                shutil.copy2(asset, assets_dst / asset.name)
                assets_copied.append(asset.name)

    (overrides_dir / "main.html").write_text(
        _render_main_override(
            site_url=site_url,
            repo_url=repo_url,
            staged_values=staged_values,
            google_verification=google_verification,
            bing_verification=bing_verification,
        ),
        encoding="utf-8",
    )
    (out_dir / "mkdocs.yml").write_text(
        _render_mkdocs_yml(
            site_url=site_url,
            repo_url=repo_url,
            staged_values=staged_values,
        ),
        encoding="utf-8",
    )

    return {
        "ok": True,
        "out_dir": str(out_dir),
        "pages_staged": len(staged_map),
        "llms_txt": llms_copied,
        "assets": assets_copied,
        "well_known": well_known_files,
        "site_url": clean_site_url,
    }


def main(argv: Iterable[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Build MkDocs Material staging tree for SecondBrain docs.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output staging directory")
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL, help="Published site URL")
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL, help="GitHub repository URL")
    parser.add_argument(
        "--google-verification",
        default=os.environ.get("GOOGLE_SITE_VERIFICATION", ""),
        help="Optional Google Search Console verification token",
    )
    parser.add_argument(
        "--bing-verification",
        default=os.environ.get("BING_SITE_VERIFICATION", ""),
        help="Optional Bing Webmaster verification token",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(list(argv) if argv is not None else None)

    summary = build_docs_site(
        repo_root=args.repo_root,
        out_dir=args.out_dir,
        site_url=args.site_url,
        repo_url=args.repo_url,
        google_verification=args.google_verification,
        bing_verification=args.bing_verification,
    )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"Staged {summary['pages_staged']} docs pages in {summary['out_dir']} -> {summary['site_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
