#!/usr/bin/env python3
"""Keep the publishable framework free of personal content and runtime state."""

from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKERS_FILE = ROOT / ".runtime" / "personal-markers.txt"

REQUIRED = [
    "lever_secondbrain/paths.toml",
    "lever_secondbrain/runtime/README.md",
    "lever_secondbrain/tests/check_boundaries.py",
    "templates/vault/00-principles/00-personal-principles.md",
    "templates/vault/00-principles/00-agent-rules.md",
    "templates/vault/00-principles/sub-principles/INDEX.md",
    "templates/vault/01-memory/writings/.gitkeep",
    "templates/vault/01-memory/references/.gitkeep",
    "templates/vault/02-spaces/cognition/formal/.gitkeep",
    "templates/vault/02-spaces/cognition/hypothesis-pool.md",
    "templates/vault/02-spaces/cognition/extraction-feedback.md",
    "templates/vault/02-spaces/safeguards/review-ledger.md",
    "templates/vault/02-spaces/safeguards/safeguard-checklist.md",
    "templates/vault/02-spaces/state/hot-memory.md",
    "templates/vault/02-spaces/state/event-index.md",
    "templates/vault/evolution-log.md",
    "lever_secondbrain/query/reader.py",
    "lever_secondbrain/query/cli.py",
    "lever_secondbrain/capture/adapters/base.py",
    "skills/secondbrain/SKILL.md",
    "skills/secondbrain-memory/SKILL.md",
    "skills/cognition-extract/SKILL.md",
    "skills/spec-handoff/SKILL.md",
    "README.md",
]

CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")
_ZH_LABEL = "\u7b80\u4f53\u4e2d\u6587"
_MD_LINK_TOKEN_RE = re.compile(r"`[^`]*`|!?\[([^\]]*)\]\(([^)]+)\)")
_MD_REF_LINK_RE = re.compile(r"(?m)^[ \t]{0,3}\[([^\]]+)\]:[ \t]*(\S+)")


def tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True, encoding="utf-8", errors="replace")
    return [line for line in out.splitlines() if line]


