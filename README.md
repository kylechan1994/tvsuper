# 粤港卫视 IPTV 自动聚合与一键伴侣页（IPv6 优先 · 纯云端零维护）

这是一个专为**中国内地安卓手机 / 安卓电视（M3U 播放器）**设计的自动化 IPTV 聚合仓库：

- **仅保留三大精选分组**：`香港频道`、`国内卫视`、`广东地区`（自动剔除央视、其他省份地方台、购物/广告/测试台、私网 IP 和无效 `rtp://` 组播原地址）。
- **IPv6 优先双栈策略**：主订阅 `playlist.m3u` 默认将高质量 IPv6 直播源排在前面，并自动为每台保留 IPv4 兜底线路（同时单独提供 `ipv6.m3u`、`ipv4.m3u` 与 `playlist.txt`）。
- **纯云端自动定时更新**：基于 GitHub Actions 每 6 小时自动从多个高活跃 GitHub 开源直播源项目（`fanmingming/live`、`suxuang/myIPTV`、`vbskycn/iptv`、`YueChan/Live`、`YanG-1989/m3u`、`Guovin/iptv-api`、`iptv-org/iptv` 等）拉取、繁简归一、去重、补全台标与 EPG 节目单。
- **自带一键伴侣网页（PWA）**：发布到 GitHub Pages 后，手机打开即可添加到主屏幕当作独立插件 App 使用，支持**国内多加速线路一键测速、一键复制订阅链接、下载 M3U 唤起播放器、纯离线生成电视扫码二维码、以及手机端一键触发云端立即更新**。

---

## 目录结构

```text
├── .github/workflows/update.yml   # GitHub Actions 定时更新 + 自动部署 Pages
├── config/
│   ├── sources.json               # 上游 GitHub 直播源列表、EPG 与输出规则
│   └── channels.json              # 三大分组白名单、繁简别名与黑名单规则
├── scripts/
│   └── build_playlist.py          # 零依赖 Python 聚合筛选脚本（输出至 dist/）
├── web/
│   ├── index.html                 # 手机/电脑一键伴侣页（含纯离线二维码与测速）
│   ├── manifest.json              # PWA 配置（可添加到安卓主屏幕）
│   └── icon.svg                   # 应用图标
└── tests/                         # 自动化单元测试
```

---

## 3 分钟零命令行部署到 GitHub（无需安装 Git）

### 第 1 步：新建仓库并上传文件
1. 登录 GitHub，点击右上角 **`+` → `New repository`**，创建一个仓库（例如命名为 `my-iptv`，推荐设为 **Public**，这样播放器直接免密拉取，CDN 和 GitHub Pages 也免费）。
2. 在新建的仓库页面点击 **`uploading an existing file`**。
3. 打开本地项目文件夹 `C:\Users\59223\.gemini\antigravity\scratch\iptv-hk-gd-weishi`，全选里面的文件夹与文件（包括 `.github`、`config`、`scripts`、`web`、`README.md`），拖拽进网页上传区域并点击 **`Commit changes`**。
   > 注意：如果网页拖拽时找不到 `.github` 隐藏文件夹，可先上传其他文件，再在仓库页面点 `Add file → Create new file`，路径填 `.github/workflows/update.yml` 并把文件内容粘贴进去即可。

### 第 2 步：开启 Actions 写入权限与 GitHub Pages
1. 进入仓库 **`Settings` → `Actions` → `General`**：
   - 向下滚动到 **Workflow permissions**，勾选 **`Read and write permissions`**，点击 **`Save`**。
2. 进入仓库 **`Settings` → `Pages`**：
   - 在 **Build and deployment → Source** 下拉框中选择 **`GitHub Actions`**（如果暂时没有选项，先运行一次第 3 步的 Action 再回来选即可）。

### 第 3 步：首次手动触发更新
1. 进入仓库顶部 **`Actions`** 标签页，点击左侧 **`Update IPTV Playlist`**。
2. 点击右侧 **`Run workflow` → `Run workflow`**。
3. 等待约 20~40 秒变成绿色对勾后，仓库会自动多出 `dist/` 目录并部署好伴侣网页！

