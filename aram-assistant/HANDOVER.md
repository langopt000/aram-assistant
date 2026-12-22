# ARAM 海克斯大乱斗实时助手 · 交接文档

> 项目目录：`E:\78zaoCoding\Code_LANG\aram-assistant`（2026-11-10 从 WorkBuddy 临时会话目录迁移至此）
> GitHub：`https://github.com/langopt000/aram-assistant`（子目录 `aram-assistant`）
> 文档日期：2026-11-10 · 数据版本：ARAMKit v16.22（2026-11-09，高分段 4,297,659 场）
> 技术栈：Python 3 标准库 + 单页 HTML/CSS/JS，零第三方依赖、零 npm 包、零 Electron

---

## 1. 这个项目做什么

一个本地运行的 LoL 海克斯大乱斗（ARAM Mayhem）辅助浮窗，数据取自 `aramkit.cn` 同源的公开统计，满足以下需求：

| # | 需求 | 实现 | 数据来源 |
|---|---|---|---|
| 1 | 英雄选择时给出每个英雄的排行和胜率 | LCU 读取共享备选席 `benchChampions`，列出排名/梯队/胜率/选取率并按胜率排序 | `champion-rankings.json` |
| 2 | 海克斯出现后显示选取率、胜率、评级 | 屏幕 OCR 识别三选一卡牌 + 模糊匹配；展示全局胜率/选取率/梯队/稀有度、**本英雄搭配胜率与 ±pp**、**第 N 次阶段胜率与阶段排名**、**与已选海克斯的组合胜率**、卡牌原文说明、综合推荐分 | `augment-rankings.json`（含 `stages.1~4`）+ `champion-details/{id}.json` + `resources/augments.json` |
| 3 | 结合当前海克斯推荐出装与顺序 | 按已选海克斯切换专属样本，输出「出门装 → 鞋子 → 第 1/2/3 件 → 后续成装」 | `champion-details/{id}-single-augments.json` |
| 4 | 出装要跟着敌方阵容走 | 由敌方英雄职责 + 已买装备推断物理/法系/坦克/回复/堆抗性，折算为装备加分并给出针对性备选；加成原因标在装备后面 | `resources/items.json`（categories + tooltip）+ `item-rankings.json` |
| 5 | 对局中知道「下一件买什么」 | 读 Live Client Data 的己方装备，按实际已出成品数推进到下一件；排除已买与重复鞋子后，列出这一件胜率最高的 3 个 | `item-rankings.json` + `champion-details/{id}.json` 的 `items.slots` + 购买路线 |

**合规性**：只读 Riot 官方本地接口（LCU、Live Client Data）与自身屏幕；不读游戏内存、不注入进程、不修改游戏文件、不自动化输入。仍属第三方软件，Riot 不公布批准名单，使用前需自行确认所在服务器规则。

---

## 2. 快速开始（接手人第一步）

### 立刻看到浮窗
双击桌面 **`ARAM-Assistant-Launch.bat`**（已放好）。
它会：确保守护在跑 → 启动本地服务 → 弹出置顶浮窗 → 打印窗口矩形。
看到 `确认：浮窗已在屏幕内` 即成功。黑色控制台窗口可以关掉，服务和浮窗继续运行。

- 控制台（完整版）：`http://127.0.0.1:8765/`
- 浮窗地址：`http://127.0.0.1:8765/?overlay=1`
- 自检接口：`http://127.0.0.1:8765/api/diagnose`

### 浮窗形态
- **默认收起**：右上角一条 `260×92` 小胶囊，显示「英雄 · N 个海克斯 · 已选 N」，点「展开」才变成 `400×820` 完整面板，点「收起」回去。
- **智能展开（默认开）**：对局中平时保持小胶囊，只在「海克斯三选一出现」或「商店打开」时自动展开成完整面板；离开商店、选完海克斯后自动收回胶囊。英雄选择阶段仍照旧自动弹出（备选席排行就是要在这时看）。
- 完整面板只显示三大信息块；自检、设置、日志在浮窗里自动隐藏（控制台里可见）。
- 位置可切左/中/右（默认右，避开中央卡牌区）；透明度、点击穿透可调。
- 卡牌在浮窗里压缩为：名字+首选徽章 / 三列指标 / 2 行说明 / 组合协同 / 推荐条 / 一键选取；说明与解释行在紧凑模式下隐藏，避免超过 820px。
- 展开态预览：`data/preview_overlay.png`（整页）、`data/preview_build.png`（出装区特写）；控制台预览：`data/preview.png`。

### 开机自启 / 取消
- 安装：`setup_autostart.bat`（也可重新绑定）
- 取消：`remove_autostart.bat`
- 写入位置：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` 下
  `ARAM-Mayhem-Assistant.vbs`（隐藏窗口，主）与 `ARAM-Mayhem-Assistant.cmd`（不依赖脚本宿主，备用）
- 两者由单实例锁去重，启动的都是 `watcher.py`。

> **重要**：由 AI 会话/沙箱里启动的后台进程会被会话结束时回收，服务无法由助手长期保持。必须由用户从桌面双击一次，或重启登录由启动项拉起。这是排查"看不到浮窗"时第一件要确认的事。

---

## 3. 架构与数据流

```
ARAMKit 公开 JSON (data.aramkit.cn)
        │  datafeed.py（版本发现 / 磁盘缓存 / 中英名称资源）
        ▼
   Engine（engine.py）
   ├─ 英雄/海克斯评级加权（组合样本 + 第 N 次阶段 + 与已选海克斯的成对组合）
   ├─ 敌方阵容画像（职责 + 已买装备）→ 装备加减分与克制备选
   └─ 按海克斯合并出装顺序 + 当前装备核对（按实际成品数推进下一件 / 胜率前三）
        ▲
        │  app.py（HTTP 服务 127.0.0.1:8765 + 后台线程）
        ├── league.py ── LCU (端口由 lockfile/日志发现) + Live Client Data (2999)
        ├── vision.py ─ GDI 截屏（判卡时聊天区/浮窗涂黑）→ 常驻 PowerShell OCR worker（行级字高/坐标，崩溃自动重建）→ 判卡前置过滤（字高门槛 + 聊天行 + 横向离散）→ 模糊匹配（含差一字近精确档）；`detect_shop` 用关键词判断商店是否打开；`detect_chat`+`parse_chat_picks` 读聊天「已选择了X」广播自动记录本人已选海克斯（排除他人名字）
        ├── window.py ─ Edge/Chrome --app 无边框窗 + Win32 置顶/透明/穿透；`is_game_foreground` 前台守卫
        └── watcher.py ─ 检测客户端进程，监管服务
        ▼
   ui/index.html（单页控制台 / 浮窗，轮询 /api/state）
```

后台线程：`poll_loop`（1.2s，游戏状态 + 智能展开判定）、`ocr_loop`（0.5s tick；海克斯 2.0s、商店 2.0s、聊天 3.0s 到期才识别）、`topmost_loop`（0.3s，重新置顶）、`watcher` 独立进程（5s）。OCR 走常驻 worker（`ocr.ps1 -Server`），不再每帧冷启动 powershell；第十五轮起放大 3 倍并切块，1440p 取景框（2150×864 → 2 块）单帧约 0.7~1.0s。

**出网与图标（第十五轮）**：
- 所有出网请求都走 `datafeed._open(url, headers, timeout)`。Windows 上 Python 会沿用系统代理（Clash 等工具写进注册表的那个）；代理端口没人听时带代理的请求在连接层直接被拒，`_open` 自动改直连重试一次，成功后 10 分钟内直连（`_direct_until`）。到期后**不是**直接让业务请求去撞代理，而是先由一个线程做 ≤1.5s 的 TCP 端口探测（`_window_expired` / `_proxy_alive`）：端口活着就恢复经代理，否则续期直连。代理被拒是秒级失败，黑洞型代理（端口不回包）则由这个探测兜住，并发请求不会各等一次超时。
- 图标（英雄/海克斯/装备）不再由浮窗浏览器直连 `data.aramkit.cn`，而是 `GET /api/icon?u=<编码后的图标地址>` 由本地服务转发，并落盘到 `data/cache/icons/`（文件名 = 地址的 sha1）。图片地址自带内容哈希，缓存永久有效；上游失败且有旧缓存时返回旧缓存。只接受 `https://data.aramkit.cn/assets/` 下的地址，这个口子不会变成通用代理。
- 回退事件（「系统代理 X 不可达，改为直连」等）进 `data/assistant.log`，并在 `/api/diagnose` 的「外网连接」项里显示当前走直连还是经代理、图标已缓存多少张。

**智能展开状态机**（`app.py` → `_decision_token` / `_apply_smart_visibility`）：
- 决策 token：`bench`（英雄选择阶段）、`offer:<本轮全部卡 id>`（3/4 张，卡面 10s 内见过）、`shop:<第几次商店>`（商店 4.5s 内命中过）；空串 = 无决策。
- 只有 token 变化才动窗口（`setCollapsed`），避免识别抖动导致面板反复伸缩。
- 只在 `ChampSelect / InProgress / GameStart / Reconnect` 生效，且**只在游戏窗口位于前台时**才动作：点浮窗/切浏览器时状态冻结，不会把面板顺手收走。
- 用户在决策时刻手动收起/展开会写入同一份状态，本决策时刻内不再自动纠正；下一次决策/下一局重新接管。
- 商店识别与海克斯识别解耦：即使关掉「海克斯 OCR」，只要智能模式开着，仍会做商店识别。

---

## 4. 文件清单

| 文件 | 职责 |
|---|---|
| `app.py` | HTTP 服务、状态机、所有 API、控制动作、`/api/diagnose`；阶段推断（已选数量+1，可手动覆盖） |
| `datafeed.py` | ARAMKit JSON 客户端：版本发现、缓存、进程内 TTL memo、名称/图标/装备类别与说明文本、索引；出网统一入口 `_open`（系统代理失效自动直连 + 到期探测）；图标磁盘缓存 `fetch_icon` / `is_icon_url` |
| `engine.py` | 海克斯评级（组合/阶段/协同）、敌方阵容画像、出装排序、各件位胜率排行与序贯推荐、实时装备核对、搜索 |
| `league.py` | LCU 连接（多路径凭据发现）、Live Client Data |
| `vision.py` | GDI 抓屏、PNG 编码、Windows OCR（含行级字高/坐标）、`match_augments` 模糊匹配、判卡前置过滤（`split_offer_lines` 字高门槛 + `is_chat_line` 聊天行）、聊天选取广播解析（`parse_chat_picks`，按召唤师名/英雄名归属本人并排除他人名字） |
| `ocr.ps1` | PowerShell WinRT OCR（优先中文识别器）；默认放大 3 倍后按上限切块分别识别再合并（`Invoke-Ocr`）；`-Server` 常驻模式：stdin 逐行请求、单行 JSON 响应，WinRT 只加载一次 |
| `window.py` | 浮窗创建/摆位/折叠/置顶/透明度/点击穿透 |
| `portguard.py` | 端口归属探测（`probe`：free / self / foreign，靠 `/api/health` 的 `app` 身份标记判定）+ 独占绑定（`ExclusiveHTTPServer`，Windows 上 `SO_EXCLUSIVEADDRUSE`）；`make_server()` 被占时抛 `PortBusy`，绝不静默共存 |
| `watcher.py` | 常驻守护、单实例锁(8766)、服务保活、日志 |
| `show_overlay.py/.bat` | 一键唤起（服务 + 浮窗 + 守护），打印窗口矩形 |
| `selfcheck.py` | 一键体检（只读）：服务/数据/浏览器/中文 OCR/客户端/浮窗/联网 7 项，每项不通过给「怎么办」，结尾提示截图回传；发行包里配 `体检.bat` |
| `setup_autostart.py/.bat` | 安装开机自启并立即启动守护 |
| `remove_autostart.py/.bat` | 移除启动项并停止守护 |
| `autostart.vbs` / `autostart.cmd` | 登录时启动项模板 |
| `start.bat` | 手动启动完整控制台（端口占用时直接打开已有页面） |
| `ui/index.html` | 全部 UI（内嵌离线演示数据 `DEMO_STATE`） |
| `data/config.json` | 用户配置（见第 8 节） |
| `data/cache/*.json` | 下载缓存（离线可回退） |
| `data/cache/icons/` | 图标磁盘缓存（`/api/icon` 转发时写入，文件名 = 图标地址的 sha1） |
| `data/watcher.log` | 守护日志 |
| `data/assistant.log` | 服务日志落盘（自限 200KB）：重启后历史还在，供外部监视/事后排查 |
| `data/watcher.stop` | 存在时守护优雅退出 |
| `HANDOVER.md` | 本文档 |

---

## 5. 数据源（最重要的技术发现）

站点是 Nuxt 预渲染 HTML，`?dataset=high` 只在客户端生效，抓 HTML 拿不到高分段数据。真实数据源是前端消费的公开静态 JSON：