def load_markers(root: Path = ROOT) -> list[str]:
    markers_file = root / ".runtime" / "personal-markers.txt"
    if not markers_file.is_file():
        return []
    return [
        line.strip()
        for line in markers_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


# ---------------------------------------------------------------- quota linter
# Non-blocking static scan for arbitrary numeric quotas (counts/lines/days/expiry).
# Warnings never change the exit code. A line (or the line immediately before it)
# carrying an inline `quota-ok: <physical basis>` comment is treated as a
# physically justified limit and skipped.

QUOTA_DIRS = ("docs", "skills", "lever_secondbrain", "templates")
QUOTA_EXTENSIONS = {".md", ".py", ".toml", ".sh", ".plist", ".txt", ".json", ".yaml", ".yml"}
_CN_UNIT = r"(?:条|个|行|天|日|周|个月|月|年|次|项|字|词|分钟|小时|秒|份|页)"
_EN_UNIT = r"(?:items?|entries|lines?|days?|weeks?|months?|years?|characters?|chars?|words?|pages?|files?|results?|findings?|times?)"
QUOTA_PATTERNS = [
    re.compile(r"(?:最多|至多|不超过|不多于|至少|最少|仅限|限制为?)\s*\d+\s*(?:[~～\-—–至到]\s*\d+\s*)?" + _CN_UNIT),
    re.compile(r"\d+\s*[~～\-—–至到]\s*\d+\s*" + _CN_UNIT),
    re.compile(r"\d+\s*(?:个)?(?:天|日|周|个月|月|年)\s*(?:内)?\s*(?:过期|失效|到期|自动(?:删除|归档|丢弃|过期)|expire|expiry|ttl)", re.I),
    re.compile(r"(?:固定|默认|统一)?\s*\d+\s*(?:天|日|周|个月|月|年)\s*(?:有效期|时效|过期|TTL|expiry)", re.I),
    re.compile(r"\d+\s*" + _CN_UNIT + r"\s*(?:以内|以下|上限|封顶|为限)"),
    re.compile(r"(?i)\b(?:at most|no more than|max(?:imum)?(?:\s+of)?|up to|limit(?:ed)? to)\s+\d+\s*(?:[~-]\s*\d+\s*)?" + _EN_UNIT),
    re.compile(r"(?i)\b\d+\s*[~-]\s*\d+\s*" + _EN_UNIT),
    re.compile(r"(?i)\b\d+[\s-]*(?:day|week|month|year)s?\s*(?:expiry|expire|expires|ttl|validity)"),
    re.compile(r"(?i)\b(?:expires?|expire|ttl)\s*(?:after|in|within)?\s*\d+\s*(?:days?|weeks?|months?|years?)"),
    re.compile(r"(?i)\b(?:fixed|default)\s+\d+[\s-]*(?:day|week|month|year)s?\s*(?:expiry|ttl|expiration)"),
]


_NEGATED_QUOTA_PREFIX_RE = re.compile(
    r"(?:(?i:\b(?:no|not|without|never)\s+(?:fixed\s+|default\s+)?)|"
    r"(?:\u6ca1\u6709|\u65e0|\u4e0d\u8bbe|\u53d6\u6d88|\u5e76\u975e|\u4e0d\u662f)\s*"
    r"(?:\u56fa\u5b9a|\u9ed8\u8ba4|\u7edf\u4e00)?\s*)$"
)


def _is_negated_quota_match(line: str, match: re.Match[str]) -> bool:
    prefix = line[max(0, match.start() - 32) : match.start()]
    return _NEGATED_QUOTA_PREFIX_RE.search(prefix) is not None


def _quota_files() -> list[Path]:
    files: list[Path] = []
    for top in QUOTA_DIRS:
        base = ROOT / top
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() not in QUOTA_EXTENSIONS:
                continue
            files.append(path)
    return files


def scan_quotas() -> list[dict]:
    warnings: list[dict] = []
    for path in _quota_files():
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        rel = path.relative_to(ROOT).as_posix()
        module = rel.split("/", 1)[0]
        for idx, line in enumerate(lines):
            if "quota-ok:" in line:
                continue
            if idx > 0 and "quota-ok:" in lines[idx - 1]:
                continue
            matched = None
            for pattern in QUOTA_PATTERNS:
                for m in pattern.finditer(line):
                    if _is_negated_quota_match(line, m):
                        continue
                    matched = m.group(0)
                    break
                if matched is not None:
                    break
            if matched is None:
                continue
            snippet = line.strip()
            if len(snippet) > 160:
                snippet = snippet[:157] + "..."
            warnings.append({"file": rel, "line": idx + 1, "module": module,
                             "match": matched, "snippet": snippet})
    return warnings


def check_template_vault(root: Path = ROOT, *, markers: list[str] | None = None) -> list[str]:
    """Ensure templates/vault/ stays pure English/ASCII and free of local personal markers."""
    errors: list[str] = []
    tpl_root = root / "templates" / "vault"
    if not tpl_root.is_dir():
        return [f"missing template vault directory: {tpl_root}"]
    active_markers = load_markers(root) if markers is None else markers
    lower_markers = frozenset(m.lower() for m in active_markers if m)
    for path in sorted(tpl_root.rglob("*")):
        if "__pycache__" in path.parts or path.name == ".DS_Store":
            continue
        rel = path.relative_to(root).as_posix()
        if not rel.isascii():
            errors.append(f"template vault path is not pure ASCII: {rel}")
        rel_segments = path.relative_to(tpl_root).parts
        for seg in rel_segments:
            stem = Path(seg).stem.lower()
            if seg.lower() in lower_markers or stem in lower_markers:
                errors.append(f"local personal marker segment {seg!r} in template vault: {rel}")
                break
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            if CJK_RE.search(text):
                errors.append(f"CJK characters are forbidden in template vault file: {rel}")
    return errors


def _strip_fences_and_comments(md_text: str) -> str:
    out_lines: list[str] = []
    in_fence = False
    fence_char = ""
    for line in md_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            ch = stripped[0]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif ch == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        out_lines.append(line)
    return re.sub(r"<!--.*?-->", "", "\n".join(out_lines), flags=re.S)


def _is_zh_doc_target(raw_target: str) -> tuple[bool, str]:
    target = raw_target.strip()
    if not target or target.startswith(("#", "http://", "https://", "mailto:", "file://")):
        return False, ""
    target_no_title = target.split()[0].strip("<>")
    path_part = target_no_title.split("#", 1)[0].split("?", 1)[0].replace("\\", "/")
    if not path_part:
        return False, ""
    parts = [p for p in path_part.split("/") if p]
    if parts and parts[-1] == "paths.zh-CN.toml":
        return False, path_part
    if "zh-CN" in parts or (parts and parts[-1].endswith(".zh-CN.md")):
        return True, path_part
    return False, path_part


def _check_header_and_en_links(
    root: Path,
    md_path: Path,
    expected_header: str,
    *,
    is_english: bool,
    allow_zh_index_toggle: bool = False,
) -> list[str]:
    errors: list[str] = []
    rel = md_path.relative_to(root).as_posix()
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    first_line = lines[0].lstrip("\ufeff").strip() if lines else ""
    if first_line != expected_header:
        errors.append(
            f"missing or invalid bilingual header on line 1 of {rel}: "
            f"expected {expected_header!r}, got {first_line!r}"
        )
    if not is_english or len(lines) <= 1:
        return errors

    body = _strip_fences_and_comments("\n".join(lines[1:]))
    for m in _MD_LINK_TOKEN_RE.finditer(body):
        raw_target = m.group(2)
        if raw_target is None:
            continue
        link_text = (m.group(1) or "").strip()
        is_zh, path_part = _is_zh_doc_target(raw_target)
        if not is_zh:
            continue
        if allow_zh_index_toggle and link_text == _ZH_LABEL:
            resolved = (root / path_part.lstrip("/")).resolve() if path_part.startswith("/") else (md_path.parent / path_part).resolve()
            if resolved.is_file():
                continue
        errors.append(
            f"English doc body must not route readers to Chinese doc in {rel}: [{link_text}]({raw_target})"
        )
    for m in _MD_REF_LINK_RE.finditer(body):
        raw_target = m.group(2)
        is_zh, _path_part = _is_zh_doc_target(raw_target)
        if is_zh:
            errors.append(
                f"English doc reference link must not target Chinese doc in {rel}: [{m.group(1)}]: {raw_target}"
            )
    return errors


def check_bilingual_docs_symmetry(root: Path = ROOT) -> list[str]:
    """Enforce full-repo 1:1 EN/ZH bilingual symmetry, toggle headers, and English link hygiene."""
    errors: list[str] = []

    # (a) Root README pair
    readme_en = root / "README.md"
    readme_zh = root / "README.zh-CN.md"
    if not readme_en.is_file():
        errors.append("missing root English primary doc: README.md")
    if not readme_zh.is_file():
        errors.append("missing root Chinese companion doc: README.zh-CN.md")
    if readme_en.is_file():
        errors.extend(
            _check_header_and_en_links(
                root,
                readme_en,
                f"English | [{_ZH_LABEL}](README.zh-CN.md)",
                is_english=True,
            )
        )
    if readme_zh.is_file():
        errors.extend(
            _check_header_and_en_links(
                root,
                readme_zh,
                f"[English](README.md) | {_ZH_LABEL}",
                is_english=False,
            )
        )

    # (b) Active docs/*.md <-> docs/zh-CN/*.md and (c) Archive docs/archive/*.md <-> docs/archive/zh-CN/*.md
    pair_dirs = (
        ("docs", root / "docs", root / "docs" / "zh-CN", False),
        ("docs/archive", root / "docs" / "archive", root / "docs" / "archive" / "zh-CN", True),
    )
    for label, en_dir, zh_dir, optional_empty in pair_dirs:
        if optional_empty and not en_dir.is_dir() and not zh_dir.is_dir():
            continue
        en_names = {
            p.name for p in en_dir.iterdir() if p.is_file() and p.suffix.lower() == ".md"
        } if en_dir.is_dir() else set()
        zh_names = {
            p.name for p in zh_dir.iterdir() if p.is_file() and p.suffix.lower() == ".md"
        } if zh_dir.is_dir() else set()

        for missing_zh in sorted(en_names - zh_names):
            errors.append(
                f"orphan English doc missing Chinese twin: {label}/{missing_zh} -> expected {label}/zh-CN/{missing_zh}"
            )
        for missing_en in sorted(zh_names - en_names):
            errors.append(
                f"orphan Chinese doc missing English primary: {label}/zh-CN/{missing_en} -> expected {label}/{missing_en}"
            )

        for name in sorted(en_names):
            en_path = en_dir / name
            allow_index_toggle = (label == "docs" and name == "README.md")
            errors.extend(
                _check_header_and_en_links(
                    root,
                    en_path,
                    f"English | [{_ZH_LABEL}](zh-CN/{name})",
                    is_english=True,
                    allow_zh_index_toggle=allow_index_toggle,
                )
            )
        for name in sorted(zh_names):
            zh_path = zh_dir / name
            errors.extend(
                _check_header_and_en_links(
                    root,
                    zh_path,
                    f"[English](../{name}) | {_ZH_LABEL}",
                    is_english=False,
                )
            )

    errors.extend(check_code_and_template_link_hygiene(root))
    return errors


def _check_en_md_links_in_file(
    root: Path,
    md_path: Path,
    *,
    allow_signpost_toggle: bool = False,
) -> list[str]:
    errors: list[str] = []
    rel = md_path.relative_to(root).as_posix()
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    if rel == "templates/plugins/signpost-rule.md" and lines:
        first_line = lines[0].lstrip("\ufeff").strip()
        if first_line == f"English | [{_ZH_LABEL}](signpost-rule.zh-CN.md)":
            lines = lines[1:]
    body = _strip_fences_and_comments("\n".join(lines))
    for m in _MD_LINK_TOKEN_RE.finditer(body):
        raw_target = m.group(2)
        if raw_target is None:
            continue
        link_text = (m.group(1) or "").strip()
        is_zh, path_part = _is_zh_doc_target(raw_target)
        if not is_zh:
            continue
        if allow_signpost_toggle and Path(path_part).name == "signpost-rule.zh-CN.md":
            continue
        errors.append(
            f"English doc body must not route readers to Chinese doc in {rel}: [{link_text}]({raw_target})"
        )
    for m in _MD_REF_LINK_RE.finditer(body):
        raw_target = m.group(2)
        is_zh, path_part = _is_zh_doc_target(raw_target)
        if not is_zh:
            continue
        if allow_signpost_toggle and Path(path_part).name == "signpost-rule.zh-CN.md":
            continue
        errors.append(
            f"English doc reference link must not target Chinese doc in {rel}: [{m.group(1)}]: {raw_target}"
        )
    return errors


def _check_python_docstrings_and_comments_zh_links(root: Path, py_path: Path) -> list[str]:
    errors: list[str] = []
    rel = py_path.relative_to(root).as_posix()
    text = py_path.read_text(encoding="utf-8", errors="ignore")

    def _has_zh_ref(snippet: str) -> bool:
        norm = snippet.replace("\\", "/")
        return "docs/zh-CN/" in norm

    try:
        tree = ast.parse(text, filename=rel)
    except (SyntaxError, ValueError):
        tree = None

    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                doc = ast.get_docstring(node, clean=False)
                if doc and _has_zh_ref(doc):
                    lineno = getattr(node, "lineno", 1)
                    errors.append(
                        f"Python docstring in {rel}:{lineno} must not reference docs/zh-CN/ (use English primary doc)"
                    )

    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT and _has_zh_ref(tok.string):
                errors.append(
                    f"Python comment in {rel}:{tok.start[0]} must not reference docs/zh-CN/ (use English primary doc)"
                )
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
        pass

    return errors


def check_code_and_template_link_hygiene(root: Path = ROOT) -> list[str]:
    """Scan non-docs Markdown files and non-test Python docstrings/comments for stray zh-CN links."""
    errors: list[str] = []
    signpost_exempt = {
        "templates/plugins/agy-secondbrain/README.md",
        "templates/plugins/signpost-rule.md",
    }

    for folder in ("lever_secondbrain", "skills", "templates"):
        base = root / folder
        if not base.is_dir():
            continue
        for md_path in sorted(base.rglob("*.md")):
            if "__pycache__" in md_path.parts or md_path.name == ".DS_Store":
                continue
            if md_path.name.endswith(".zh-CN.md"):
                continue
            rel = md_path.relative_to(root).as_posix()
            errors.extend(
                _check_en_md_links_in_file(
                    root,
                    md_path,
                    allow_signpost_toggle=(rel in signpost_exempt),
                )
            )

    code_base = root / "lever_secondbrain"
    if code_base.is_dir():
        for py_path in sorted(code_base.rglob("*.py")):
            rel_parts = py_path.relative_to(code_base).parts
            if "tests" in rel_parts or "__pycache__" in rel_parts:
                continue
            errors.extend(_check_python_docstrings_and_comments_zh_links(root, py_path))

    return errors


def check_english_docs_allowlist(root: Path = ROOT) -> list[str]:
    """Backward-compatible alias delegating to the full-repo 1:1 bilingual symmetry gate."""
    return check_bilingual_docs_symmetry(root)


def main() -> int:
    errors: list[str] = []
    for rel in REQUIRED:
        if not (ROOT / rel).exists():
            errors.append(f"missing: {rel}")

    errors.extend(check_template_vault(ROOT))
    errors.extend(check_bilingual_docs_symmetry(ROOT))

    markers = load_markers(ROOT)
    files = tracked_files()
    for rel in files:
        if not rel.isascii():
            errors.append(f"tracked path is not pure ASCII: {rel}")
    for rel in files:
        parts = Path(rel).parts
        if parts and parts[0] in {"vault", ".runtime"}:
            errors.append(f"personal or runtime path is tracked: {rel}")
        path = ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for marker in markers:
            if marker in text:
                errors.append(f"personal marker {marker!r} in tracked file: {rel}")
        if parts and parts[0] == "skills":
            if "02-events-views" in text:
                errors.append(f"deprecated path '02-events-views' in tracked skill: {rel}")
            if "Layer 03" in text:
                errors.append(f"deprecated label 'Layer 03' in tracked skill: {rel}")
        if parts and parts[0] in {"docs", "templates"} and "secondbrain-core" in text:
            errors.append(f"legacy repo name 'secondbrain-core' in public doc/template: {rel} (use 'secondbrain')")

    quota_warnings = scan_quotas()
    for warning in quota_warnings:
        print(f"WARNING: {warning['file']}:{warning['line']}: [{warning['module']}] "
              f"matched {warning['match']!r} in {warning['snippet']!r}")

    if errors:
        print("FAIL")
        for item in errors:
            print(f"- {item}")
        return 1
    print("PASS")
    print(f"framework is free of tracked personal content ({len(markers)} local markers checked)")
    print(f"quota linter: {len(quota_warnings)} warning(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