---

## 你的专属固定链接（填一次永久自动更新）

假设你的 GitHub 用户名是 `你的用户名`，仓库名是 `my-iptv`：

- **一键伴侣网页（手机打开并添加到主屏幕）**：
  - `https://你的用户名.github.io/my-iptv/`
- **IPv6 优先双栈 M3U（电视/手机播放器推荐填写此链接）**：
  - GitHub Pages 直连：`https://你的用户名.github.io/my-iptv/playlist.m3u`
  - jsDelivr CDN 国内加速：`https://cdn.jsdelivr.net/gh/你的用户名/my-iptv@main/dist/playlist.m3u`
  - GH-Proxy 国内加速：`https://mirror.ghproxy.com/https://raw.githubusercontent.com/你的用户名/my-iptv/main/dist/playlist.m3u`
- **纯 IPv6 精选**：把末尾 `playlist.m3u` 改为 `ipv6.m3u`
- **纯 IPv4 备用**：把末尾 `playlist.m3u` 改为 `ipv4.m3u`

> 💡 **建议**：你不需要手动拼这些链接，直接用手机打开 `https://你的用户名.github.io/my-iptv/`，点一下**「一键测速选最快线路」**，系统会自动测出你当前宽带/手机网络最快的一个地址，直接复制或给电视扫码即可！

---

## 安卓手机 / 安卓电视播放器配置建议（一劳永逸）

1. **TiviMate（安卓电视强烈推荐）**：
   - 打开 `设置 → 播放列表 → 添加播放列表 → M3U 播放列表 → 输入网址`，填入上面复制的链接。
   - 在该播放列表设置中开启 **`在启动应用时更新`** 和 **`更新间隔：12 小时`**。
   - 这样以后每次打开电视，TiviMate 都会自动同步 GitHub 上每 6 小时更新的最新频道地址，**无需手动重复添加**。
2. **Televizo / OTT Navigator（安卓手机/电视通用）**：
   - 添加播放列表时选择 **URL / 远程地址**，粘贴链接即可；播放器会自动读取文件中内置的 `x-tvg-url` EPG 节目单与台标。
3. **Kodi（PVR IPTV Simple Client 插件）**：
   - 进入插件设置 → `常规 → 位置` 选 **`远程路径（互联网地址）`** → 填入订阅链接。

---

## 手机端“一键触发云端立即刷新”插件配置（可选）

平时 GitHub Actions 每 6 小时自动更新一次，已经完全够用。如果你某天想在手机上点一下按钮**立刻强制云端重新抓取**：
1. 在 GitHub 右上角头像 → `Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token`。
2. `Repository access` 选择 **`Only select repositories`**，只勾选你的 `my-iptv` 仓库。
3. 在 `Repository permissions` 中仅将 **`Actions`** 设为 **`Read and write`**，生成并复制 Token。
4. 打开伴侣页底部的 **`4. 仓库与一键云端刷新设置`**，粘贴 Token 保存（只存在你手机本机浏览器的 `localStorage`，不上传任何第三方服务器）。以后点 **「立即刷新云端源」** 即可在 30 秒内拿到全新源。

---

## 本地测试与可选内地真机验活

如果你想在自己 Windows 电脑上先测试或针对你家当前网络实测每条直播流是否能连上：

```powershell
# 1. 使用离线测试固件运行单元测试
python -m unittest discover -s tests -v

# 2. 在国内电脑本地直接拉取并开启实机连通性检测（--check）
python scripts/build_playlist.py --check
```

> ⚠️ **注意**：`--check` 仅建议在国内自己电脑运行时使用，**不要**在 `.github/workflows/update.yml` 中启用 `--check`，因为 GitHub Actions 服务器在海外，无法访问中国内地运营商的 IPv6 组播/单播直播地址，会导致误删可用频道。