- 基址：`https://data.aramkit.cn`
- 版本清单：`data/versions.json` → `latest` / `versions[].dataPath` / `resourcePath` / `dataDate` / `allMatches` / `highMatches`
- 统计：`{dataPath}/stats/{all|high}/…`
  - `champion-rankings.json`、`augment-rankings.json`（含 `stages.1~4`）、`item-rankings.json`
  - `champion-details/{id}.json` → `champion / summoners / skills / augments / augmentCombinations / items / builds`
  - **`champion-details/{id}-single-augments.json`** ← 按单个海克斯拆分的出装，是需求 3 的核心
  - `augment-details/{id}.json`
- 中文资源：`{resourcePath}/zh-CN/resources/{champions|augments|items|archetypes|roles}.json`
  （同时抓 `en-US` 的 augment 名做 OCR 别名，兼容英文客户端）
- 图标：资源里的 `icon` 字段拼 `https://data.aramkit.cn/`
- **传输编码（第十八轮踩坑）**：CDN 自 2026-12 起**无视 `Accept-Encoding`**，按文件强制返回 `zstd`（排行/详情）或 `br`（部分 `champion-details/*-single-augments.json`）。请求头里写 `gzip` / `identity` / 空都一样。`_http()` 必须按响应头 `Content-Encoding` 分派 gzip / zstd / br，缺库时抛带 `pip install` 指引的错（`zstandard`、`brotli`；Python 3.14+ 可退标准库 `compression.zstd` / `compression.brotli`）。发行包的嵌入式 runtime 是 3.11，需把 cp311 的 `.pyd` 放进 `runtime/Lib/site-packages/` 并在 `python311._pth` 追加一行 `Lib/site-packages`。
  症状很有迷惑性：解码失败信息是 `'utf-8' codec can't decode byte 0xb5 in position 1`（zstd）或 `0xa3`（br），看起来像编码问题，其实是压缩没解。旧磁盘缓存未过期时一切正常，**缓存一过期就大面积变空**（出装步骤 0 条、`items`/`builds` 全空），所以是「用着用着突然没了」而不是启动就坏。
- 缓存：按 URL 的 SHA1 存 `data/cache/`，排行 6h、详情/资源 24h、版本 12h；断网时回退过期缓存。
  另有一层**进程内 memo**（`fetch_json` 的 `_MEM`）：TTL 内直接返回已解析对象。加它是为了让 1.2s 轮询不必反复 `json.loads` 1.6MB 的英雄详情。

进阶字段（做阵容/阶段/说明功能时用得到）：
- `resources/items.json`：每件装备有 `categories`（`Armor` / `SpellBlock` / `Damage` / `SpellDamage` / `LifeSteal` / `ArmorPenetration` …）、`tooltip.blocks[].spans[]`（富文本说明）、`priceTotal`、`isFinal`、`acquisition`。
  「重伤」没有独立 category，只能从 tooltip 文本里找。
- `resources/augments.json`：`tooltip` 富文本 → 选卡时的卡牌原文说明。
- `champion-details/{id}.json` → `augmentCombinations[]`：`{augmentIds:[a,b], winRate, sampleCount}`，**只有成对样本**，没有 3 个以上的组合。
- `champion-details/{id}.json` → `items.filtered.slots{"1".."6"}`：本英雄每个件位的装备样本，用于「下一件」胜率前三与克制备选。

`champion-details/{id}-single-augments.json` 的结构要点：
```
builds[]: {augmentId, sampleCount, pickRate, archetypes[]}
  archetypes[]: {key, winRate, profiles[]}
    profiles[]: {itemSet[], winRate, pickRate, routes[]}
      routes[]: {purchaseOrder[], starters[], boots[], laterItems[]}
items[]: {augmentId, all[], slots{"1".."6"}}
```
`purchaseOrder` 就是真实购买顺序；`slots` 用于给「第 N 件」备选排序。多个已选海克斯按样本量加权合并。

---

## 6. 客户端接入（国服 WeGame 版坑）

WMI 读 `LeagueClientUx.exe` 的 `CommandLine` / `ExecutablePath` 常返回空（权限受限），且 `lockfile` 可能是 0 字节。`league.probe()` 依次尝试：

1. WMI 命令行里的 `--app-port` + `--remoting-auth-token`
2. `winreg` 读 `HKCU\SOFTWARE\Tencent\LOL InstallPath`（及 Riot 版注册表）→ 找 `lockfile`
3. 扫描 `LeagueClient\*LeagueClientUx.log`，日志首行含完整启动参数
4. 每组候选都用 `/lol-gameflow/v1/gameflow-phase` 实际验证，成功才采用；`source` 记为 `wmi/lockfile/log`

实测本机：端口 `7686`、来源 `log`、阶段 `InProgress`、英雄 `乌迪尔`。

- LCU：`https://127.0.0.1:<port>`，Basic 认证 `riot:<token>`，自签证书需 unverified context
- 英雄选择：`/lol-champ-select/v1/session` → `benchChampions` / `myTeam` / `localPlayerCellId`
- 阶段：`/lol-gameflow/v1/gameflow-phase`
- 对局：`https://127.0.0.1:2999/liveclientdata/allgamedata` → `allPlayers`（英雄名、装备、阵营）

> Riot 的接口**不暴露海克斯卡牌**，这是必须走屏幕 OCR 的原因（商业插件同理）。
> 但聊天会广播「某某 (英雄) 已选择了XX」——`autoRecord` 据此自动记录本人已选海克斯，无需手动点「选这个」。

---

## 7. 浮窗实现要点

- Edge/Chrome `--app` 无边框窗口，独立 `--user-data-dir`（每次新目录，避免单例锁把请求转给旧实例后静默退出）。
- **DPI**：`GetDeviceCaps(LOGPIXELSX)/96` 得到缩放（本机 125%）；Chromium 的 `--window-size/position` 用逻辑像素需除以 scale，Win32 `SetWindowPos` 用物理像素。
- **64 位句柄**：`HWND_TOPMOST` 必须是 `ctypes.c_void_p(-1)`，直接传 int `-1` 会被截成 `0xFFFFFFFF` 导致 `SetWindowPos` 静默失败（曾导致浮窗永远被游戏盖住）。模块级已声明 argtypes。
- **置顶**：`attach_to_game()`（`GWLP_HWNDPARENT` 附属到 `RiotWindowClass`）+ `keep_on_top()`，由 `topmost_loop` 每 0.3s 重新置顶；必要时把游戏窗口从 TOPMOST 降级。
- **折叠**：`set_collapsed()` 改窗口尺寸（收起 260×92 / 展开 400×820），右边缘固定。
- **OCR 与浮窗互不干扰**：识别区默认 `[0.18, 0.14, 0.58, 0.60]`，右边界 0.76；浮窗在最右 0.84 之后，不会被 OCR 读到自己的文字。
- 点击穿透：`WS_EX_TRANSPARENT`；透明度：`WS_EX_LAYERED` + `SetLayeredWindowAttributes`。

---

## 8. 配置（`data/config.json`）

| 字段 | 默认 | 说明 |
|---|---|---|
| `dataset` | `high` | `high` 高分段 / `all` 全分段，对应站点 URL 参数 |
| `ocrEnabled` / `ocrInterval` | `true` / `2.0` | OCR 开关与轮询秒数 |
| `region` | `[0.08,0.14,0.84,0.60]` | 屏幕比例 `(x,y,w,h)`，覆盖三/四张卡名；聊天区与浮窗在截屏时涂黑 |
| `opacity` | `0.92` | 浮窗整体透明度 |
| `clickThrough` | `false` | 鼠标穿透（开启后浮窗本身不可点，需在控制台关） |
| `theme` | `dark` | `dark` / `light` |
| `autoOpenBrowser` | `true` | 手动 start.bat 时自动开浏览器 |
| `autoOverlay` | `true` | 进入选人/对局自动弹浮窗 |
| `autoCloseOverlay` | `false` | **默认不自动关**，避免 LCU 抖动导致"弹一下就没" |
| `smartShow` | `true` | 智能展开：只在海克斯选取 / 商店打开时展开，其余时间收成胶囊 |
| `shopRegion` | `[0,0.02,0.72,0.18]` | 商店识别区域（屏幕比例，框商店顶部标签/搜索栏），控制台可调 |
| `shopInterval` | `2.0` | 商店状态识别间隔（秒） |
| `shopGrace` | `4.5` | 商店看不见后仍算"在商店"的宽限，避免翻页/动画时误收 |
| `offerGrace` | `10.0` | 海克斯卡面消失后仍算"在选海克斯"的宽限 |
| `offerMinTextH` | `0.011` | 判卡最小字高（屏幕高度比例，1440p≈16px）：低于它的行不参与判卡，挡住聊天/计分板小字误读。卡牌漏识别时调到 `0.008` |
| `autoRecord` | `true` | 聊天「已选择了X」广播自动记入已选海克斯（只记本人，浮窗标「自动」） |
| `chatRegion` | `[0,0.55,0.32,0.22]` | 聊天识别区域（屏幕比例，框左下聊天框），控制台可调 |
| `chatInterval` | `3.0` | 聊天识别间隔（秒） |
| `overlayPosition` | `right` | `left` / `center` / `right` |
| `overlayWidth` / `overlayHeight` | `400` / `820` | 展开态物理像素 |
| `overlayCollapsed` | `true` | 默认收起成小胶囊 |

> 海克斯「第几次」默认自动推断（已选数量 + 1，上限 4），控制台可手动指定；手动值**不写盘**，服务重启后回到自动，避免下一局沿用错阶段。

---

## 9. HTTP API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/` | 控制台 / 浮窗页面 |
| GET | `/api/state` | 全量状态（英雄、备选席、候选海克斯、已选、出装、日志、配置、浮窗矩形） |
| GET | `/api/search?q=&kind=champion\|augment` | 手动搜索 |
| GET | `/api/diagnose` | 7 项自检（守护/服务/客户端进程/LCU/LiveData/浮窗/外网连接），附 `hint` |
| GET | `/api/icon?u=<图标地址>` | 图标转发 + 磁盘缓存（见第 3 节）。命中缓存不碰网络；`Cache-Control: max-age=604800`。非数据源站 `/assets/` 地址一律 404，上游取不到且无缓存回 502 |
| GET | `/api/health` | 健康检查 |
| POST | `/api/control` | `{"action":..., "value":..., "fromUser":...}` |
| POST | `/api/ocr` | 立即识别一次（多帧投票口径，画面里没有卡名命中时同步清掉陈旧卡面） |
| POST | `/api/refresh` | 重新同步数据并立即识别一次屏幕 |

`control` 动作：`setChampion`、`clearManual`、`addAugment`、`removeAugment`、`clearAugments`、`setStage`（0=自动，1~4=手动）、`setDataset`、`setOcr`、`setRegion`、`setTheme`、`setOpacity`、`setClickThrough`、`setAutoOverlay`、`setSmartShow`、`setShopRegion`、`testShop`、`setAutoRecord`、`setChatRegion`、`testChat`、`setArchetype`（value=流派 key，空串=自动）、`setOverlayPosition`、`setCollapsed`、`launchOverlay`、`testOverlay`、`closeOverlay`、`redetect`、`refresh`、`quit`（关浮窗并干净退出服务，供发行版「退出助手.bat」用）。

`/api/state` 里与新增功能相关的字段：
- 顶层 `stage` / `stageMode`：当前第几次海克斯、是否手动指定。
- `smartShow` / `decision`（`bench`/`offer`/`shop`/空）/ `overlayCollapsed`（当前实际折叠态）/ `overlayCollapsedPref`（用户偏好）。
- `candidates[]`：除原有胜率/评级外，新增 `description`（卡牌原文）、`stageWinRate` / `stageRank` / `stageOk`、`synergyWinRate` / `synergyPartner` / `synergyDelta`、`scoreBase` / `scoreStage` / `scoreSynergy`。
- 商店识别：`shopOpen`、`shopHit`（命中的关键词）、`shopText`（OCR 原文，调试用）、`shopError`、`shopRegion`。
- 聊天识别：`autoRecord`（开关）、`chatRegion`、`chatText`（OCR 原文，调试用）、`chatError`；`selectedAugments[].auto` 标记该已选是否来自聊天广播自动记录。
- 识图统计（第十一轮）：`ocrMeta`（`lines` 行数 / `kept` 判卡行数 / `maxH` 最大字高 / `minH` 门槛 / `chat`·`stack` 挡掉行数 / `dropped[]` 被挡掉的海克斯名与原因 `chat|small|stack`）、`offerMinTextH`（门槛像素）、`ocrAge`（距上次判卡识别的秒数，未识别过为 null，供监视识别停摆）。
- `build`：新增 `profile`（敌方画像与建议）、`next` / `owned` / `offPlan` / `progress`（实时装备核对）、`slotRanking`（各分件位置候选）、`picks`（按实际已出成品数推进的下一件前三）、`counters[]`（针对性备选）。`picks` 规则：已出成品数（`final && acq=shop && price>=900`，含成装鞋）决定「第 N 件」；排除已买、样本 <800、非商店成品、已有鞋子时的其它鞋；按原始胜率排序；`route` 标记表示真实购买路线里紧随已出装备的接法，仅作标签、不改排序。


---

## 10. 踩过的坑与修复记录（高价值）

