import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import build_playlist as bp  # noqa: E402


class TestBuildPlaylist(unittest.TestCase):
    def setUp(self) -> None:
        self.config_dir = PROJECT_ROOT / "config"
        self.web_dir = PROJECT_ROOT / "web"

    def _write_fixtures(self, local_dir: Path) -> None:
        # 模拟 IPv6 源（含繁简、香港台、卫视、广东、以及应被过滤的央视/购物/私网/组播）
        (local_dir / "fanmingming_ipv6.m3u").write_text(
            """#EXTM3U
#EXTINF:-1 tvg-name="翡翠台" group-title="港澳台",無綫翡翠台 HD
http://[2409:8087:1a01:df::7005]/PLTV/jade.m3u8
#EXTINF:-1,明珠台 [1080P]
https://[2409:8087:1a01:df::7005]/PLTV/pearl.m3u8
#EXTINF:-1,鳳凰衛視中文台
http://[2409:8087:1a01:df::7006]/phoenix.m3u8
#EXTINF:-1,ViuTV
https://v6.example.com/viutv.m3u8
#EXTINF:-1,HOY TV
http://[2409:8087:1a01:df::7007]/hoy.m3u8
#EXTINF:-1,港台電視31
http://[2409:8087:1a01:df::7008]/rthk31.m3u8
#EXTINF:-1,湖南高清
http://[2409:8087:1a01:df::7009]/hunan.m3u8
#EXTINF:-1,浙江卫视 [IPv6]
http://[2409:8087:1a01:df::7010]/zj.m3u8
#EXTINF:-1,江苏卫视
http://[2409:8087:1a01:df::7011]/js.m3u8
#EXTINF:-1,广东卫视
http://[2409:8087:1a01:df::7012]/gdws.m3u8
#EXTINF:-1,珠江台
http://[2409:8087:1a01:df::7013]/zhujiang.m3u8
#EXTINF:-1,广东体育
http://[2409:8087:1a01:df::7014]/gdsports.m3u8
#EXTINF:-1,广州综合
http://[2409:8087:1a01:df::7015]/gz.m3u8
#EXTINF:-1,CCTV-1 综合
http://[2409:8087:1a01:df::7099]/cctv1.m3u8
#EXTINF:-1,广东购物频道
http://[2409:8087:1a01:df::7098]/shop.m3u8
#EXTINF:-1,私网测试台
http://192.168.1.10:8080/live.m3u8
#EXTINF:-1,组播原地址
rtp://239.0.0.1:5000
""",
            encoding="utf-8",
        )

        # 模拟 TXT 格式的备用/IPv4 源（包含重复地址、新增广东地市台与 IPv4 兜底）
        (local_dir / "suxuang_ipv4.txt").write_text(
            """香港频道,#genre#
TVB翡翠台,http://120.79.10.20/jade_v4.m3u8
ViuTV,http://120.79.10.21/viutv_v4.m3u8

广东频道,#genre#
佛山综合,http://120.79.10.22/foshan.m3u8
深圳都市,http://120.79.10.23/szds.m3u8
广东珠江,http://120.79.10.24/zhujiang_v4.m3u8

国内卫视,#genre#
北京卫视,http://120.79.10.25/bj.m3u8
东方卫视,http://120.79.10.26/df.m3u8
湖南卫视,http://120.79.10.27/hunan_v4.m3u8
""",
            encoding="utf-8",
        )

        # 模拟额外的 IPv6 源，测试每个频道 max_lines_per_channel.dual = 4 时仍保留 1 条 IPv4 兜底
        (local_dir / "suxuang_ipv6.m3u").write_text(
            """#EXTM3U
#EXTINF:-1,翡翠台
http://[2409:8087:2b01::1]/jade2.m3u8
#EXTINF:-1,翡翠台
http://[2409:8087:2b01::2]/jade3.m3u8
#EXTINF:-1,翡翠台
http://[2409:8087:2b01::3]/jade4.m3u8
#EXTINF:-1,翡翠台
http://[2409:8087:2b01::4]/jade5.m3u8
""",
            encoding="utf-8",
        )

    def test_full_build_filtering_and_ipv6_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            local_dir = tmp_path / "fixtures"
            out_dir = tmp_path / "dist"
            local_dir.mkdir()
            self._write_fixtures(local_dir)

            status = bp.build_playlists(
                config_dir=self.config_dir,
                output_dir=out_dir,
                web_dir=self.web_dir,
                local_dir=local_dir,
            )

            self.assertGreaterEqual(status["summary"]["total_channels"], 10)

            dual_text = (out_dir / "playlist.m3u").read_text(encoding="utf-8")
            v6_text = (out_dir / "ipv6.m3u").read_text(encoding="utf-8")
            v4_text = (out_dir / "ipv4.m3u").read_text(encoding="utf-8")
            txt_text = (out_dir / "playlist.txt").read_text(encoding="utf-8")

            # 1. EPG 与只包含三大分组
            self.assertTrue(dual_text.startswith('#EXTM3U x-tvg-url="https://epg.112114.xyz/pp.xml.gz'))
            for forbidden in ("CCTV-1", "购物", "192.168.1.10", "rtp://", "私网测试台"):
                self.assertNotIn(forbidden, dual_text)

            # 检查 group-title 仅限三类
            groups_found = set()
            for line in dual_text.splitlines():
                if 'group-title="' in line:
                    g = line.split('group-title="', 1)[1].split('"', 1)[0]
                    groups_found.add(g)
            self.assertEqual(groups_found, {"香港频道", "国内卫视", "广东地区"})

            # 2. 繁简归一与别名映射
            self.assertIn('tvg-name="翡翠台"', dual_text)
            self.assertIn('tvg-name="港台电视31"', dual_text)
            self.assertIn('tvg-name="广东珠江"', dual_text)
            self.assertIn('tvg-name="湖南卫视"', dual_text)
            self.assertIn('tvg-name="佛山综合"', dual_text)

            # 3. 翡翠台有 5 条 IPv6 + 1 条 IPv4；dual 上限 4 条应为 3 条 IPv6 + 1 条 IPv4 兜底
            dual_lines = dual_text.splitlines()
            jade_urls = [
                dual_lines[i + 1]
                for i, ln in enumerate(dual_lines)
                if 'tvg-name="翡翠台"' in ln
            ]
            self.assertEqual(len(jade_urls), 4)
            self.assertTrue(jade_urls[0].startswith("http://[2409:"))
            self.assertTrue(jade_urls[1].startswith("http://[2409:"))
            self.assertTrue(jade_urls[2].startswith("http://[2409:"))
            self.assertEqual(jade_urls[3], "http://120.79.10.20/jade_v4.m3u8")

            # 4. ipv6.m3u 不应包含 IPv4；ipv4.m3u 不应包含 IPv6
            self.assertNotIn("120.79.10.", v6_text)
            self.assertNotIn("[2409:", v4_text)
            self.assertIn("香港频道,#genre#", txt_text)
            self.assertIn("广东地区,#genre#", txt_text)

            # 5. Web 伴侣页与 status.json 复制到位
            for fname in ("index.html", "manifest.json", "icon.svg", "status.json", ".nojekyll"):
                self.assertTrue((out_dir / fname).is_file(), f"missing {fname}")

    def test_empty_protection_preserves_existing_playlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            empty_dir = tmp_path / "empty"
            out_dir = tmp_path / "dist"
            empty_dir.mkdir()
            out_dir.mkdir()
            existing_file = out_dir / "playlist.m3u"
            existing_file.write_text("#EXTM3U\n#EXISTING\n", encoding="utf-8")

            with self.assertRaises(RuntimeError):
                bp.build_playlists(
                    config_dir=self.config_dir,
                    output_dir=out_dir,
                    web_dir=self.web_dir,
                    local_dir=empty_dir,
                )
            self.assertEqual(existing_file.read_text(encoding="utf-8"), "#EXTM3U\n#EXISTING\n")

    def test_cli_works_from_scripts_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            local_dir = tmp_path / "fixtures"
            out_dir = tmp_path / "dist"
            local_dir.mkdir()
            self._write_fixtures(local_dir)

            prev_cwd = Path.cwd()
            try:
                os.chdir(PROJECT_ROOT / "scripts")
                rc = bp.main(["--local-dir", str(local_dir), "--output-dir", str(out_dir)])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "playlist.m3u").is_file())


if __name__ == "__main__":
    unittest.main()
