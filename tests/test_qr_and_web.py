import json
import re
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestConfigAndWebAssets(unittest.TestCase):
    def test_json_configs_valid(self) -> None:
        sources = json.loads((PROJECT_ROOT / "config" / "sources.json").read_text(encoding="utf-8"))
        channels = json.loads((PROJECT_ROOT / "config" / "channels.json").read_text(encoding="utf-8"))
        manifest = json.loads((PROJECT_ROOT / "web" / "manifest.json").read_text(encoding="utf-8"))

        self.assertGreaterEqual(len(sources["sources"]), 5)
        self.assertEqual([g["name"] for g in channels["groups"]], ["香港频道", "国内卫视", "广东地区"])
        self.assertEqual(manifest["display"], "standalone")

    def test_web_index_structure_and_no_external_cdn(self) -> None:
        html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        # 确保伴侣页不依赖外部 JS/CSS CDN，保证国内打开速度
        self.assertIsNone(re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE))
        self.assertIsNone(re.search(r'<link[^>]+href=["\']https?://', html, re.IGNORECASE))
        self.assertIn("const MiniQR =", html)
        self.assertIn("actions/workflows/update.yml/dispatches", html)
        self.assertIn("mirror.ghproxy.com", html)
        self.assertIn("cdn.jsdelivr.net", html)

    def test_workflow_prevents_dist_loop(self) -> None:
        wf = (PROJECT_ROOT / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '15 */6 * * *'", wf)
        self.assertIn("workflow_dispatch:", wf)
        self.assertIn("continue-on-error: true", wf)
        self.assertIn("paths:", wf)
        self.assertNotIn("- 'dist/**'", wf)


if __name__ == "__main__":
    unittest.main()