| 现象 | 根因 | 修复 |
|---|---|---|
| 高分段数据抓不到 | Nuxt 预渲染，`dataset` 客户端生效 | 改用官方 JSON 端点 |
| LCU 连不上（国服） | WMI 命令行读不到、lockfile 空 | 注册表定位 + 客户端日志解析 + 实际请求校验 |
| 浮窗完全不出现 | `CREATE_NO_WINDOW` 把 Chromium 主窗口一起隐藏 | 启动 Edge 时去掉该 flag |
| "已打开"却没窗口 | `_find_hwnd` 里 `append(a,b)` 两个参数，ctypes 回调异常被吞 | 改成 append 单个 tuple，按 PID+可见+尺寸匹配 |
| 窗口跑到屏幕外 | 125% DPI，Chromium 逻辑像素 vs Win32 物理像素 | `dpi_scale()` 换算 |
| 浮窗被游戏盖住 | **64 位 `HWND_TOPMOST=-1` 被截断**，`SetWindowPos` 静默失败 | `c_void_p(-1)` + 显式 argtypes + 0.3s 高频置顶 |
| 弹一下就消失 | LCU 探测抖动 → phase 瞬间 `None` → `autoCloseOverlay` 立即关窗 | 默认不自动关 + 15s 宽限 + 守护保活 |
| 服务/守护莫名消失 | AI 会话沙箱回收后台进程 | 用户从桌面双击启动；开机自启项接管 |
| 紧凑模式右侧被裁 | 400 物理像素 = 320 CSS 像素，行内列过多 | 梯队+胜率内联到名字后，按钮移到卡片底部 |
| Edge 单例锁导致新进程退出 | 复用 profile 残留锁 | 每次独立 profile，清理 1 天前旧目录 |
| 克制备选推「金铲铲 / 虚空献祭」 | 这类 ARAM 条件装备（6000 金、`acquisition=conditional`）胜率高但不是常规出装 | 过滤 `isFinal && acq=="shop" && price>=2000`，并优先用本英雄自己的装备样本 |
| 已买的散件仍显示「未买」、下一件还是散件 | 只把 `isFinal` 装备算「已有」 | 进度按实际购买 id 判断；「计划外」只算非鞋子成品 |
| 鞋子被推荐成「不买鞋子」 | 数据里 `id 0`（无鞋）确有 ~60% 胜率与高选取率，不是 bug | 保留该选项，仅把名字显示为「不买鞋子」 |
| 页面越用越吃 CPU | 每 1.2s 轮询都重新 `json.loads` 排行榜与 1.6MB 英雄详情 | `fetch_json` 加进程内 TTL memo（已解析对象直接复用） |
| 窄浮窗里装备名被拆成两行 | `.it` 默认按字符换行 | `.it{white-space:nowrap}`，靠 `.its` 整块换行 |
| 三海克斯组合查不到胜率 | 数据只有 `augmentCombinations` 的成对样本 | 只对「已选 1 个 + 本张卡」做组合加成，3 个以上不臆造 |
| 浮窗把浏览器里的「搜索」当成商店打开 | 截屏抓到的是前台浏览器，不是游戏 | `window.is_game_foreground()`：前台不是 `RiotWindowClass` / 标题不像 LoL 时，OCR 与智能折叠全部跳过 |
| 点浮窗时面板莫名收起 | 浮窗成了前台窗口，智能判定以为「离开了游戏」 | 非游戏前台时智能状态冻结，不改窗口、不改 token |
| LCU 抖动导致刚弹出就被收成胶囊 | phase 瞬间 `None` 被当成离开对局 | 仅在 `autoCloseOverlay` 且 `None` 持续 >15s 才清识别状态并关窗 |
| 聊天框里别人的海克斯被当成我的三选一 | 名字与卡牌名**完全同字**，旧口径只看文本（0.95 分档容许 3 个多余字符），第十轮多帧投票还会把不同帧的两条广播合并成 2 张卡 | 第十一轮：字高门槛 + 横向离散（同列竖排整组丢）+ 聊天行过滤，见 `vision.split_offer_lines` / `OFFER_MIN_SPREAD` |
| 同英雄对阵时对手的选取被记成我的 | 归属只看英雄名/称号，ARAM 可能双方同英雄 | `parse_chat_picks(..., others=...)` 传入其它玩家召唤师名，行内出现别人名字直接跳过 |
| 改完 `ocr.ps1` 后 OCR 全空但没报错 | UTF-8 无 BOM 的 .ps1 被 PS 5.1 按 GBK 解析，中文注释吞掉行尾换行使 `try {` 丢失 → ParserError 只打到 stderr | 脚本加 UTF-8 BOM；`_run_ps` 在 stdout 为空且非零退出时回显 stderr |
| 识别慢、错一字永不弹、聊天字号调大仍误读 | 每帧 powershell 冷启动 + 旧节拍 3.5s；错一字混合分 ~0.71 低于投票门槛 0.8；识别区与聊天区左下重叠，横向离散只查帧内 | 第十二轮：常驻 OCR worker（~0.25s/帧）+ 节拍 2.0s；差一字 0.85~0.88 进多帧投票；聊天区截屏涂黑 + 跨帧横向离散 |
| 点「刷新」后不识别、不主动识别、点「立即识别」没反应 | 刷新先置 `ready=False` 再联网同步，同步失败（网络抖动）就永久卡在未就绪：自动识别停摆、手动识别回「数据尚未就绪」；UI 又把错误响应静默吞掉 | 第十三轮：同步失败但已有旧数据时保持就绪；刷新改为先识别再同步；按钮失败必弹提示；日志落盘 `data/assistant.log` |
| 选卡画面在，卡名却一张都读不出 | Windows OCR 对整图尺寸敏感（机制是推断，见下）：同一个取景框 1485 宽时放大 2 倍（2970 宽）能读，第十四轮加宽到 2150 后放大 2 倍是 4300 宽，33 帧只读出 4 个卡名，读出来的效果和没放大一样。本机 `MaxImageDimension` 报 10000，所以不是报错上限的问题；能解释全部对照数据（2970 正常 / 4300 退化 / 3225 正常）的推测是引擎对超大图会内部缩小，但没有直接验证 | 第十五轮：放大 3 倍（卡牌字约 80px 高，33/33）并按 `min(4000, MaxImageDimension)/scale` 切块、重叠 1/4、贴边半行丢弃、重叠区按位置去重。分块同时保证在 `MaxImageDimension` 较小（如 2600）的 Windows 版本上也不会超限 |
| 浮窗图标整面空白，且启动「正在同步」要等 68 秒才就绪 | **环境问题**：Windows 系统代理指向 `127.0.0.1:7897`（Clash）但 Clash 没在运行。浮窗的外链图片请求全被秒拒；Python 的 urllib 在 Windows 上也沿用系统代理，`fetch_json` 每个文件都要重试到超时才回落旧缓存。`127.*` 在代理例外里，所以页面本身能打开，只有外链挂 | 代码侧兜底（不改用户系统设置）：`datafeed._open` 连接层失败自动直连 + 到期 TCP 探测；图标改走本地 `/api/icon` 转发并落盘，浮窗不再依赖浏览器的代理状态。根因仍要用户自己处理：开 Clash 或在系统设置里关掉代理 |
| 代理失效回退直连后，第二次尝试仍连到坏代理 | urllib 的 `ProxyHandler.proxy_open` 会**原地改写**请求对象（`host` 换成代理、补隧道目标），复用同一个 `Request` 直连等于又走了一遍代理 | `_open(url, headers, timeout)` 每次尝试都新建 `Request`，不接收外部传进来的请求对象 |
| 直连期到期后首个请求卡满超时（黑洞型代理） | 到期后直接让业务请求去撞代理，端口不回包就等满 25s（图标 10s），并发的一批图标各等一次 | `_window_expired`：到期后单线程做 ≤1.5s TCP 端口探测，其余请求等探测结果；8 个并发图标请求从 8×10s 降到 1.7s |
| **浮窗里显示的是完全不相干的网页（LOTUS 汽车 3D 展示）** | **端口被别的程序抢占**：`app.py` 用 `ThreadingHTTPServer`，Python 的 `HTTPServer` 默认 `allow_reuse_address = 1` → Windows 上等于 `SO_REUSEADDR`，**允许另一个进程同时绑定同一端口而不报错**。Trae 的 AI 助手先起了 `python -m http.server 8765`（临时目录里的 LOTUS 展示页），`app.py` 照样"启动成功"，但所有请求都被对方接走；`watcher` / `show_overlay` 探测 `/api/health` 拿到 404 又误判"服务没起来"，而进程还活着所以不重启 → 全程静默卡死、零提示 | 第十七轮：新增 `portguard.py`。① `/api/health` 返回 `{"ok":true,"app":"aram-assistant"}` 作为身份标记，`probe()` 据此区分 free / self / foreign（不看"端口有没有人应答"，静态服务器对未知路径就是 404）；② `ExclusiveHTTPServer` 关掉 `allow_reuse_address` 并设 `SO_EXCLUSIVEADDRUSE`（两者互斥，必须都改），被占时 `make_server()` 抛 `PortBusy`；③ `app.py` 启动先探测，是自己的实例就开控制台、是别人的程序就明确报错退出（退出码 3）并写 `data/port_conflict.log`；④ `watcher` 遇到 foreign 只提示一次、不再每 5 秒刷 `app.py` 进程；⑤ `show_overlay` / `selfcheck` 改用 `probe()`，不再把别人的服务误报成"助手正在运行" |

---

## 11. 已知限制

1. **服务必须由用户桌面会话启动**（双击 `ARAM-Assistant-Launch.bat`）；AI 会话内启动的进程会被回收。
2. **全屏独占 / 全屏优化**可能仍压住浮窗。高频置顶已加；若仍无效，把 LoL 视频设置改「窗口化」，或对 `League of Legends.exe` 禁用「全屏优化」。
3. **OCR 依赖 Windows 中文识别器**（`ocr.ps1` 优先选 `zh*`），识别不准可在控制台微调 `region` 后点「立即识别」验证；也可用「手动添加海克斯」兜底。
4. 大厅/主页面按设计**不弹浮窗**，仅 `ChampSelect` / `InProgress` 等阶段自动弹。
5. **商店状态没有官方接口**：LCU 与 Live Client Data 都不暴露「商店是否打开」，只能屏幕 OCR 关键词（商店/推荐装备/全部装备/已购/购买/出售/搜索）。区域或分辨率差异导致识别不到时，在控制台调 `shopRegion` 后点「商店识别测试」；识别不到只会表现为「不自动展开」，不影响其它功能。
5. Edge 冷启动偶发找不到窗口句柄（等待已放宽到 25s，失败会清理半开进程），再点一次「展开」或重新双击启动器即可。
6. 评级与出装评分是**加权排序**，不改变原始胜率；样本量小的组合会降权，但不代表因果。
7. `schtasks.exe` 在本环境被安全策略禁用，未使用计划任务方案；开机自启走 Startup 文件夹。
8. **敌方阵容是启发式画像**：靠英雄职责 + 已买装备类别推断物理/法系/坦克/回复，敌方装备还没成型时会偏；由此产生的加分与「针对性备选」属经验建议，不是胜率因果（平均胜率偏低也正常）。
9. **组合加成只有成对样本**（`augmentCombinations`），已选 2 个以上海克斯时只能取「本张卡 + 其中 1 个」的最高组合，不做三件以上的臆造。
10. **阶段默认按「已选数量 + 1」推断**：OCR 漏识别或手动加错会让阶段偏移，控制台可手动指定 1~4。
11. **智能展开依赖屏幕识别**：识别间隔 2s，关闭商店后最多约 6s 才收回胶囊；海克斯卡面消失后最多约 10s 收回。属有意留的宽限，避免翻页/动画时反复伸缩。
12. **自动记录已选依赖聊天可见**：游戏设置里关掉聊天显示、或广播已淡出时记不到；默认 `chatRegion` 按 1440p 左下聊天框取，其它分辨率微调后用「聊天识别测试」验证。记不到时手动添加兜底，功能不受影响。
13. **判卡字高门槛是按 1440p 实测定的**（HUD/聊天小字 10.5~14px，门槛 16px）。若改了分辨率或游戏 UI 缩放到卡牌标题也低于门槛，会表现为「卡面在但不弹」，控制台 `[忽略]` 行能直接看到，把 `offerMinTextH` 调到 `0.008` 即可。
14. **`region` 要覆盖本轮全部卡名**：三选一/四选一都按横向卡位判定；旧默认只框中央三张，四张时外侧标题会被裁掉。当前默认 `[0.08,0.14,0.84,0.60]`，助手浮窗会另外涂黑，避免读自己的界面。
15. **OCR 分块只在 1440p（2560×1440、125% 缩放）上验证过**。取景框 2150×864 → 2 块，单帧 0.7~1.0s。用 1.8 倍放大模拟 4K 取景框（3870×1555 → 8 块）能读全且不重复，但要约 6.7s，已接近 worker 的 8s 超时；上 4K 屏需重新实测，必要时按屏幕尺寸把识别间隔调大或降低放大倍数。
16. **系统代理的正确性由用户负责**：助手只做「代理不可达就直连」的兜底，不会改系统代理设置。如果某网络必须经代理才能出网，直连也会失败并如实报错。

