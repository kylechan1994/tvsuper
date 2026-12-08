#!/usr/bin/env python3
"""IPTV 直播源聚合、筛选与 IPv6 优先构建脚本（仅使用 Python 标准库）。"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import ipaddress
import json
import re
import shutil
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BEIJING_TZ = timezone(timedelta(hours=8))
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 常用电视繁简字映射表（零第三方依赖）
TRAD_TO_SIMP = str.maketrans(
    "衛視廣東臺線無鳳聞財經體訊綜劇戲樂兒灣區門開國際頻電粵語華麗亞龍陽寧遼陝蘇漢慶貴雲廈頭關遠萬紀實資會動漫藝視頻道網聯播高清標藍極流暢備測試港灣澳內陸台灣",
    "卫视广东台线无凤闻财经体讯综剧戏乐儿湾区门开国际频电粤语华丽亚龙阳宁辽陕苏汉庆贵云厦头关远万纪实资会动漫艺视频道网联播高清标蓝极流畅备测试港湾澳内陆台湾",
)

NOISE_TAG_RE = re.compile(
    r"(\[[^\]]*\]|\([^)]*\)|（[^）]*）|【[^】]*】|"
    r"1080P|720P|4K|8K|FHD|UHD|HD|SD|50FPS|60FPS|HEVC|H\.?265|H\.?264|"
    r"高清|超清|标清|蓝光|极速|流畅|备用|测试|IPV6|IPV4|V6|V4)",
    re.IGNORECASE,
)
STRIP_PUNCT_RE = re.compile(r"[\s\-_·•./\\|+~`!@#$%^&*=,;:'\"<>?？，。、：；！]+")
ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s,]+))')

BAD_HOST_SUFFIXES = (".local", ".lan", ".internal", ".home", ".arpa")
IPV6_HOST_MARKERS = ("ipv6", ".v6.", "v6.", "-v6")
VALID_DOMAIN_RE = re.compile(r"^[a-z0-9.-]+$")
BAD_PATH_SUFFIXES = (".ctv",)
HTML_PREFIXES = (b"<html", b"<!doctype", b"<head", b"<title", b"<script")


@dataclass(frozen=True)
class CanonicalSpec:
    """规范化频道定义。"""

    group: str
    name: str
    logo: str
    order_index: int


@dataclass
class StreamCandidate:
    """解析并归类后的单条直播流。"""

    group: str
    name: str
    logo: str
    order_index: int
    url: str
    is_ipv6: bool
    is_https: bool
    priority: int
    source_id: str
    source_name: str
    raw_name: str
    extras: list[str] = field(default_factory=list)
    latency_ms: int | None = None


def to_simplified(text: str) -> str:
    """将常见繁体电视词汇转为简体。"""
    return text.translate(TRAD_TO_SIMP)


def clean_display_name(raw_name: str) -> str:
    """保留可读频道名（繁转简、去掉清晰度与括号噪声，但保留空格与数字）。"""
    text = to_simplified(raw_name).strip()
    text = NOISE_TAG_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" -_·•|/")
    return text


def normalize_key(name: str) -> str:
    """生成用于精确匹配的归一化键（全大写、去标点空白与清晰度后缀）。"""
    cleaned = clean_display_name(name)
    return STRIP_PUNCT_RE.sub("", cleaned).upper()


class ChannelMatcher:
    """严格限定三大分组（香港频道、国内卫视、广东地区）的频道匹配器。"""

    def __init__(self, channels_cfg: dict[str, Any]) -> None:
        self.group_order: list[str] = []
        self.exact_map: dict[str, CanonicalSpec] = {}
        self.group_index: dict[str, int] = {}

        order_counter = 0
        for g_idx, group_obj in enumerate(channels_cfg.get("groups", [])):
            g_name = str(group_obj["name"]).strip()
            self.group_order.append(g_name)
            self.group_index[g_name] = g_idx
            for ch_obj in group_obj.get("channels", []):
                canonical = str(ch_obj["name"]).strip()
                logo = str(ch_obj.get("logo") or canonical).strip()
                spec = CanonicalSpec(
                    group=g_name,
                    name=canonical,
                    logo=logo,
                    order_index=order_counter,
                )
                order_counter += 1
                keys = [canonical, *(ch_obj.get("aliases") or [])]
                for alias in keys:
                    k = normalize_key(str(alias))
                    if k and k not in self.exact_map:
                        self.exact_map[k] = spec

        dyn_cfg = channels_cfg.get("dynamic_rules") or {}
        self.blacklist = [
            to_simplified(str(kw)).upper()
            for kw in dyn_cfg.get("blacklist_keywords", [])
            if str(kw).strip()
        ]
        self.dynamic_groups: list[tuple[str, list[re.Pattern[str]]]] = []
        for item in dyn_cfg.get("groups", []):
            g_name = str(item.get("group", "")).strip()
            patterns = [
                re.compile(str(p), re.IGNORECASE) for p in item.get("patterns", [])
            ]
            if g_name and patterns:
                self.dynamic_groups.append((g_name, patterns))

    def match(
        self, raw_name: str, group_hint: str | None = None
    ) -> CanonicalSpec | None:
        """匹配频道；未命中三大分组则返回 None。"""
        simplified_raw = to_simplified(raw_name).strip()
        upper_raw = simplified_raw.upper()

        # 先检查黑名单，避免购物台/测试台/央视频道等通过别名或规则混入
        for bad_kw in self.blacklist:
            if bad_kw in upper_raw:
                return None

        key = normalize_key(simplified_raw)
        if not key:
            return None

        if key in self.exact_map:
            return self.exact_map[key]

        # 处理常见后缀变化，例如 “湖南高清” -> “湖南” / “湖南卫视”
        cleaned = clean_display_name(simplified_raw)
        for suffix in ("台", "频道", "综合频道"):
            if key.endswith(suffix) and len(key) > len(suffix):
                trimmed = key[: -len(suffix)]
                if trimmed in self.exact_map:
                    return self.exact_map[trimmed]

        # 动态规则匹配（仅限香港频道与广东地区地市台）
        for g_name, patterns in self.dynamic_groups:
            if any(pat.search(cleaned) for pat in patterns):
                return CanonicalSpec(
                    group=g_name,
                    name=cleaned,
                    logo=cleaned,
                    order_index=10000 + self.group_index.get(g_name, 99),
                )

        # 若上游源明确声明了 group_hint（如 iptv-org/countries/hk.m3u），
        # 只保留含中文字符且不命中黑名单的香港频道，避免英文杂台泛滥
        if group_hint == "香港频道" and re.search(r"[\u4e00-\u9fff]", cleaned):
            return CanonicalSpec(
                group="香港频道",
                name=cleaned,
                logo=cleaned,
                order_index=10000,
            )

        return None


def classify_and_validate_url(
    raw_url: str, ip_hint: str = "mixed", now_ts: float | None = None
) -> tuple[bool, bool, str]:
    """校验直播流 URL 是否可用并识别 IPv6/IPv4 类型。

    返回: (is_valid, is_ipv6, normalized_url)
    """
    url = raw_url.strip()
    if not url or any(ch.isspace() for ch in url):
        return False, False, ""

    # 拒绝包含非 ASCII 字符的失效/异常路径（例如含中文路径的失效代理）
    if not url.isascii():
        return False, False, ""

    # 处理部分聚合源附带的 $备注 标记（常见于 TVBox）
    if "$" in url and not url.startswith("http://$"):
        url = url.split("$", 1)[0].strip()

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False, False, ""

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, False, ""

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return False, False, ""

    if hostname == "localhost" or any(hostname.endswith(s) for s in BAD_HOST_SUFFIXES):
        return False, False, ""

    # 拒绝非标准播放器不可播的路径后缀（如 .ctv）
    if parsed.path.lower().endswith(BAD_PATH_SUFFIXES):
        return False, False, ""

    # 自动剔除明显已过期的腾讯云防盗链 txTime（16 进制秒级或毫秒级时间戳）
    if parsed.query:
        q_params = urllib.parse.parse_qs(parsed.query)
        tx_vals = q_params.get("txTime") or q_params.get("txtime")
        if tx_vals:
            raw_hex = tx_vals[0].strip()
            try:
                tx_ts = int(raw_hex, 16)
                if tx_ts > 10_000_000_000:
                    tx_ts = tx_ts // 1000
                cur_ts = time.time() if now_ts is None else now_ts
                if tx_ts < cur_ts:
                    return False, False, ""
            except ValueError:
                pass

    # 验证端口号范围（若有）
    try:
        _ = parsed.port
    except ValueError:
        return False, False, ""

    # 判断是否为 IP 字面量
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False, False, ""
        return True, ip_obj.version == 6, url

    # 域名情况：需包含至少一个点，且不含下划线等非法主机字符
    if "." not in hostname or "_" in hostname or not VALID_DOMAIN_RE.match(hostname):
        return False, False, ""

    # 严格 IPv6 判定：只有 IPv6 字面量或域名显式标注 ipv6/v6 时才判为 IPv6
    _ = ip_hint  # 保留参数签名兼容调用方，不再仅凭源提示把普通域名误标为 IPv6
    is_v6 = any(marker in hostname for marker in IPV6_HOST_MARKERS)
    return True, is_v6, url


def decode_bytes(raw_bytes: bytes, content_encoding: str = "") -> str:
    """自动解压 gzip 并按常见编码解码文本。"""
    data = raw_bytes
    if "gzip" in content_encoding.lower() or data.startswith(b"\x1f\x8b"):
        try:
            data = gzip.decompress(data)
        except OSError:
            pass
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def fetch_url_text(url: str, timeout: int) -> str:
    """抓取远程 M3U/TXT 文本。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; IPTV-Aggregator/1.0)",
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
        },
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        encoding = resp.headers.get("Content-Encoding", "")
        raw = resp.read()
        return decode_bytes(raw, encoding)


