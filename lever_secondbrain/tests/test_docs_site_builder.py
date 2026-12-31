from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain import __version__
from scripts.build_docs_site import SITE_DESCRIPTION, build_docs_site

REPO = Path(__file__).resolve().parents[2]


class DocsSiteBuilderTests(unittest.TestCase):
    def test_build_docs_site_stages_bilingual_tree_and_seo_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "site_build"
            summary = build_docs_site(
                repo_root=REPO,
                out_dir=out_dir,
                google_verification="google-test-token-123",
                bing_verification="bing-test-token-456",
            )
            self.assertTrue(summary["ok"])
            self.assertGreaterEqual(int(summary["pages_staged"]), 45)
            self.assertTrue(summary["llms_txt"])
            self.assertIn("social-preview.jpg", summary["assets"])

            docs_src = out_dir / "docs_src"
            self.assertTrue((docs_src / "index.md").is_file())
            self.assertTrue((docs_src / "README.zh-CN.md").is_file())
            self.assertTrue((docs_src / "docs" / "USER_MANUAL.md").is_file())
            self.assertTrue((docs_src / "docs" / "zh-CN" / "USER_MANUAL.md").is_file())
            self.assertTrue((docs_src / "docs" / "HARDENING.md").is_file())
            self.assertTrue((docs_src / "docs" / "zh-CN" / "HARDENING.md").is_file())
            self.assertTrue((docs_src / "docs" / "archive" / "VIEWS_DESIGN.md").is_file())
            self.assertTrue((docs_src / "docs" / "archive" / "zh-CN" / "VIEWS_DESIGN.md").is_file())
            self.assertTrue((docs_src / "llms.txt").is_file())
            self.assertTrue((docs_src / "robots.txt").is_file())
            self.assertTrue((docs_src / "assets" / "social-preview.jpg").is_file())

            # README.md links are rewritten to index.md; repo code links point to GitHub.
            zh_home = (docs_src / "README.zh-CN.md").read_text(encoding="utf-8")
            self.assertIn("[English](index.md)", zh_home)
            self.assertIn("https://github.com/lever-lab/secondbrain/blob/main/LICENSE", zh_home)

            # Code fences must remain unmodified.
            en_home = (docs_src / "index.md").read_text(encoding="utf-8")
            self.assertIn("python3 -m lever_secondbrain.runtime.init", en_home)

            # SEO override template includes OG image, JSON-LD, paired hreflang tags, and verification tags.
            override = (out_dir / "overrides" / "main.html").read_text(encoding="utf-8")
            self.assertIn('property="og:image"', override)
            self.assertIn("SoftwareApplication", override)
            self.assertIn(f'"softwareVersion": "{__version__}"', override)
            self.assertIn('hreflang="en"', override)
            self.assertIn('hreflang="zh-Hans"', override)
            self.assertIn('hreflang="x-default"', override)
            self.assertIn('"index.md": {"en": "https://lever-lab.github.io/secondbrain/", "zh": "https://lever-lab.github.io/secondbrain/README.zh-CN/"}', override)
            self.assertIn('"docs/README.md": {"en": "https://lever-lab.github.io/secondbrain/docs/", "zh": "https://lever-lab.github.io/secondbrain/docs/zh-CN/"}', override)
            self.assertIn('"docs/USER_MANUAL.md": {"en": "https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/", "zh": "https://lever-lab.github.io/secondbrain/docs/zh-CN/USER_MANUAL/"}', override)
            self.assertIn('"docs/HARDENING.md": {"en": "https://lever-lab.github.io/secondbrain/docs/HARDENING/", "zh": "https://lever-lab.github.io/secondbrain/docs/zh-CN/HARDENING/"}', override)
            self.assertIn("google-test-token-123", override)
            self.assertIn("bing-test-token-456", override)

            robots = (docs_src / "robots.txt").read_text(encoding="utf-8")
            self.assertIn("Sitemap: https://lever-lab.github.io/secondbrain/sitemap.xml", robots)

            mkdocs_yml = (out_dir / "mkdocs.yml").read_text(encoding="utf-8")
            self.assertIn("site_url: https://lever-lab.github.io/secondbrain/", mkdocs_yml)
            self.assertIn("font: false", mkdocs_yml)
            self.assertIn('"简体中文":', mkdocs_yml)
            self.assertIn('"Evolution & 13 ADRs": docs/EVOLUTION_AND_ADR.md', mkdocs_yml)
            self.assertIn('"Hardening & Lifecycle GC": docs/HARDENING.md', mkdocs_yml)
            self.assertIn('"安全封存与清理治理": docs/zh-CN/HARDENING.md', mkdocs_yml)
            self.assertIn('"Archive: Stage 2 Views": docs/archive/VIEWS_DESIGN.md', mkdocs_yml)

            # Meta description stays within search-engine snippet budget and includes package name.
            self.assertGreaterEqual(len(SITE_DESCRIPTION), 110)
            self.assertLessEqual(len(SITE_DESCRIPTION), 158)
            self.assertIn("lever-secondbrain", SITE_DESCRIPTION)

            # Standard .well-known AI Catalog v0.9 & MCP Server Card files are staged cleanly.
            self.assertIn("ai-catalog.json", summary["well_known"])
            self.assertIn("mcp-server-card.json", summary["well_known"])
            catalog = json.loads((out_dir / "well_known" / "ai-catalog.json").read_text(encoding="utf-8"))
            self.assertEqual(catalog["specVersion"], "0.9")
            self.assertEqual(catalog["entries"][0]["type"], "application/mcp-server-card+json")
            self.assertEqual(
                catalog["entries"][0]["url"],
                "https://lever-lab.github.io/secondbrain/.well-known/mcp-server-card.json",
            )
            card = json.loads((out_dir / "well_known" / "mcp-server-card.json").read_text(encoding="utf-8"))
            self.assertEqual(card["name"], "io.github.lever-lab/secondbrain")
            self.assertEqual(card["version"], __version__)
            self.assertEqual(len(card["tools"]), 5)


if __name__ == "__main__":
    unittest.main()