---

## 12. 验证记录

**2026-11-10 第一轮（三大块基础能力）**
- 数据：v16.22 / 高分段 4,297,659 场；173 英雄、239 海克斯、197 装备。
- 引擎：卢锡安 + 珠光护手 → 专属样本「暴击」，出门装长剑+十字镐 → 暴食胫甲 → 收集者 → 无尽之刃 → 公理圆弧；组合胜率 58.7% vs 全局 48.6%，推荐分 94.7 / S。
- LCU：端口 7686、来源 `log`、`InProgress`；Live Client Data 可读；OCR 在对局中识别到「黎明使者的坚决 / 术士果汁盒 / 暴击律动 / 巨人杀手」。
- 自检 6 项全绿；`/api/diagnose` 返回阶段与凭据来源。
- 浮窗：Z 序「浮窗 > 游戏 > 其他」；真机截图确认盖在游戏画面右上且不遮中央与小地图。
- 折叠：`overlayCollapsed true` → `(2308,16)-(2544,64)`；`false` → `(2144,16)-(2544,836)`。

**2026-11-10 第二轮（阶段 / 组合 / 敌方阵容 / 实时核对）**
- 阶段排行：珠光手镯在第 2 次阶段胜率 49.5%、阶段排名 114 → 阶段校正 -6.0 分；说明「全局强 ≠ 这一轮强」确实被区分开。
- 组合加成：卢锡安已选珠光手镯时，珠光护手组合胜率 67.0%（+14.3pp，11,046 场）→ 协同加分封顶 +12，总分 100 / S。
- 敌方画像：5 人物理偏多 → 「物理 4 · 法系 1 · 坦克 1 · 回复 1 · 堆护甲 1」，针对性备选给出兰顿之兆 / 千变者贾修 / 中娅沙漏（均为该英雄实际出过的护甲成品，样本 1,511~9,697）。
- 实时核对：已买长剑+狂战士胫甲+收集者 → 进度 2/8、下一件十字镐（875 金币）、计划外「狂战士胫甲」。
- 性能：`build()` 平均 3.9ms（含敌方画像与克制备选），`state()` 平均 0.2ms、JSON 26.5KB；加 memo 前每次轮询要重复解析 1.6MB 详情。
- 界面：330px 宽（=400 物理像素 @125%）下无横向溢出；标签、说明、协同、下一件、敌方 chips、步骤勾选、克制备选全部在卡片内。控制台阶段选择器 5 个按钮完整。
- 语法：Python 全量 `py_compile`、页面 JS `node --check`、无头浏览器渲染均通过。

**2026-11-10 第三轮（智能展开：只在海克斯/商店时弹出）**
- 需求确认：非决策时刻收小胶囊；英雄选择阶段保留自动弹出。
- 接口复核：LCU / Live Client Data 均不提供商店开关状态 → 商店识别走屏幕 OCR 关键词（商店 / 推荐装备 / 全部装备 / 已购 / 购买 / 出售 / 搜索）。
- 防误判：OCR 与智能折叠只在 `is_game_foreground()` 为真时执行；实测曾截到 Bilibili 全屏页面，加守卫后不再误判。
- 状态机：`bench` / `offer:<ids>` / `shop:<epoch>` 三态 token，只在变化时改窗口尺寸；`shop_epoch` 区分同一局多次开商店；用户手动折叠优先；`ocrEnabled` 关闭时仍保留商店识别。
- 语法：`py_compile app.py vision.py window.py` 通过。
- 页面：本地静态服务 + 无头浏览器验证 — console 仅 3 条预期 `/api` 404、无 JS 错误；智能开关「已开启」、商店状态「未检测到商店」、`shopRegion` 回填 `[0,0.02,0.72,0.18]`、备选席 5 行、海克斯 3 张卡。
- 待办：默认 `shopRegion` 需在真实商店打开时用控制台「商店识别测试」复核（不识别只影响自动展开，不影响其它功能）。

**2026-11-10 第四轮（出装区简化）**
- 按用户反馈移除「查看分件备选」（路线→替换 + pp/样本的写法看不懂）与「写入游戏内配装方案」（无用）。
- 改为在「下一件」下方固定显示「第 N 件 · 胜率最高的 3 个」：按下一件所在分件位置取 `slotRanking`，按原始胜率排序，过滤样本 < 800 的极值；出门装/鞋子阶段退回第 1 件排行。
- 后端同步删除 `itemset` 动作、`push_itemset()`、`league.push_item_set()` / `current_summoner()` 与 engine 的 `slotAdvice`。
- 语法 `py_compile` 通过；无头浏览器渲染验证 pickBox 三条、旧按钮消失、无 JS 错误。

**2026-11-10 第五轮（出装序贯推荐）**
- 用户反馈：出装是序贯决策，推荐要基于已经买到的装备继续往下给，而不是照抄计划顺序。
- 引擎新增 `build.picks`：按实际已出的成品数（含成装鞋）定位「第 N 件」，不再依赖计划里的 `next.slot`；排除已买装备、样本 <800 的极值、非商店成品（如金铲铲），已有鞋子时不再推第二双鞋；候选池内部保留每件位前 12 个，过滤后仍尽量凑满 3 个。
- 用真实购买路线给候选打 `route` 标记：已出成品在路线里出现时，取它之后紧接着的下一件；仅作「同路线」提示，不改原始胜率排序。页面只在部分候选带标记时显示该标签，三项都同路线时不重复刷屏。
- 「下一件」改为显示 `picks` 第一名；计划外提示不再把成装鞋算作计划外（鞋子本来就可能偏离三件套路线）。
- 验证：卢锡安 + 珠光手镯，已出狂战士胫甲 + 收集者 → `第 3 件`，公理圆弧 61.3% / 无尽 59.0% / 多米尼克 57.8%；空装备 → 第 1 件；已出 4 件成品 → 第 5 件；6 件成品 → 「六件装备已出齐」。400px 浮窗宽度无横向溢出，console 仅预期 `/api` 404。

**2026-11-11 第六轮（免安装发行包）**
- 需求：发给别人解压即用，不装 Python、不装任何依赖。产物 `dist/ARAM助手-免安装版.zip`（约 10.8 MB，49 个文件，`dist/` 已 gitignore）。
- 结构：`runtime/` = Windows embeddable Python 3.11.9 amd64（python.org 官方包），`python311._pth` 追加 `..` 把应用根目录挂进 sys.path；其余为源码 + `ui/` + `ocr.ps1` + 三个 bat + `stop.py` + `使用说明.txt`。不含 `data/`（首次运行自建）、不含缓存/预览图/文档。
- 启动链路：`启动助手.bat` → `runtime\python.exe show_overlay.py`（`sys.executable` 推导 pythonw，守护/服务全部落在 runtime 内）；`退出助手.bat` → `stop.py` 写 `data/watcher.stop` 并 POST `quit`；`诊断启动.bat` → 控制台跑 `app.py` 看报错。
- 配套代码改动：`app.py` 新增 `quit` 动作（`SERVER` 全局 + `_shutdown_server()` 线程调 `shutdown()`）；`watcher.py` 停止分支改为无条件 POST `quit`（能停掉 show_overlay 直接拉起的服务），自动拉起前复查 `STOP_FLAG` 防退出竞态；`show_overlay.py` 超时提示不再指向 start.bat。
- 验证：embeddable 解释器 stdlib（ssl/ctypes/http.server 等）+ 全部模块 py_compile + 整体 import 通过；zip 解压回测两次均 ok；`quit` 在 8799 端口独立验证服务干净退出（不碰用户 8765 实例）。
- 坑：`stop.py` 早期版本模块级直接执行，被 import 时会对 8765 发 quit —— 已加 `__main__` 守卫；测试脚本不要 import 带副作用的入口。**bat 必须用 CRLF 换行**（UTF-8 无 BOM + 首行 `chcp 65001`）—— 纯 LF 会让 cmd.exe 解析时行边界错位，中文 UTF-8 字节被切断后冒出 `Q1`/`AM` 之类碎片当成命令执行，报「不是内部或外部命令」。详见第十六轮·续四。zip 内中文文件名靠 Python zipfile 的 UTF-8 标志，Win10/11 资源管理器可正常解压。

**2026-11-11 第七轮（已选海克斯自动记录，修手动依赖）**
- 发现：真机截图左下聊天有系统广播「04:49 本人 (诺克萨斯统领) 已选择了沃格勒特的巫师帽.」——选取会进聊天，名字是纯文本，可走现有 OCR 管线，无需读内存。
- `vision.py` 新增 `detect_chat` / `parse_chat_picks`：只认含「已选择了」的行，且行内必须出现本人召唤师名 / 英雄名 / 称号（聊天广播所有人，必须归属）；名称片段走 `match_augments`，门槛 0.75。
- `app.py`：`ocr_loop` 加 3s 聊天节拍；`_run_chat_ocr` 自动记入 `self.selected` 并标 `auto`；同一广播行只处理一次（`_chat_done`），手动删除后不会被旧广播加回；换英雄清空。新增 `autoRecord` / `chatRegion` / `chatInterval` 配置与 `setAutoRecord` / `setChatRegion` / `testChat` 动作。
- 单测：精确广播 1.0；OCR 错一字 0.803 仍命中；他人广播 / 击杀消息 / 空归属一律不记；两条广播按屏幕顺序记录。
- mock 集成：自动记录后 `build` 切专属样本、`stage` 自动推进 2、`selectedAugments[].auto=true`；重复扫描去重、手动删除尊重。
- 语法 `py_compile` 通过；无头浏览器控制台 / 浮窗两模式无 JS 错误（仅预期 `/api` 404），新开关 / 区域 / 测试按钮 / 「自动」标签渲染正常。
- 待真机复核：默认 `chatRegion` 需在真实对局用「聊天识别测试」验证（不识别只影响自动记录，手动添加兜底）。

**2026-11-11 第七轮（OCR 误报收紧）**
- 用户反馈：没有三选一时浮窗也展开显示海克斯。实测日志：对局中反复「识别到海克斯：缩小引擎（1.0）/ 王冠之重（0.771）」→ 自动展开，用户手动收起。来源是计分板/聊天里出现的已选海克斯名字，不是卡面。
- 旧逻辑两个洞：① 名字在 OCR 整段任意位置出现（`name in flat`）即 1.0，绕过了短行过滤；② 单帧只要 1 个 >=0.65 的命中就采纳并保留 25s，模糊噪声也能撑开浮窗。
- 修复：`match_augments` 删除整段子串捷径，精确命中只认短行（== 行 1.0 / 行内且行长 <= 名长+3 0.95），返回全部命中（limit 默认 None）；新增 `app.offer_from()`：同一帧 2~3 个不同海克斯且各自 ocrScore>=0.9 才采纳为三选一（真实卡面是 3 张大字卡；计分板一大片 >3 拒、聊天通常 1 个或长句拒、模糊高分不触发）。自动识别与手动识别共用该规则；`/api/ocr` 返回新增 `accepted`，`candidates` 仍给全部命中供校准。
- 验证：239 个真实海克斯索引，9 用例全过 —— 3 张干净卡 / 带稀有度后缀 / 名字带空格 / 只读到 2 张 → 采纳；1 精确+1 模糊（误报复现）/ 计分板 5 名 / 聊天长句含 2 名 / 对局噪声 → 拒绝；长名压制短名保持。发行 zip 已同步重建。
- 取舍：极小概率 OCR 只读清 1 张卡时不自动展开（等下一帧或手动添加）；计分板恰好只显示 2~3 个海克斯时仍可能误展开，概率远低于旧逻辑。
- 商店误报同步收紧：实测聊天文字让「搜索」单独命中就判商店打开（20:45/20:47 两次）。`shop_hit` 改为强信号（商店/推荐装备/全部装备/已购装备/已购买/recommended/all items）任一、或弱信号去重后 >=2 才开；短词被长词包含只算长词（「已购装备」不再拆成「已购」+「已购买」凑数）。10 用例全过。
- 用户持续看到误弹的直接原因：服务进程 20:09 起一直跑旧代码，修复未生效。20:51 用 watcher.stop 停旧守护+服务后重拉，新进程确认带 `accepted` 字段；死亡回放/聊天噪声帧在新规则下零命中。发行 zip 同步重建（含另一会话加的聊天广播自动记录功能，该功能只写 selected、不影响弹出判定）。