def parse_extinf_line(line: str) -> tuple[str, str, str]:
    """解析 #EXTINF 行，返回 (channel_name, tvg_logo, group_title)。"""
    # 分割属性区与频道展示名（逗号可能在引号内，需扫描引号状态）
    in_quote: str | None = None
    split_idx = -1
    for idx, ch in enumerate(line):
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "," and in_quote is None:
            split_idx = idx
            break

    if split_idx != -1:
        attr_part = line[:split_idx]
        display_name = line[split_idx + 1 :].strip()
    else:
        attr_part = line
        display_name = ""

    attrs: dict[str, str] = {}
    for match in ATTR_RE.finditer(attr_part):
        key = match.group(1).lower()
        val = match.group(2) or match.group(3) or match.group(4) or ""
        attrs[key] = val.strip()

    name = display_name or attrs.get("tvg-name") or attrs.get("tvg-id") or ""
    logo = attrs.get("tvg-logo", "")
    group_title = attrs.get("group-title", "")
    return name, logo, group_title


def parse_playlist_content(content: str) -> list[dict[str, Any]]:
    """同时支持 M3U 与 TXT(#genre#) 格式，返回统一原始条目列表。"""
    entries: list[dict[str, Any]] = []
    lines = content.splitlines()
    is_m3u = any(
        ln.lstrip().startswith(("#EXTM3U", "#EXTINF")) for ln in lines[:40]
    )

    if is_m3u:
        pending_name = ""
        pending_logo = ""
        pending_group = ""
        pending_extras: list[str] = []

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#EXTM3U"):
                continue
            if line.startswith("#EXTINF"):
                pending_name, pending_logo, pending_group = parse_extinf_line(line)
                pending_extras = []
                continue
            if line.startswith(("#EXTVLCOPT:", "#KODIPROP:")):
                pending_extras.append(line)
                continue
            if line.startswith("#"):
                continue

            if pending_name:
                entries.append(
                    {
                        "name": pending_name,
                        "logo": pending_logo,
                        "group": pending_group,
                        "url": line,
                        "extras": list(pending_extras),
                    }
                )
            pending_name = ""
            pending_logo = ""
            pending_group = ""
            pending_extras = []
        return entries

    # TXT 格式：支持 “分组,#genre#” 与 “频道名,url1#url2”
    current_group = ""
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if ",#genre#" in line.lower():
            current_group = line.split(",", 1)[0].strip()
            continue
        if "," not in line:
            continue
        name_part, url_part = line.split(",", 1)
        name = name_part.strip()
        if not name or not url_part.strip():
            continue
        for single_url in url_part.split("#"):
            u = single_url.strip()
            if u:
                entries.append(
                    {
                        "name": name,
                        "logo": "",
                        "group": current_group,
                        "url": u,
                        "extras": [],
                    }
                )
    return entries