**2026-11-11 第八轮（手动选流派）**
- 用户反馈：应该能选择走什么流派，推荐出装才准。此前流派由 `_profile_score` 自动选最高分，用户想走 AP 时可能仍推暴击。
- `engine.build(..., archetype=None)`：候选按 key 过滤（含海克斯专属样本的 archetypes）；样本里没有该流派时退回自动并在 notes 说明。手动流派时「第 N 件」候选池额外限制为该流派 profiles 真实出过的装备（itemSet + purchaseOrder + laterItems + boots 的并集），过滤后为空则退回全池——避免 AP 路线推无尽。`_route_support` 自然只在过滤后的候选里取路线。
- build 返回新增 `archetypes`（该英雄可选流派 [{key,name}]，按最优分排序去重）、`archetypeForced`；app 新增 `archetype_override` 状态 + `setArchetype` 动作 + state 顶层 `archetypeOverride`，并进 build 缓存 key。换英雄不重置（不可用时引擎自动退回，页面标签可见可改）。
- 页面：出装区顶部新增流派标签行（自动 + 各流派，`.chip.sel` 高亮当前），点击 `ctrl('setArchetype', key)`；DEMO_STATE 补 archetypes。
- 验证：卢锡安自动=暴击（33 万样本）/ 手动穿甲 → 路线改巨蛇之牙起手、第 3 件候选全穿甲件（公理圆弧/赛瑞尔达/无穷饥渴）；指定不存在的 AP → 退回自动+提示；珠光手镯专属样本下强制穿甲同样生效。400px 浮窗宽度标签行无溢出，自动/选中两态正确，点击接线正常，console 仅预期 /api 404。发行 zip 同步重建。

**2026-11-11 第九轮（选取即时交互反馈）**
- 用户反馈：手动选中海克斯时「非常没有交互感」——点了没动静，不知道选上没有。
- 乐观更新：`pickAug` / `dropAug` 点击即改本地视图（`pendingSel` / `pendingRem`），不等 1.2s 轮询；`poll` 回来用服务端 `selectedAugments` 校准，6s 未确认才回滚并提示失败。换英雄/换局清空乐观状态。
- 即时反馈：卡片按钮「选这个」→ 禁用态「已选 ✓」（stampIn 盖章动画）；卡片加 `.picked` 绿描边+渐变底、`.just-picked` 一次性辉光；已选 chip 飞入（chipIn）；底部 toast 确认（移除带「撤销」按钮，4.2s）；出装来源变化时整块 `.flash` 高亮；阶段标签 / 顶部徽章变化 `.pulse`。所有按钮加按压回弹（`:active scale(.94)`）。
- 动画不被轮询截断：`setHTML` 只在 HTML 变化时重写，`freshMark` 给新元素保留动画类至少 800ms（卡片）/420ms（chip），入场动画 `.enter` 只在卡面指纹变化时播一次。`prefers-reduced-motion` 全量关闭动画。
- 顺带修复演示模式标志：旧逻辑第二次轮询失败就把 `demo` 置 false，导致演示态选取走服务端路径 6s 后回滚报错。新增 `everLive`，从未连上服务则一直是演示。
- 验证（无头浏览器，控制台+浮窗两模式）：选取→盖章/绿框/chip 飞入/toast；移除→chip 消失+撤销 toast；撤销→恢复；连续 4 轮快速选/删 toast 上限 2、无残留 pending；动画窗口后类名干净移除；出装来源变化触发 flash；折叠态 toast 隐藏（display:none）；console 仅预期 /api 404、无 JS 错误。本会话浏览器视口不可见，布局未截图复核，但新增 CSS 均为 transform/opacity/box-shadow/background 与 fixed 定位，不改变元素尺寸，无新增溢出。

**2026-11-14 第十轮（OCR 多帧投票 + 刷新联动识别）**
- 用户反馈：①海克斯三选一卡面有时不弹出；②点「刷新」后识别结果不更新。两个独立根因：
  不弹出 = 第七轮单帧口径要求一帧里 2~3 个 >=0.9 强命中，OCR 单帧经常只读清 1~2 张（错一字就掉到 0.8x），整帧作废；
  刷新不更新 = UI「刷新」只调 `/api/refresh` 重同步数据从不跑 OCR，且被拒帧永远不替换 `candidates`（旧卡最长残留 25s）。
- `app.py` 新增 `OfferTracker` 多帧投票（`offer_from` 单帧口径保留为一轮首帧快路径）：
  强命中（>=0.9）任一帧出现即算，次强命中（0.8~0.9）需 >=2 帧复现，入选 id 还须在最近 2 帧内出现过（防旧轮残留回魂）；
  合并 2~3 个才采纳；一帧 4+ 强命中或合并 >3 个按计分板/列表拒绝（进行中的一轮不被 Tab 瞥一眼污染）；
  换轮切断：新帧命中与历史完全不相交 → 历史作废并立即清陈旧卡面（换卡/重随自动换轮，重随 1~2 帧内完成新旧替换）；
  连续 2 个干净空帧只清投票不动展示（offerGrace 宽限不变）；超窗（9s）旧票自动出局。
- 自动识别与手动识别改走共用 `_apply_offer_frame`：换轮即清陈旧候选（不再等 25s）；同一组 id 重复采纳不换对象不重排，防浮窗卡片抖动；
  手动识别（含刷新链路）画面里连一个 >=0.8 命中都没有时以画面为准清空陈旧卡面；`/api/ocr` 遇自动识别在跑时最多等 3s 接手，不再直接「正在识别中」。
- `/api/refresh`（控制台「刷新」按钮）链式触发一次屏幕识别——「刷新即重认」，两个刷新按钮 tooltip 同步改为「重新同步数据并识别屏幕」。
- 聊天广播自动记录到选取时清投票（本轮三选一已结束，防残留命中再弹）；换英雄/关浮窗同样清投票。
- 识别节拍 `ocrInterval` 3.5s → 2.5s（DEFAULT_CONFIG 与 data/config.json 同步）。
- 验证：35 用例全过——第七轮单帧口径 6 例无回退（3 干净卡/只读 2 张强命中采纳；1 精确+1 模糊 0.771/计分板 5 名/两模糊拒绝）；
  多帧新场景 21 例（1 强+次强跨帧弹出并逐帧补全第 3 张、0.771 永不投票、换轮切断清陈旧、重随甲乙丙→甲乙丁 2 帧完成替换、
  2 空帧清票防回魂、计分板帧不污染进行中一轮、超窗旧票不并入）；`_apply_offer_frame` 集成 8 例（换轮立即清、手动空画面清、超 25s 兜底清）。
  `py_compile` 全量通过。取舍：次强命中 2 帧复现的阈值（0.8）若真机出现持续性短行贴纸误弹，调 `OfferTracker.WEAK`/`PROMOTE_FRAMES` 即可。

**2026-11-14 第十一轮（聊天框里别人的海克斯被当成我的三选一）**
- 用户反馈：海克斯会误读**别人发在聊天框里的海克斯**。现场日志复现：16:05:10 / 16:06:02 两次「识别到海克斯：旋转至胜 / 亮出你的剑」——前者是盖伦的专属海克斯、后者是菲奥娜（本人英雄）的，本局本人实际选的是「你摸不到 / 暗影疾奔」。即两条**别人的**聊天广播拼成了一次假三选一，浮窗自动展开。
- 根因：聊天广播「XX (英雄) 已选择了YYY」里，海克斯名字与大写卡牌名**完全同字**，旧口径只看文本；第一轮 0.95 分档又容许「名字 + 最多 3 个多余字符」（`len(ln) <= len(name)+3`），OCR 把广播裁成「…亮出你的剑.」这种短行时照样 0.95；第十轮的多帧投票还会把**不同帧**的两条广播合并成 2 张卡，正好落进「2~3 张即采纳」。
- 修复（两道与文本无关的判据，不再靠猜字符串）：
  1. **字高门槛**：`ocr.ps1` 新增 `-Json`，输出每行的 `text/x/y/w/h`（放大 2 倍后的像素，`scale` 字段标明倍数）；`vision.run_ocr_lines()` 还原成原图像素。`vision.split_offer_lines()` 丢掉字高 < `offerMinTextH × 屏幕高`（默认 0.011，1440p≈16px）的行。实测 1440p 下 HUD/聊天小字 10.5~14px，卡牌标题是它的两倍以上。
  2. **横向离散**：三选一三张卡是横向并排；聊天/计分板/事件列表的名字都在同一列竖排。命中行横向跨度 < `OFFER_MIN_SPREAD`（0.20）时整组丢弃 —— 即使聊天字号被调大也过不去。
  3. 内容兜底：`vision.is_chat_line()` 丢掉含「已选择了 / 击杀了 / 已阵亡 / 投降…」或行首时间的行。
- 顺带修归属：`parse_chat_picks()` 新增 `others`（Live Client Data 里同局其它玩家的召唤师名），行内出现别人的名字一律不算我选的 —— ARAM 可能同英雄对阵，只靠英雄名归属会把对手的选取记成自己的。
- 诊断：`/api/state` 新增 `ocrMeta`（行数 / 判卡行数 / 最大字高 / 门槛 / 被挡掉的名字与原因）与 `offerMinTextH`；控制台 OCR 原文下方多一行 `[识图]`、被挡掉时多一行 `[忽略]`；日志里同帧只记一次「忽略非卡面命中：X（小字 13px）/ Y（聊天行），门槛 16px」。
- 坑：`ocr.ps1` 用 UTF-8 无 BOM 时 Windows PowerShell 5.1 按 GBK 解析，中文注释可能把行尾换行吞掉导致 `try {` 被吃、整脚本 ParserError（本次踩到，报错指向 `} catch {`）。已给 `ocr.ps1` 加 UTF-8 BOM。另：`_run_ps` 现在会把 stderr 一并报出来，脚本解析失败不再显示成「识别不到东西」。
- 验证：22 用例全过 —— 聊天整行/聊天折行只剩名字 → 零候选；三张大字卡 → 全保留；卡面+聊天同框 → 只留卡；同列三行 → 整组丢弃；两张并排 → 保留；连续 4 帧聊天小字经多帧投票仍不采纳；归属 3 例（只记本人 / 不传 others 会误记同英雄对手 / 别人名字包含我的名字时不误伤）；真实截图 bbox 链路（9 行，10.5~21.5px）。`py_compile` 全量 + 内联 JS `node --check` + 发行版 runtime 导入均通过，发行 zip 同步重建（49 文件 / 10.8MB）。
- 待真机复核：门槛 15.8px 是按 HUD 小字实测定的，若真机出现「卡面明明在、却不弹」，看控制台 `[忽略]` 行是否把卡名当成小字挡了，把 `data/config.json` 的 `offerMinTextH` 降到 `0.008` 即可。

**2026-11-19 第十二轮（识别提速 + 差一字可投票 + 聊天区源头遮罩）**
- 用户反馈：还是识别慢、识别不准、容易识别到聊天框。实测定位三个独立根因：
  ① 慢 = 每帧新起 powershell（WinRT 冷启动 ~0.5s 起步，单帧 0.6~1.1s）+ 用户配置里 `ocrInterval` 仍是旧值 3.5s + 次强命中要跨 2 帧 → 卡面出现后最长 ~9s 才弹；
  ② 不准 = OCR 错一字时 gram/ratio 混合分只有 ~0.71，低于投票门槛 0.8，4 字短名错一字就**永远投不进**；
  ③ 聊天框 = 识别区与聊天区在左下重叠（x 0.18~0.32 / y 0.55~0.74），聊天字号调大或 OCR 框偏高时字高门槛挡不住；且横向离散只查帧内，跨帧投票仍可能把同列两条广播拼成假三选一。
- 修复：
  1. **常驻 OCR worker**：`ocr.ps1 -Server` 加载一次 WinRT/识别器，stdin 逐行收请求（`J\t路径` / `T\t路径`）、单行 JSON 响应；`vision._OcrWorker` 管理进程（超时/崩溃自动重建，连续失败暂停 60s 回退一次性脚本，atexit 清理）。实测后续帧 0.25s（原 0.6~1.1s），整条 detect 管线 ~0.7s（原 1.2~1.6s）。
  2. **聊天区源头遮罩**：`grab_region(..., masks)` 把指定屏幕矩形涂黑；`detect(..., exclude)` 收屏幕比例矩形；`app._offer_exclude()` 把 `chatRegion` 外扩 0.01 传进判卡识别（自动与手动两条路）。聊天文字无论字号多大都进不了 OCR，卡牌不会出现在聊天框里所以无副作用。字高/聊天行/横向离散过滤保留作兜底。
  3. **差一字近精确档**：`match_augments` 对编辑距离 ≤1 的短行给 0.88（同长替换）/ 0.85（删一字），够进多帧投票（2 帧复现）但不够单帧采纳；多一字仍走原 0.95 子串档。`parse_chat_picks` 同步受益（广播错一字也能自动记录）。
  4. **跨帧横向离散**：`OfferTracker` 合并出的 2~3 张若 cx 跨度 < `OFFER_MIN_SPREAD` 整组拒绝——大字号聊天被 OCR 拆成裸名字分到不同帧也拼不成假三选一。
  5. 节拍：`ocrInterval` 默认 2.5 → 2.0，用户 `data/config.json` 的旧值 3.5 同步改 2.0。次强命中弹出延迟从 ~9s 降到 ~4~5s。
- 验证：32 用例全过 —— 差一字 5 例（≥0.8 / <0.9 / 删一字 / 多一字 0.95 / 错两字不给分）+ 60 名抽样零串扰；第七~十一轮口径无回退（长名压制、聊天长行、竖排整组丢、1 精确+1 模糊 0.771 拒绝、计分板 5 名拒绝、换轮切断、归属 3 例）；新场景（首帧 2 强+1 差一字快路径、第 2 帧补全第 3 张、跨帧同列拒绝、exclude 物理像素换算）；真屏遮罩端到端（涂黑后目标文字消失、盖满识别区零识别）；worker 崩溃重建 / 坏路径不挂 / 停用回退一次性脚本。`py_compile` 全量通过，发行 zip 同步重建（49 文件 / 11.3MB，解压回测含 BOM 校验）。
- 注意：**正在运行的服务仍是旧代码旧配置**（内存里 ocrInterval=3.5），必须退出助手再重新启动才生效；服务运行中改 config.json 会被它下次保存覆盖。

**2026-11-21 第十三轮（刷新后识别瘫痪 + 按钮无反馈 + 日志落盘）**
- 用户反馈：刷新之后不识别、不主动识别、点重新识别没反应；不想自己看控制台，希望由 AI 会话代为监视。
- 根因（一条连锁）：`/api/refresh` 先置 `ready=False` 再在后台线程 `init_data()` 联网同步；同步一旦失败（aramkit.cn 抖动），`ready` 永久停 False —— `ocr_loop` 与 `force_ocr` 都以 ready 为前提，于是自动识别停摆、手动识别回「数据尚未就绪」。而 UI `btnOcrNow` 把响应整个吞掉（`await r.json(); catch(e){}`），失败时零反馈，看起来就是「点了没反应」。同步成功时也要等网络传完才识别，刷新后有几秒空窗。
- 修复：
  1. `init_data` 失败但已有旧 engine 时保持 `ready=True`（旧数据照样能识别/评级，错误信息仍显示），只有首次启动无数据才置未就绪。
  2. 刷新改为**先识别再同步**（`force_ocr()` 在 `init_data()` 前），且已有数据时不再置 `ready=False`——网络慢/失败都不拖住识别。
  3. UI：`btnOcrNow` 按响应弹提示（识别到 N 张 / 读到卡名但不足三选一 / 画面里没有卡名 / 具体错误 / 无法连接服务），请求期间禁用按钮；两个「刷新」按钮点击即弹「正在重新识别并同步数据...」，连接失败弹错误。
  4. `force_ocr` 的失败分支（未就绪/被占用/异常/无卡名）全部写日志；`Assistant.log` 同时落盘 `data/assistant.log`（自限 200KB），重启后历史可查。
  5. `state` 新增 `ocrAge`（距上次判卡识别秒数）；worker 单次请求超时 15s → 8s（卡死时最坏等待 30s → 16s）。
- 监视方案（AI 会话侧，非产品功能）：常驻轮询 `/api/health` + `/api/state`（8s），事件化上报服务掉线/恢复、ocr/shop/chat/数据错误、关键日志（失败/忽略/识别到/自动记录/决策切换）、对局中 ocrAge>45s 的识别停摆。脚本在会话临时目录，随会话存废。
- 验证：同步失败保持就绪单测（有 engine → ready True / 无 engine → ready False）；真服务 `/api/ocr` 1.4s 返回 ok、`/api/refresh` 日志顺序「重新识别并同步 → 手动识别 → 数据就绪」；浏览器实测控制台与浮窗两模式：立即识别弹「画面里没有卡名」、刷新弹「正在重新识别并同步数据...」、console 零错误零警告。`py_compile` 通过；发行 zip 同步重建（49 文件 / 11.3MB，解压回测）。

**2026-11-29 第十四轮（四卡识别 + 本地坏例闭环）**
- 用户反馈：四张海克斯时识别不全。真实坏例确认旧取景框 `[0.18,0.14,0.58,0.60]` 裁掉外侧卡名；同时数据里的「罪恶快感 / 罪恶快感！」等同一行别名会占多个候选槽，旧上限 3 也会拒绝真实四卡。
- 修复：一行 OCR 只选一个最佳卡名；候选按横向卡位去重；采纳范围改为 2~4 张，四张额外要求横向跨度 ≥0.45、标题同一行；5 个不同强卡位仍按列表拒绝。默认取景框扩到 `[0.08,0.14,0.84,0.60]`，截屏时聊天区和助手浮窗都涂黑。三强 + 次强第四张先等待投票，复现后补成四张，不先弹残缺三张。决策 token 包含本轮全部 id。
- 本地闭环：坏例只存本机，保留实际 masked PNG、完整 OCR 行/坐标、候选/投票/配置/版本/英雄/阶段；环形缓冲 8 帧/20s/24MiB，磁盘最多 5 例/64MiB。自动采集按签名去重，本地分析；只允许回放验证过的可逆参数修复并观察/提交/回滚，不自动改源码。
- 验证：真实重复 ID 坏例回放为 3 张且选 `1322`；四张整齐卡、同槽别名、窄跨度/错行、五卡列表、竖排、弱第四张补全、浮窗遮罩、四卡诊断均通过；`py_compile` 通过。浏览器内 400×820 浮窗渲染 4 张，第四张首屏内，控制台与浮窗零 JS 错误。当前环境没有进行中的对局，四卡真机识别仍需下一局复核。

**2026-11-30 第十五轮（卡面在却报「画面里没有卡名」：OCR 大图退化 + 提示口径）**
- 用户反馈：选卡画面明明有三张卡，点「重新识别」却弹「画面里没有卡名」。
- 现场坏例 `data/bad_cases/20261130_203827_080880`：masked PNG 里「秘术冲拳 / 濒死悟道 / 终极九头蛇」清晰可见，旧版 `ocr.ps1`（整图放大 2 倍 → 4300×1728）只返回右下角两行数字「1 1 8」「3 4」，中文行 0；同批 7 帧只有 1 帧读全（15 行）。用全新 PowerShell 进程单独重放同一张 PNG 结果一致，排除 worker 串帧 / 文件缓存 / 并发竞态；是 Windows.Media.Ocr 在该超大尺度上的文字检测退化。字高门槛（已自动降到 0.007）不是原因——坏例里根本没有「被挡掉的卡名行」。
- 同一张坏例 PNG 的对照实验：原样 2 倍 2 行；缩 50%（等效原尺寸）11 行、三个卡名全中；裁卡名条带 7 行；左右分块 8 / 13 行；成功帧原图 15 行。任意改变像素尺度或切块都能读全，进一步确认与「特定大图尺度」相关，而非卡面内容。
- 修复：
  1. `ocr.ps1` 改为默认 `-Scale 3`，放大后按 `OcrEngine.MaxImageDimension` 切块分别识别（相邻块重叠 1/4、贴边的半行丢弃、重叠区按位置去重），坐标换算回放大图；仍返回 `scale` 供 `vision._parse_lines` 还原原图像素，输出协议不变。
  2. UI / 日志口径：OCR 有文字但零候选时不再说「画面里没有卡名」，改说「这次没读出卡名（OCR 读到 N 行文字）」/「手动识别：没匹配到卡名（本次 OCR N 行文字）」，避免把识别失败说成画面没卡。
- 验证：新 `ocr.ps1` 的一次性模式与 `-Server` 常驻模式回放现存坏例均为 scale=3 / 16 行 / 三个卡名全部命中；全量 `py_compile` + 内联 JS `node --check` 通过；发行 zip 重建（49 文件 / 11.35 MB / testzip OK，`ocr.ps1` 已换新版）。
- **必须重启**：现场 `app.py` 进程起于 20:29:16、常驻 OCR worker `ocr.ps1 -Server` 起于 20:33:55，都是旧代码；改源码不会自动生效，需退出助手再双击启动器，worker 才会加载 3 倍分块脚本。
- 坑：坏例目录是环形缓冲（最多 5 例），排查中 `20261130_203823_470318` 被清理，之后对已删除的 PNG 跑 OCR 会得到 `__OCR_ERROR__…Wait…`，那不是脚本故障；回放验证要用仍存在的目录。

**2026-11-30 第十五轮·续（浮窗图片全部不显示）**
- 现象：浮窗里英雄/海克斯/装备图标全空白，文字与数据正常。
- 根因（环境，不是代码缺陷）：排查时 Windows 系统代理 `ProxyEnable=1`、`ProxyServer=127.0.0.1:7897`，但 7897 端口没有任何进程监听（Clash 没开或已退出而代理开关没关）。`127.*` 在代理例外列表里，所以页面本身能从 `127.0.0.1:8765` 打开；`data.aramkit.cn` 的图片请求全被秒拒。同一原因拖慢了数据同步：`data/assistant.log` 里 19:58:24「正在同步」→ 19:59:32「数据就绪」共 68 秒，是每个文件重试到超时后回落旧缓存。直连该站一直正常（`curl --noproxy` 200）。排查过程中 Clash 重新运行、`ProxyEnable` 变为 0，现象自行消失——**所以这个修复是防复发**，不是当时现象的必要条件。
- 修复（三处）：
  1. `datafeed._open`：带系统代理的请求在连接层失败（非 HTTP 错误状态）且本机确有系统代理配置时，改直连重试一次；成功则 10 分钟内直连。到期后 `_window_expired` 做 ≤1.5s TCP 端口探测决定续期还是恢复经代理。直连期内若直连也失败，立即清掉直连期，下个请求两边都试。
  2. `/api/icon` + `datafeed.fetch_icon`：图标由本地服务转发并落盘 `data/cache/icons/`。附带收益：浮窗每次启动都是全新的浏览器配置、没有缓存，以前每局都要重下几十张图，现在从本机磁盘读。
  3. `/api/diagnose` 新增「外网连接」项（只读，不主动发请求），回退事件进日志。
- 验证：
  - OCR 全量回放：当时能找到的 34 个坏例帧（含 20:09~20:18 已被环形缓冲清掉、靠排查时留下的副本）走 `vision.run_ocr_lines` + `evaluate_offer_lines`：凡画面里有卡牌的 26 帧全部匹配出 3 个卡名，匹配分均为 1.00；其余 8 帧是计分板/Tab 界面（文字为「战场BOSS」、KDA、玩家名），判空正确。单帧平均 910ms（692~1647ms），远低于 `ocrInterval`。修复前同一批帧多数只有 0~2 行、读不出卡名。
  - 两行分块路径：1.8 倍放大模拟 3870×1555 → 8 块，19 行全读出、三张卡名各出现一次（去重生效），约 6.7s。
  - 死代理模拟（进程内替换 `getproxies`，不动真实注册表）：端口拒绝 → 首次 2.1s 后回退成功、窗口内 0.03s 纯直连；黑洞型代理到期 → 1.5s 探测后续期，8 个并发图标共 1.7s；端口恢复 → 切回经代理；直连期内系统代理被关掉 → 清除直连期；HTTP 404 原样抛出、不触发回退；上游与缓存都没有 → 抛错由接口回 502。
  - 图标接口（临时目录、8799 端口、关闭全部自动化的隔离实例）：真实 `/api/state` 里 48 个不同图标并发拉取，冷 1.14s 全 200 且均为 `image/*`、落盘 49 个文件，热 0.52s；非数据源站地址（`http://`、外域、`/data/` 路径、`file://`、带用户名密码）全部 404；上游 404 → 502；页面 `__UI_VER__` 已替换；数据 1 秒就绪。
- 发现的过程坑：模拟回退时第二次「直连」仍连到坏代理——urllib 的代理处理器原地改写请求对象。已改为每次尝试新建 `Request`（见第 10 节）。
- 提交：核心代码与第十五轮前半（OCR 分块 + 提示口径）同在 `6194ff8`（由并行会话提交，共享工作区，本段代码当时已落盘、一并带上）；本段文档、`ocr.ps1` 注释措辞修正（把「引擎内部缩小超大图」从事实改为推测）与重建的发行 zip 在其后的提交。
- 过程记录：本轮有两个会话在同一工作区并行处理同一问题，一度同时编辑 `app.py` / `ui/index.html`。因两边都用精确替换式编辑，改动得以共存，但这是运气不是保障。**同一工作区同时只让一个会话做写操作**；接手前先看 `git status` 与文件时间戳。