def _is_html_payload(content_type: str, head_bytes: bytes) -> bool:
    """判断响应是否为伪装成 200 的 HTML 错误页。"""
    if "text/html" in content_type.lower():
        return True
    stripped = head_bytes.lstrip().lower()
    return any(stripped.startswith(prefix) for prefix in HTML_PREFIXES)


def _fetch_probe_bytes(
    url: str, timeout: int, read_limit: int, ctx: ssl.SSLContext
) -> tuple[int, str, bytes, str]:
    """发起轻量 GET 请求读取前若干字节并立刻关闭连接，返回 (status, content_type, data, final_url)。"""
    headers = {
        "User-Agent": "Lavf/58.76.100",
        "Accept": "*/*",
        "Connection": "close",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        status = getattr(resp, "status", 200)
        ctype = resp.headers.get("Content-Type", "") or ""
        final_url = resp.geturl() or url
        data = resp.read(read_limit)
        return status, ctype, data, final_url


def probe_stream(url: str, timeout: int = 4) -> tuple[bool, int]:
    """深度校验单条直播流是否真正可播，并返回 (alive, latency_ms)。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    started = time.perf_counter()
    try:
        status, ctype, data, final_url = _fetch_probe_bytes(url, timeout, 4096, ctx)
        if not (200 <= status < 300) or not data or _is_html_payload(ctype, data):
            return False, 0

        text_head = data.decode("utf-8", errors="ignore")
        is_hls = ".m3u8" in url.lower() or text_head.lstrip().startswith("#EXTM3U")
        if is_hls:
            if "#EXTINF" not in text_head and "#EXT-X-STREAM-INF" not in text_head:
                return False, 0
            # 提取首条子列表或首个 TS 分片地址做二级验证，防止主 m3u8 假活
            first_seg = ""
            for raw_ln in text_head.splitlines():
                ln = raw_ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                first_seg = urllib.parse.urljoin(final_url, ln)
                break
            if not first_seg:
                return False, 0
            sub_status, sub_ctype, sub_data, _ = _fetch_probe_bytes(
                first_seg, timeout, 512, ctx
            )
            if (
                not (200 <= sub_status < 300)
                or not sub_data
                or _is_html_payload(sub_ctype, sub_data)
            ):
                return False, 0
        else:
            if len(data) < 512:
                return False, 0

        elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
        return True, elapsed_ms
    except Exception:
        return False, 0


def check_stream_alive(url: str, timeout: int = 4) -> bool:
    """兼容接口：返回流媒体地址是否真实可播。"""
    alive, _ = probe_stream(url, timeout=timeout)
    return alive


def resolve_logo(raw_logo: str, logo_name: str, logo_template: str) -> str:
    """优先使用合法上游台标，否则按模板生成统一台标 URL。"""
    candidate = raw_logo.strip()
    if candidate.startswith(("http://", "https://")) and not any(
        ch.isspace() for ch in candidate
    ):
        return candidate
    encoded = urllib.parse.quote(logo_name, safe="")
    return logo_template.replace("{name}", encoded)


def fetch_source(
    src: dict[str, Any], timeout: int, local_dir: Path | None
) -> tuple[dict[str, Any], str]:
    """拉取单个上游源（支持本地离线测试目录与多备用 URL 回退）。"""
    src_id = str(src["id"])
    src_name = str(src.get("name", src_id))
    started = time.perf_counter()

    if local_dir is not None:
        for ext in (".m3u", ".m3u8", ".txt"):
            local_file = local_dir / f"{src_id}{ext}"
            if local_file.is_file():
                text = decode_bytes(local_file.read_bytes())
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return {
                    "id": src_id,
                    "name": src_name,
                    "ok": True,
                    "used_url": str(local_file),
                    "elapsed_ms": elapsed_ms,
                    "error": "",
                }, text
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return {
            "id": src_id,
            "name": src_name,
            "ok": False,
            "used_url": "",
            "elapsed_ms": elapsed_ms,
            "error": "local fixture not found",
        }, ""

    last_err = "no url configured"
    for url in src.get("urls", []):
        try:
            text = fetch_url_text(str(url), timeout=timeout)
            if text.strip():
                parsed_entries = parse_playlist_content(text)
                if len(parsed_entries) < 5:
                    last_err = f"placeholder or too few entries ({len(parsed_entries)})"
                    continue
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return {
                    "id": src_id,
                    "name": src_name,
                    "ok": True,
                    "used_url": str(url),
                    "elapsed_ms": elapsed_ms,
                    "error": "",
                }, text
            last_err = "empty response"
        except Exception as exc:
            last_err = str(exc)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return {
        "id": src_id,
        "name": src_name,
        "ok": False,
        "used_url": "",
        "elapsed_ms": elapsed_ms,
        "error": last_err,
    }, ""


def select_lines_for_mode(
    items: list[StreamCandidate], mode: str, limit: int
) -> list[StreamCandidate]:
    """按输出模式筛选与截断频道线路。

    - dual: IPv6 排前、IPv4 排后；当同时存在 IPv6 与 IPv4 时，至少保留 1 条 IPv4 作为外网兜底。
    - ipv6: 仅保留 IPv6。
    - ipv4: 仅保留 IPv4。
    """
    sorted_items = sorted(
        items,
        key=lambda x: (
            0 if x.is_ipv6 else 1,
            x.latency_ms if x.latency_ms is not None else 999999,
            -x.priority,
            0 if x.is_https else 1,
            x.url,
        ),
    )

    if mode == "ipv6":
        return [x for x in sorted_items if x.is_ipv6][:limit]
    if mode == "ipv4":
        return [x for x in sorted_items if not x.is_ipv6][:limit]

    if len(sorted_items) <= limit:
        return sorted_items

    v6_list = [x for x in sorted_items if x.is_ipv6]
    v4_list = [x for x in sorted_items if not x.is_ipv6]
    if not v6_list:
        return v4_list[:limit]
    if not v4_list:
        return v6_list[:limit]

    if limit <= 1:
        return v6_list[:1]
    keep_v6 = v6_list[: limit - 1]
    remaining = limit - len(keep_v6)
    return keep_v6 + v4_list[:remaining]


def render_m3u(
    channels_data: list[tuple[CanonicalSpec, list[StreamCandidate]]],
    epg_urls: list[str],
    logo_template: str,
) -> str:
    """生成标准 #EXTM3U 播放列表文本。"""
    epg_attr = ",".join(epg_urls)
    lines = [f'#EXTM3U x-tvg-url="{epg_attr}"']
    for spec, streams in channels_data:
        for st in streams:
            logo = resolve_logo(st.logo, spec.logo, logo_template)
            safe_name = spec.name.replace('"', "")
            safe_group = spec.group.replace('"', "")
            lines.append(
                f'#EXTINF:-1 tvg-id="{safe_name}" tvg-name="{safe_name}" '
                f'tvg-logo="{logo}" group-title="{safe_group}",{spec.name}'
            )
            for extra in st.extras:
                lines.append(extra)
            lines.append(st.url)
    return "\n".join(lines) + "\n"


def render_txt(
    channels_data: list[tuple[CanonicalSpec, list[StreamCandidate]]],
) -> str:
    """生成分组,#genre# TXT 格式列表文本。"""
    lines: list[str] = []
    current_group = ""
    for spec, streams in channels_data:
        if not streams:
            continue
        if spec.group != current_group:
            if lines:
                lines.append("")
            lines.append(f"{spec.group},#genre#")
            current_group = spec.group
        for st in streams:
            lines.append(f"{spec.name},{st.url}")
    return "\n".join(lines) + "\n"


def build_playlists(
    config_dir: Path,
    output_dir: Path,
    web_dir: Path,
    local_dir: Path | None = None,
    check_alive: bool = False,
    allow_empty: bool = False,
    probe_timeout: int = 4,
    probe_workers: int = 32,
) -> dict[str, Any]:
    """执行完整聚合流程并写入输出文件。"""
    sources_cfg = json.loads((config_dir / "sources.json").read_text(encoding="utf-8"))
    channels_cfg = json.loads((config_dir / "channels.json").read_text(encoding="utf-8"))

    matcher = ChannelMatcher(channels_cfg)
    epg_urls = [str(u) for u in sources_cfg.get("epg_urls", [])]
    logo_template = str(
        sources_cfg.get("logo_url_template", "https://live.fanmingming.cn/tv/{name}.png")
    )
    timeout = int(sources_cfg.get("request_timeout", 20))
    max_lines_cfg = sources_cfg.get("max_lines_per_channel", {})
    limit_dual = int(max_lines_cfg.get("dual", 4))
    limit_v6 = int(max_lines_cfg.get("ipv6", 3))
    limit_v4 = int(max_lines_cfg.get("ipv4", 3))
    min_total_channels = int(sources_cfg.get("min_total_channels", 10))

    enabled_sources = [s for s in sources_cfg.get("sources", []) if s.get("enabled", True)]

    # 并发抓取所有上游源
    fetched_results: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(8, max(1, len(enabled_sources)))
    ) as pool:
        future_map = {
            pool.submit(fetch_source, src, timeout, local_dir): src
            for src in enabled_sources
        }
        for fut in concurrent.futures.as_completed(future_map):
            src = future_map[fut]
            meta, text = fut.result()
            fetched_results.append((src, meta, text))

    # 保持配置中的源顺序
    order_pos = {str(s["id"]): idx for idx, s in enumerate(enabled_sources)}
    fetched_results.sort(key=lambda pair: order_pos.get(str(pair[0]["id"]), 999))

    # 汇总与去重：channel_key -> {url -> StreamCandidate}
    channel_specs: dict[tuple[str, str], CanonicalSpec] = {}
    channel_streams: dict[tuple[str, str], dict[str, StreamCandidate]] = {}
    source_stats: list[dict[str, Any]] = []

    for src, meta, text in fetched_results:
        raw_count = 0
        matched_count = 0
        if meta["ok"] and text:
            raw_entries = parse_playlist_content(text)
            raw_count = len(raw_entries)
            ip_hint = str(src.get("ip_hint", "mixed")).lower()
            group_hint = src.get("group_hint")
            priority = int(src.get("priority", 50))
            src_id = str(src["id"])
            src_name = str(src.get("name", src_id))

            for entry in raw_entries:
                spec = matcher.match(entry["name"], group_hint=group_hint)
                if spec is None:
                    continue
                is_valid, is_ipv6, norm_url = classify_and_validate_url(
                    entry["url"], ip_hint=ip_hint
                )
                if not is_valid:
                    continue

                matched_count += 1
                ch_key = (spec.group, spec.name)
                if ch_key not in channel_specs:
                    channel_specs[ch_key] = spec
                    channel_streams[ch_key] = {}

                candidate = StreamCandidate(
                    group=spec.group,
                    name=spec.name,
                    logo=entry["logo"],
                    order_index=spec.order_index,
                    url=norm_url,
                    is_ipv6=is_ipv6,
                    is_https=norm_url.lower().startswith("https://"),
                    priority=priority,
                    source_id=src_id,
                    source_name=src_name,
                    raw_name=entry["name"],
                    extras=entry.get("extras", []),
                )
                existing = channel_streams[ch_key].get(norm_url)
                if existing is None or (
                    (candidate.priority, bool(candidate.logo))
                    > (existing.priority, bool(existing.logo))
                ):
                    channel_streams[ch_key][norm_url] = candidate

        source_stats.append(
            {
                **meta,
                "raw_entries": raw_count,
                "matched_entries": matched_count,
            }
        )

    # 可选本地深度验活与延迟测速
    if check_alive and channel_streams:
        all_urls = sorted(
            {u for url_map in channel_streams.values() for u in url_map}
        )
        total_probe = len(all_urls)
        probe_results: dict[str, tuple[bool, int]] = {}
        print(f"[CHECK] 开始并发深度验活 {total_probe} 条去重流地址 (超时 {probe_timeout}s)...")
        done_cnt = 0
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, probe_workers)
        ) as pool:
            futs = {
                pool.submit(probe_stream, u, probe_timeout): u for u in all_urls
            }
            for fut in concurrent.futures.as_completed(futs):
                u = futs[fut]
                done_cnt += 1
                try:
                    probe_results[u] = fut.result()
                except Exception:
                    probe_results[u] = (False, 0)
                if done_cnt % 50 == 0 or done_cnt == total_probe:
                    alive_so_far = sum(1 for ok, _ in probe_results.values() if ok)
                    print(
                        f"[CHECK] 进度 {done_cnt}/{total_probe} | 当前存活 {alive_so_far} 条"
                    )

        alive_total = sum(1 for ok, _ in probe_results.values() if ok)
        print(
            f"[CHECK] 验活完成：共测 {total_probe} 条 -> 存活 {alive_total} 条，"
            f"剔除失效 {total_probe - alive_total} 条"
        )

        for ch_key in list(channel_streams.keys()):
            filtered: dict[str, StreamCandidate] = {}
            for u, st in channel_streams[ch_key].items():
                ok, ms = probe_results.get(u, (False, 0))
                if ok:
                    st.latency_ms = ms
                    filtered[u] = st
            if filtered:
                channel_streams[ch_key] = filtered
            else:
                del channel_streams[ch_key]
                del channel_specs[ch_key]

    # 按分组顺序 + 频道顺序排列
    group_rank = {g: idx for idx, g in enumerate(matcher.group_order)}
    ordered_specs = sorted(
        channel_specs.values(),
        key=lambda s: (group_rank.get(s.group, 99), s.order_index, s.name),
    )

    dual_data: list[tuple[CanonicalSpec, list[StreamCandidate]]] = []
    ipv6_data: list[tuple[CanonicalSpec, list[StreamCandidate]]] = []
    ipv4_data: list[tuple[CanonicalSpec, list[StreamCandidate]]] = []

    for spec in ordered_specs:
        items = list(channel_streams[(spec.group, spec.name)].values())
        d_lines = select_lines_for_mode(items, "dual", limit_dual)
        v6_lines = select_lines_for_mode(items, "ipv6", limit_v6)
        v4_lines = select_lines_for_mode(items, "ipv4", limit_v4)
        if d_lines:
            dual_data.append((spec, d_lines))
        if v6_lines:
            ipv6_data.append((spec, v6_lines))
        if v4_lines:
            ipv4_data.append((spec, v4_lines))

    if not allow_empty and len(dual_data) < min_total_channels:
        raise RuntimeError(
            f"有效频道数仅 {len(dual_data)} 个，低于安全阈值 {min_total_channels}，"
            "已中止写入以避免覆盖现有可用订阅。"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")

    (output_dir / "playlist.m3u").write_text(
        render_m3u(dual_data, epg_urls, logo_template), encoding="utf-8"
    )
    (output_dir / "ipv6.m3u").write_text(
        render_m3u(ipv6_data, epg_urls, logo_template), encoding="utf-8"
    )
    (output_dir / "ipv4.m3u").write_text(
        render_m3u(ipv4_data, epg_urls, logo_template), encoding="utf-8"
    )
    (output_dir / "playlist.txt").write_text(
        render_txt(dual_data), encoding="utf-8"
    )

    # 复制 web 静态伴侣页资源到 dist/
    if web_dir.is_dir():
        for item in web_dir.iterdir():
            target = output_dir / item.name
            if item.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(item, target)
            elif item.is_file():
                shutil.copy2(item, target)

    # 生成 status.json 供伴侣页展示与测速
    now_bj = datetime.now(BEIJING_TZ)
    total_streams = sum(len(lines) for _, lines in dual_data)
    total_v6_streams = sum(1 for _, lines in dual_data for st in lines if st.is_ipv6)
    total_v4_streams = total_streams - total_v6_streams

    groups_payload: list[dict[str, Any]] = []
    for g_name in matcher.group_order:
        g_channels: list[dict[str, Any]] = []
        for spec, lines in dual_data:
            if spec.group != g_name:
                continue
            v6_cnt = sum(1 for st in lines if st.is_ipv6)
            v4_cnt = len(lines) - v6_cnt
            first_st = lines[0]
            g_channels.append(
                {
                    "name": spec.name,
                    "logo": resolve_logo(first_st.logo, spec.logo, logo_template),
                    "ipv6_count": v6_cnt,
                    "ipv4_count": v4_cnt,
                    "latency_ms": first_st.latency_ms,
                    "sample_url": first_st.url,
                }
            )
        groups_payload.append(
            {
                "name": g_name,
                "channel_count": len(g_channels),
                "channels": g_channels,
            }
        )

    status_payload = {
        "updated_at": now_bj.isoformat(timespec="seconds"),
        "updated_at_display": now_bj.strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "epg_urls": epg_urls,
        "summary": {
            "total_channels": len(dual_data),
            "ipv6_channels": len(ipv6_data),
            "ipv4_channels": len(ipv4_data),
            "total_streams": total_streams,
            "ipv6_streams": total_v6_streams,
            "ipv4_streams": total_v4_streams,
        },
        "groups": groups_payload,
        "sources": source_stats,
    }
    (output_dir / "status.json").write_text(
        json.dumps(status_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return status_payload


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(
        description="聚合 GitHub IPTV 直播源（仅香港/卫视/广东，IPv6 优先）"
    )
    parser.add_argument("--config-dir", type=Path, default=PROJECT_ROOT / "config")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "dist")
    parser.add_argument("--web-dir", type=Path, default=PROJECT_ROOT / "web")
    parser.add_argument(
        "--local-dir",
        type=Path,
        default=None,
        help="离线测试模式：从本地目录读取与 source id 同名的 .m3u/.txt 文件",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="在本机网络下对聚合出的流媒体链接进行深度可播验活与测速（仅建议国内本地运行时开启）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=4,
        help="流媒体验活单条超时时间（秒，默认 4）",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=32,
        help="流媒体验活并发线程数（默认 32）",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="允许低于 min_total_channels 阈值时仍然写出文件",
    )
    args = parser.parse_args(argv)

    try:
        status = build_playlists(
            config_dir=args.config_dir,
            output_dir=args.output_dir,
            web_dir=args.web_dir,
            local_dir=args.local_dir,
            check_alive=args.check,
            allow_empty=args.allow_empty,
            probe_timeout=args.timeout,
            probe_workers=args.workers,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    summary = status["summary"]
    print(
        f"[OK] 更新完成 ({status['updated_at_display']}): "
        f"双栈 {summary['total_channels']} 台 / {summary['total_streams']} 条线路 "
        f"(IPv6: {summary['ipv6_streams']}, IPv4: {summary['ipv4_streams']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