**2026-12-06 第十六轮（发行包重整 + 一键体检）**
- 需求：把助手发给别人安装，要求解压即用、可移植，并且**对方不用看日志、不用自己 debug**。
- 可移植性排查（结论：核心代码不用改）：
  - 全部模块用 `ROOT = Path(__file__).resolve().parent` 相对路径，无写死本机路径（`E:\`/`C:\Users` 零命中）；bat 全用 `%~dp0`。
  - 纯标准库，无第三方依赖（`runtime/` 是官方 embeddable Python 3.11.9，`python311._pth` 追加 `..` 挂应用根）。
  - 浮窗走系统自带 Edge/Chrome 的 `--app` 模式，不需要 WebView2 / Electron。
  - 数据缓存键是 `sha1(path)`，与机器无关（换机器可直接命中预置缓存）。
  - 别人机器上最可能的坑：Windows 中文 OCR 语言包没装 → 海克斯识别不到；8765 端口被占；首次联网下载较慢。
- 新增 `selfcheck.py` + `体检.bat`（放进发行包）：全程只读，7 项检查——助手服务 / 数据 / 浮窗浏览器 / 中文 OCR 语言包 / 游戏客户端 / 浮窗 / 联网；每项不通过都带一行「怎么办」，结尾提示「把窗口整屏截图发给我」。复用现有 `/api/diagnose` + `/api/state`；服务没起来时仍能查浏览器、OCR、客户端和端口占用，并区分「没运行」与「端口被别的程序占」。OCR 探测用内联 PowerShell 读 `OcrEngine::AvailableRecognizerLanguages` 是否有 `zh*`（与 `ocr.ps1` 同一套 WinRT 加载方式，不落盘 .ps1）。
- 坑：`subprocess.run(..., text=True)` 读 `tasklist` 输出是 GBK，UTF-8 解码抛 `UnicodeDecodeError`（且被 `except` 吞掉），客户端检测恒为「没启动」。已改为收 bytes + `_decode()` 依次试 utf-8 / cp936。**外部命令输出别默认 text=True**。
- `使用说明.txt` 重写为「三步上手 + 出问题双击体检.bat、截图发我」，删掉原来指向「看具体报错」的指引，并明确「先解压出来，不要在压缩包里直接双击」。
- 数据不入包：`data/cache` 已累积 524 MB / 1091 个文件（跨多版本），首次运行自动联网下载当前版本（约 100 多 MB）；体检会明确显示「还在下载中，等 3~5 分钟再体检」，不会让人去看日志。
- 发行包：`dist/ARAM助手-免安装版.zip`，**51 文件 / 10.80 MB**，顶层 `ARAM助手/`，不含 `data/`、`__pycache__`、文档。
- 验证：
  - 全新解压目录（`E:\78zaoCoding\_pkgtest`，已删）用包内 `runtime\python.exe`：10 个模块语法校验通过；`engine`/`league`/`vision`/`window`/`datafeed` 导入通过；`datafeed.fetch_json('data/versions.json', force=True)` 联网取数成功（`latest=16.23`）、`data/cache` 自动创建。
  - `selfcheck.py` 本机实跑两轮：客户端未启动 → 1 项待处理（exit 1，文案正确）；客户端运行 → 7 项全绿（exit 0）。
  - zip `testzip()` OK；包内 `selfcheck.py`/`app.py`/`ui/index.html`/`ocr.ps1` 与源码 sha256 一致；`体检.bat` 与既有三个 bat 同构（UTF-8 无 BOM + **`chcp 65001`；换行当时误用 LF，续四已改 CRLF**）。

**2026-12-06 第十六轮·续（别人机器上「浮窗不置顶、进游戏就没」）**
- 现象：发行包发到朋友电脑，浮窗在大厅能看到，一进游戏就消失。
- 先排除版本因素：全量比对包与 `dist/ARAM助手/` 暂存目录（51/51）与项目根源码（12/12）**零差异**，源码最后修改时间均早于打包时间 → 包是最新的，问题在运行环境。
- 读代码确认置顶链路本身是完整的：`topmost_loop` 每 0.3s 调 `keep_on_top()`；`keep_on_top` 做 `HWND_TOPMOST` + `BringWindowToTop` + `attach_to_game()`（设 `GWLP_HWNDPARENT` 成为游戏 owned window）+ 把游戏自身的 TOPMOST 降回 NOTOPMOST + 句柄失效时按标题收养。**这套组合仍被盖住，只有系统级原因：游戏处于独占全屏（Exclusive Fullscreen），DWM 不合成其他表面，任何置顶窗口都显示不出来。**
- `selfcheck.py` 新增三项（现共 10 项），让对方跑一次就能自证，不用看日志：
  1. **游戏显示模式**：`probe_windows()` 按 Z 序枚举（`GetTopWindow` + `GW_HWNDNEXT`），取游戏窗口的 `GWL_STYLE`/`GWL_EXSTYLE`/矩形 —— 满屏且有 `WS_CAPTION` → 窗口化；满屏无标题栏且带 `WS_EX_NOREDIRECTIONBITMAP` → **疑似独占全屏**（提示改「无边框窗口」）；否则无边框。
  2. **浮窗层级**：比 Z 序 idx，浮窗在游戏之上 = 置顶已生效（仍看不见就指向独占全屏）；在游戏之下 = 置顶失效；找不到浮窗窗口 = 窗口没开或被关。浮窗识别与 `window.py:find_existing` 同口径（标题精确匹配 `PAGE_TITLES` + 宽 180~560 / 高 ≥24），避免把用户自己开的控制台标签页（标题带「 - Edge」后缀）误认成浮窗。
  3. **浮窗位置**：用 `/api/state.overlayBounds` 对比屏幕尺寸，越界（±50 容差）即判「跑到屏幕外」——多屏或分辨率不同也会表现为「没了」。
- 本机对照：游戏窗口 `full=True / caption=False / noredir=False` → 无边框；浮窗 idx=25 < 游戏 idx=165 → 置顶生效，10 项全绿。**本机一直是无边框，所以从没遇到这个现象。**
- 注意：`WS_EX_NOREDIRECTIONBITMAP` 只是启发式判据，Win10/11「全屏优化」下的独占全屏可能不带该标志，会被判成无边框；所以浮窗已在游戏之上时还会补一句软提示「若进游戏仍看不到，把窗口模式改成无边框/窗口化」。
- `使用说明.txt` 的「常见情况」置顶加了独占全屏条目（Esc → 设置 → 视频 → 窗口模式 → 无边框/窗口化，并提示可用体检确认）。
- 发行包已重建（51 文件 / 10.80 MB / testzip OK），全新目录解压回测通过。

**2026-12-06 第十六轮·续二（朋友机器上「浮窗露出浏览器标题栏」）**
- 现象补充：朋友那边浮窗**能看到浏览器标题栏**，本机是隐藏的；游戏是无边框（排除独占全屏）。
- 根因：`window.py` 把标题栏高度**硬编码成 `CHROME_H = 32`** 去裁（`CreateRectRgn(0, 32, w, h)`）并上移 32px。不同浏览器版本 / 系统缩放下标题栏高度不同，写死就会裁不干净或裁错位。
- 修复（`window.py`）：
  1. 新增 `measure_chrome()`：`ClientToScreen(客户区原点) - GetWindowRect().top` 动态量出顶部非客户区高度。
  2. 新增 `effective_chrome()`：**量到 >0 用量得值；量到 0 沿用 32**。这个分支是必须的 —— 本机实测 Chromium `--app` 窗口有 `WS_CAPTION` 但顶部非客户区为 **0**（标题栏画在客户区内），直接用量得值会导致本机不再裁剪、行为回归。
  3. `clip_chrome()` 用 `effective_chrome()`；**区域裁剪失败时兜底去掉 `WS_CAPTION|WS_SYSMENU|WS_THICKFRAME` 样式**（+ `SWP_FRAMECHANGED`），并记录 `clip_mode`（region / style / none）。
  4. `maintain_chrome()` 在标题栏高度变化时 `place()` 重新摆位（上移量变了）；`place()` 摆位前先量一次。
- 本机验证：`measure_chrome()` = 0 → `effective_chrome()` = 32，**行为与旧代码完全一致**；窗口区域仍是 `(0,32)-(260,92)`，标题栏隐藏不变。语法校验通过。
- `selfcheck.py` 扩到 11 项，新增**浮窗标题栏**检查：读窗口区域（`GetWindowRgn` 类型 + `GetRgnBox` 裁了多少）与真实非客户区高度 —— 区域生效且裁够 = 正常；裁少了 / 区域没生效 / 已去样式 分别给不同提示。本机实测「已裁掉（裁 32px）」。
- 注意：`window.py` 的改动对**正在运行的服务无效**，需要退出助手再启动才加载；朋友那边是新装，直接生效。

**2026-12-06 第十六轮·续三（朋友机器是 Win10 → DPI 感知 + 多屏跟随）**
- 线索：朋友系统是 **Win10**（本机是 Win11 26300 + 125% 缩放），怀疑与「标题栏露着 / 进游戏就没」相关。
- 排查出三处**与环境强相关**的隐患（都不是 Win10 专属，但 Win10 + 缩放 / 多屏组合下才会暴露）：
  1. **DPI 感知级别太低**：旧代码只在 `screen_size()` 里调 `SetProcessDPIAware()`（系统 DPI 感知，只认主屏缩放），且**延后调用会静默失败**（必须在进程创建任何窗口前调用）。Chromium `--app` 窗口是 Per-Monitor 感知的，量到的窗口矩形与裁剪区域会被系统按主屏缩放虚拟化 → 标题栏裁不干净、窗口摆错位。
     → 新增模块级 `_setup_dpi()`，导入时一次性设 `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)`，逐级降级到 `shcore.SetProcessDpiAwareness(2)` / `SetProcessDPIAware()`，结果存 `window.DPI_MODE`（v2 / per-monitor / system / none）。`screen_size()` 不再重复调用。
  2. **浮窗只按主屏摆位**：`xy_for()` 用主屏尺寸算坐标，游戏开在副屏时浮窗被摆在主屏 → 人眼看副屏就觉得「浮窗没了」。
     → 新增 `target_monitor()`（`MonitorFromWindow` + `GetMonitorInfoW`，优先游戏窗口所在屏，否则主屏），`xy_for()` 改为按该显示器矩形计算。
  3. **全屏判定只比主屏**：`_find_game_hwnd()` 拿主屏尺寸判断「是否全屏」，副屏上的游戏会漏判 → `attach_to_game()` / `keep_on_top()` 整条置顶链路失效。
     → 改为按窗口自身所在显示器的尺寸判定（拿不到才回退主屏）。
- `selfcheck.py` 扩到 12 项，新增**系统环境**（系统版本 / 缩放比例 / 显示器数量 / 虚拟桌面范围 / DPI 感知级别）；「浮窗位置」在多屏时改按虚拟桌面范围判断，避免把副屏上的浮窗误报成「跑到屏幕外」。
- 踩坑：`platform.release()` **不可用** —— Python 3.11 对 Win11 也返回 `"10"`（读 `RtlGetVersion`，Win11 内部版本号仍以 10.0 开头），会把本机误报成 Win10、直接误导排查。改按官方口径判定：**build ≥ 22000 → Windows 11**，≥ 10240 → Windows 10。
- 本机验证（单屏，零回归）：`DPI_MODE = v2`；`target_monitor()` = `(0,0,2560,1440)`；`xy_for('right')` = `(2144,-16,400,820)` 与旧代码一致；`effective_chrome()` 仍为 32；体检 12 项全绿、正确报「Windows 11（内部版本 26300）· 缩放 125% · 1 个显示器」。
- 发行包重建：51 文件 / 10.81 MB / testzip OK；全新目录解压回测（语法校验、DPI v2、显示器跟随、`probe_env()`）通过。

**2026-12-06 第十六轮·续四（朋友发来体检截图 → 修 bat 换行 + 修正「屏幕外」误报）**
- 朋友截图暴露两件事：
  1. **bat 换行 bug（我的疏漏）**：截图顶部报 `'Q1' 不是内部或外部命令` / `'AM' 不是内部或外部命令`。根因是**四个 bat 全部用的纯 LF 换行** + UTF-8 中文 `title` 行 —— cmd.exe 按字节偏移解析时行边界错位，中文 UTF-8 字节被切断后当成命令执行。
     - 已复现：同内容 bat，纯 LF 报 `'ul' 不是内部或外部命令` + 乱码碎片，CRLF 干净通过。
     - 教训：上一轮我只做了「格式与现有 bat 一致」的**静态核对就放过**，没真正执行（当时 PowerShell 工具禁用 cmd）。**bat 这类要交给 cmd 解析的文件，必须实跑验证，不能只看格式。**
     - 修复：四个 bat 全部改 CRLF；实跑 `体检.bat` 顶部不再有任何报错，12 项全绿。
  2. **朋友跑的是旧包（`a879aff`）**：截图里**没有「系统环境」项**（续三才加的），所以他看到的两条结论都要用新包重测才有意义。
- **修正上一轮的判断**：用户确认朋友是 **125% 缩放**。据此换算：
  - 旧体检报屏幕 `2048×1152` —— 这是**未设 DPI 感知时量到的逻辑分辨率**；×1.25 → 真实物理屏 `2560×1440`（与本机完全相同）。
  - 浮窗矩形 `(2289,0)-(2549,1410)` 右边距 11px、下边距 30px —— **完全在屏幕内**。
  - 旧体检拿**物理像素**的 `overlayBounds` 去比**逻辑分辨率**的屏幕尺寸 → 「跑到屏幕外」是**误报**。续三的 `probe_env()` 已把 DPI 感知提到 `probe_windows()` 之前，修掉了这个口径不一致。
- 结论修正：朋友机器与本机**硬件规格一致**（2560×1440 @ 125%），「进游戏就没」**不是**缩放/分辨率导致；置顶那项是绿的（浮窗在游戏之上），所以也不是置顶失效。**标题栏没裁掉**是唯一实打实待确认项 —— 需用新包重测。
- 发行包重建：51 文件 / 10.81 MB / testzip OK；包内四个 bat 全部 CRLF（纯 LF = 0）；全新目录解压后**实跑** `体检.bat` 通过。


**2026-12-18 第十七轮（浮窗里显示 LOTUS 汽车页 → 8765 被别的程序抢占）**
- 现象：用户截图里浮窗显示的是「LOTUS EMEYA 2026 款 3D 展示」，不是助手面板。
- 排查：`netstat` 发现 8765 上**两个进程同时 LISTENING** —— Trae 的 AI 助手 19:17 起的 `python -m http.server 8765`（`C://Users//54187//Documents//Trae-CN//temp_20261218_02`，PID 47276），和守护 19:37 拉起的 `app.py`（PID 53532）。`curl /api/health` 连续 6 次全 404，`/` 返回 200 且是 LOTUS 页面。
- 根因：`ThreadingHTTPServer` 继承 `HTTPServer.allow_reuse_address = 1`，Windows 上等于 `SO_REUSEADDR` —— **允许别的进程同时绑定同一端口而不报错**。助手"启动成功"却收不到任何请求；`watcher` / `show_overlay` 探测 `/api/health` 得 404 又误判"服务没起来"，但进程还活着所以不重启 → 全程静默、零提示。
- 修复（新增 `portguard.py`，改动 app.py / watcher.py / show_overlay.py / selfcheck.py）：
  1. `/api/health` 加身份标记 `{"ok":true,"app":"aram-assistant"}`；`probe()` 据此区分 free / self / foreign（不靠"端口有没有人应答"，静态服务器对未知路径就是 404）。
  2. `ExclusiveHTTPServer`：`allow_reuse_address = False` + `SO_EXCLUSIVEADDRUSE`（两者互斥，必须都改）；`make_server()` 对"探测 free 却 bind 失败"（TIME_WAIT）做 6 次退避重试，被占则抛 `PortBusy`。
  3. `app.py` 启动先探测：self → 开已有控制台；foreign → 打印并写 `data/port_conflict.log`，退出码 3（pythonw 无控制台，所以必须落文件）。
  4. `watcher` 遇到 foreign 只提示一次、`proc = None`，不再每 5 秒刷 `app.py` 进程。
  5. `show_overlay` / `selfcheck` 改用 `probe()`，不再把别人的服务误报成"助手正在运行"。
- 实测验证（全部通过）：
  - 冲突检测：模拟抢占者占 8791 → `probe` = foreign、`make_server` 正确抛 `PortBusy(kind=foreign)`。
  - 独占生效：自己独占 8792 后，第二个 socket 再 bind → `WinError 10048` 被拒。
  - 空闲探测：8793 → free。
  - 真实场景：占住 8765 后跑 `app.py` → 明确报错并退出码 3，`data/port_conflict.log` 有记录。
  - 守护行为：新守护遇到 foreign 只写一条日志、`app.py` 进程数 0；撤掉抢占者后 18 秒内自动拉回服务，`probe` = self。
  - 回归：重启后 `selfcheck.py` 12 项全绿（服务/数据/浏览器/OCR/客户端/显示模式/置顶/标题栏/位置/浮窗/联网）。

**2026-12-22 第十八轮（海克斯助手不显示分级/胜率 + 出装整块「待计算」）**
- 现象：用户报「不显示分级胜率这些了」。浮窗展开后**英雄卡片整块消失**，已选海克斯只剩名字 + S 徽章；出装那块显示「待计算 / 先确定英雄」。
- 排查（后端数据是好的，问题分两层）：
  1. `/api/state` 里 `champion.tier=S / winRate=0.5439`、`selectedAugments[].tier=S / globalWinRate=56.1` 全都有值 → 数据层正常。
  2. `datafeed` 直连验证：`augment_rankings().all` 235 行、`champion_rankings()` 173 行，字段齐全 → 上游排行没问题。
  3. 但 `champion_single_augments()` / `champion_detail()` 对**所有英雄都返回空**（157/236/350 全是 `items 0 / builds 0`）。强制刷新报 `'utf-8' codec can't decode byte 0xb5 in position 1`。
  4. 打印响应头：`Content-Encoding: zstd`（157）/ `br`（350）。分别试 `Accept-Encoding: gzip / identity / gzip, deflate / 空` —— **CDN 全都无视，一律回 zstd**。
- 根因：上游 CDN 自 2026-12 起按文件强制返回 zstd / br，`_http()` 只处理 gzip。旧磁盘缓存未过期时一切正常，缓存一过期就大面积变空 —— 所以表现为「用着用着突然没了」。
- 修复：
  1. `datafeed._http()` 按 `Content-Encoding` 分派 gzip / zstd / br；新增 `_zstd_decompress()`（zstandard → 标准库 `compression.zstd` 兜底）与 `_brotli_decompress()`（brotli → `compression.brotli` 兜底），缺库时抛带 `pip install` 指引的明确错误，不再把二进制当 UTF-8 解出看不出原因的错。
  2. `ui/index.html`：`body.compact.phase-game #cardChamp{display:none}` 改为只隐藏 `#benchList`，本局英雄的梯队/胜率/排名恢复显示（卡片标题加「· 本局英雄」后缀）；已选海克斯 chip 补 `inline-wr` 全局胜率。
  3. 发行包：cp311 的 `zstandard` / `brotli` `.pyd` 放进 `runtime/Lib/site-packages/`，`python311._pth` 追加 `Lib/site-packages`。
- 实测验证（全部通过）：
  - 修复后：157 → `items 124 / builds 119`，350 → `105 / 78`，236 → `132 / 132`；`champion_detail` 7 个键。
  - 重启服务后 `/api/state`：`ready=true`、`build.steps` 8 步、`archetype=功能`，notes 含敌方阵容建议（不再「待计算」）。
  - 浮窗展开截图确认：英雄行「悠米 S 54.4% 当前 · 魔法猫咪 · #9 · 辅助/法师」，已选 chip「迷人蝴蝶 S 56.1%」。
  - 发行包自检：用 `dist/ARAM助手/runtime/python.exe` 直接跑 datafeed，157 → 124/119、排行 235 行，嵌入式 runtime 可用。
  - 依赖：`pip install zstandard brotli`（开发环境 Python 3.13）。

---

## 13. 故障排查速查

| 症状 | 先查 |
|---|---|
| **出装整块「待计算」、英雄详情/出装样本全空，但排行正常** | 第十八轮：上游 CDN 改用 zstd/br 压缩。`datafeed._http` 已按 `Content-Encoding` 分派；报 `zstandard`/`brotli` 缺库就 `python -m pip install zstandard brotli`（发行包用户确认 `runtime/Lib/site-packages/` 里有 cp311 的 `.pyd`，且 `python311._pth` 含 `Lib/site-packages`）。直接验证：`python -c "import datafeed;d=datafeed.AramData('high');print(len(d.champion_single_augments('157')['items']))"` 应为非 0 |
| **对局中浮窗里看不到本局英雄的梯队/胜率** | 第十八轮已修：原来是 `body.compact.phase-game #cardChamp{display:none}` 整块隐藏，现改为只收 `benchList`；已选海克斯 chip 也补了全局胜率 |
| **浮窗里显示的是完全不相干的网页** | 端口 8765 被别的程序抢了（第十七轮已加防护，正常不会再发生）。确认：`curl 127.0.0.1:8765/api/health` 应返回 `{"ok":true,"app":"aram-assistant"}`；看 `data/port_conflict.log` 有没有冲突记录、`data/watcher.log` 有没有「端口 8765 被其他程序占用」。常见元凶是别的 AI 工具随手起的 `python -m http.server 8765`，用 `netstat -ano | findstr :8765` 找到 PID 后结束它，守护会在 5 秒内自动拉回助手 |
| 完全看不到浮窗 | 端口 8765/8766 是否占用 → 没跑就双击桌面启动器 |
| 自检里 LCU 红点 | 看 `source`/错误文字；确认客户端已登录进大厅；必要时点「重连客户端」 |
| 浮窗在游戏后面 | 看 Z 序；确认 `topmost_loop` 在跑；仍不行改游戏「窗口化」 |
| 浮窗一闪就没 | 确认 `autoCloseOverlay=false`；看 `data/watcher.log` |
| 海克斯没识别 | 看控制台「OCR 识别原文」；点「刷新」/「重新识别」会立即重认一遍；微调 `region`；或手动添加 |
| 识别结果不更新/还是旧卡 | 第十轮已联动：「刷新」会重同步数据并重新识别；换卡/重随后旧卡面最多 1~2 个识别周期（约 2.5~5s）内被换掉；仍残留就看 `ocrText` 是否一直读不到新卡名 |
| 点「立即识别」/「刷新」没反应 | 第十三轮起必有提示 toast：弹「无法连接助手服务」= 服务没跑（双击启动器）；弹「数据尚未就绪」= 首次同步还没完成；弹具体错误就按错误查；历史过程看 `data/assistant.log` |
| 没三选一却展开显示海克斯 | 第七~十二轮已逐层收紧（单帧口径 → 多帧投票 → 字高门槛 + 横向离散 + 聊天行过滤 → 聊天区截屏涂黑 + 跨帧横向离散）；仍出现就看控制台 `[识图]`/`[忽略]` 与 OCR 原文，确认撞名字的是什么文字 |
| 选卡画面在、却不弹 | 看控制台「OCR 识别原文」和 `[忽略]` 行：卡名被当成「小字」就调低 `offerMinTextH`；四张时先确认 `region` 已覆盖外侧卡名；同槽别名已按卡位合并，不会重复占槽 |
| 卡面在、却报「画面里没有卡名」 | 第十五轮：先看 `data/assistant.log` 的「手动识别：没匹配到卡名（本次 OCR N 行文字）」，N 很小且没有中文行 = Windows OCR 在 4300×1728 大图上退化；确认 `ocr.ps1` 为 `-Scale 3` 分块版，并**退出助手重启**（旧 worker 不会自动加载新脚本）；坏例 PNG 在 `data/bad_cases/` 可回放 |
| 图标全部空白 / 启动同步要等一分多钟 | 自检面板看「外网连接」项：显示「已直连」= 系统代理不可达、已自动兜底，日志里有「系统代理 … 不可达」。这是环境问题：Clash 没开而 Windows 代理还指向它，开 Clash 或到系统设置里关掉代理。显示「经系统代理 …」且图标缓存为 0 张、仍空白 → 看 `data/assistant.log` 的同步错误；确认能直连 `data.aramkit.cn`。页面直接双击 `ui/index.html` 打开时是离线演示，没有本地服务，图标走外链，代理坏了会空白，属预期 |
| 出装没随海克斯变 | 确认海克斯在已选列表里（聊天广播自动记录，或点「选这个」手动添加） |
| 已选海克斯没自动记录 | 看「自动记录已选海克斯」开关、聊天是否可见且广播还在；控制台 OCR 原文里看 `[聊天]` 段；微调 `chatRegion` 后点「聊天识别测试」；手动添加兜底 |
| 「第 N 次」不对 | 控制台「海克斯阶段」改成手动 1~4；漏选/多选海克斯会带偏自动推断 |
| 敌方阵容不显示 | 只有对局内（Live Client Data）才有；选人阶段为空是正常的 |
| 「下一件」不准 | 读 Live 接口有 2~3 秒延迟；散件/回城前购买会短暂对不上，重新轮询即恢复 |
| 「下一件」和步骤里的第 N 件不一样 | 「下一件」按实际已出成品数 + 当前这一件位的胜率算；步骤是路线参考，买了计划外装备时两者会分开 |
| 打开商店面板不自动展开 | 控制台看「商店识别」是否命中；没命中就调 `shopRegion` 后点「商店识别测试」；确认游戏在前台、「智能模式」开启 |
| 离开商店面板不收 | 看 `decision` 是否为 `shop`；识别 2s 一次 + 4.5s 宽限，最多约 6s 才收回；持续不收说明其它文字命中了关键词，看 `shopText` |

---

## 14. 后续可做

已完成（原待办）：
- ✅ 出装区改为按实际已出成品数推进的「下一件 + 胜率前三」→ `build.picks`，排除已买/重复鞋子，真实路线仅作「同路线」提示（原 `slotAdvice` 的路线→替换写法过于绕，已移除）
- ✅ 敌方阵容（AD/AP/坦度）参与出装评分 → `enemy_profile()` + `_enemy_bonus()`，并给克制备选
- ✅ 多海克斯组合加成接入评级 → `augmentCombinations` 成对样本，协同分单独可解释
- ✅ **OCR 多帧投票**：`OfferTracker` 跨帧合并（强命中并集 + 次强 2 帧复现 + 换轮切断），减少漏弹与抖动（第十轮）
- ✅ **聊天框里别人的海克斯不再误判**：`ocr.ps1 -Json` 出行级字高/坐标，`vision.split_offer_lines` 按字高门槛 + 聊天行特征过滤，命中行再要求横向离散（第十一轮）
- ✅ **识别提速与聊天源头阻断**：常驻 OCR worker（`ocr.ps1 -Server`）、差一字近精确投票档、判卡截屏涂黑聊天区 + 跨帧横向离散（第十二轮）

还可以继续：
- **敌方出装时序**：现在只看「已买什么」，可再加「谁最肥（等级/装备数）」，给集火与出装优先级
- **多海克斯（3 个以上）组合**：数据没有三件样本，只能做启发式（同构筑方向加权），需要明确标注「经验」
- **战绩/熟练度**：LCU 可读近期对局，可给「你玩这个英雄的胜率」与版本胜率做对照（涉及隐私，需用户明确同意）
- 若换用 Electron/Overwolf 可更稳地解决全屏置顶，但会引入依赖
