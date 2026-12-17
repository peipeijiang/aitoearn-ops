# 云工作区

从自建 AiToEarn 主侧栏进入 **云工作区**。**云浏览器**管理持久浏览器环境，**账号自动化**按 TikTok Web、Facebook 首页和 Facebook Reels 选择工作区和脚本。完整流程见[功能规格](specs/cloud-space.md)，预设及官网证据见[养号规则](warming.md#官方预设与养号原理2026-12-07-实测不是推测)。

## 会话与数据

- 一个工作区使用一个 `data/cloud_spaces/<id>` Chromium profile。人工输入与脚本使用同一个会话和网络。停止或到期回收浏览器，保留 profile。删除会归档工作区并停用排程，历史执行仍可核对。
- 每个工作区使用真实 Chromium 的独立持久 profile。Cookie、Local Storage、IndexedDB 和浏览器缓存按目录隔离。标签页级 `sessionStorage` 随标签页生命周期存在。所有工作区共享 Ops 容器、Chromium 可执行文件、宿主机 CPU 与内存。工作区不是独立 VM、云手机或独立 Docker 容器。
- Cloud Workspace 启动时使用统一的 `BrowserProfile`。它设置桌面 Chrome UA、UA Client Hints、`Accept-Language`、`sec-ch-ua-platform`、locale、时区、视口、硬件并发数、设备内存、WebRTC 代理策略和页面初始化脚本。CDP 可用时由 Chromium 应用完整 UA metadata。
- 这套配置保证浏览器身份内部一致。它不等于完整仿真真实设备。当前没有把 TLS 指纹、字体集合、Canvas、WebGL 物理 GPU、音频指纹和网络栈指纹变成真实设备的可验证副本。
- 会话面板提供实时画面、截图备用、地址栏、标签和远程输入。画面与输入关联会话 ID 和当前标签。脚本持有控制权时，操作者可停止执行后再输入。
- 工作区卡片的登录标记直接读该工作区持久 profile 里的 Chromium cookie 数据库（`Default/Cookies`），存在未过期的 `sessionid`/`sessionid_ss`/`sid_tt`（TikTok）或 `c_user`/`xs`（Facebook）即显示「已登录」，只有过期或不相关 cookie 显示「未登录」，profile 尚未打开过显示「未检测」。状态按 cookie 文件的 mtime 与大小缓存，登录或退出后下次加载列表即更新；悬停可看会话到期时间。
- 执行记录保存脚本和参数、触发来源、状态、已处理条目、确认点赞数和错误。登录墙与验证码会标记为 `needs_login`。计划以一次性时间或带时区的五字段 Cron 保存，服务每 60 秒检查到期计划。同工作区有执行时延后尝试，Cron 恢复后按当前时间推进。一条计划触发在同一 SQLite 事务内创建执行并推进计划状态。
- 当前为单运营者部署。Cloud 使用下文的设备授权或 Ops Basic Auth。浏览器运行容器应通过部署网络策略限制对内部服务、宿主机和实例元数据的访问。地址栏的输入校验仅覆盖直接输入，页面的重定向及子资源仍取决于网络策略。

## 选择系统代理

在 **新建或编辑工作区 → 网络 → 系统代理** 中选择订阅来源及节点。默认显示 Ops 批量登录当前订阅，其他已保存订阅也可以选。可刷新目录和测试所选节点。测试显示访问固定测试地址的延迟，失败时可以重试或选择其他节点。

Cloud 读取批量登录挂载目录下的订阅配置和 Mihomo 已落盘的节点缓存。程序只读取目录，已运行的工作区通过自己的本地 Mihomo 进程使用选定的节点。批量登录切换节点不影响这个出口。工作区下次启动时重新解析保存的节点引用，节点被移除后需要重新选择。外部代理和管理员手动配置的代理仍可使用。

## 外部代理与中转

**网络 → 外部代理** 直接填地址，不选节点：`http://主机:端口`，需要认证时再填用户名和密码。

地址下方有一段可选的中转代理。留空表示不启用，浏览器直连外部代理；填写后链路变成 `本机 → 中转代理 → 外部代理 → 目标站点`。中转支持 `http://`、`https://` 和 `socks5://`，外部代理只接受 `http://`。

这个字段是给「代理只许海外 IP 连接」这类服务用的。腾讯云实例的国内出口访问部分住宅代理会直接收到 `403 ... Mainland China IP ... banned`，此时把中转填成一台能出境的代理，外部代理仍然填原地址即可，不需要改代码、也不需要在服务器上预先配置任何固定表。

服务端在启动工作区时起一个本地 HTTP 代理桥（`app/proxy_bridge.py`），先在中转上开隧道，再在隧道里完成到外部代理的第二跳握手。密码只存在服务端，接口只回 `has_auth` / `has_password`。编辑工作区时密码留空表示沿用已保存的值；把中转地址清空并保存会显式关闭中转。

中转方常常在收到 CONNECT 后立刻回 200，而它自己的上游连接还没建好，第二跳握手因此抢跑，远端会回 `400 Bad Request`。桥在这种情况下会重建一次链路再试，所以这类中转不需要额外等待。

## 页面与接口

| 入口 | 用途 |
| --- | --- |
| `/{locale}/cloud-space`、`/{locale}/cloud-space/{id}` | 自建 Web 主侧栏入口与详情。通过同源 iframe 连接 Ops，支持刷新、前进后退和复制模式深链接。 |
| `/ops/cloud-space`、`/ops/cloud-space/{id}` | 独立 Ops 入口。本地直连去掉 `/ops`，旧 `/cloud` 链接自动跳转。 |
| `/api/cloud-spaces`、`/{id}`、`/proxies` | 工作区管理与系统代理目录。以下 API 路径同样相对于 `/api/cloud-spaces`。 |
| `POST /proxies/{id}/test` | 使用所选节点探测固定地址，返回 `{id, delay_ms}`。 |
| `/{id}/start`、`/stop`、`/session`、`/tabs`、`/input` | 起停、会话状态、标签操作、远程输入。除 `/session` 外均在工作区下以 POST 调用。 |
| `/{id}/stream`、`/{id}/screenshot` | MJPEG 流和截图。 |
| `/rpa/scripts`、`/{id}/rpa/executions`、`/{id}/rpa/schedules` | 脚本参数、执行与排程。 |

## 接入自建 Web

在 AiToEarn Web 源码的仓库根目录应用[侧栏补丁](../deploy/aitoearn-web-cloud.patch)。已用上游提交 [5c327587](https://github.com/yikart/AiToEarn/tree/5c327587468445ce7dfb9364212a5402a166f50d) 完成 `git apply --check` 和生产构建。升级到其他提交时先重新检查补丁。

```bash
git apply --check /path/to/aitoearn-ops/deploy/aitoearn-web-cloud.patch
git apply /path/to/aitoearn-ops/deploy/aitoearn-web-cloud.patch
git apply /path/to/aitoearn-ops/deploy/aitoearn-web-default-group.patch
docker build -t aitoearn-web:cloud-space project/aitoearn-web
```

默认组显示补丁保留自定义分组名称。系统内置的 default 组仍显示为本地化的「默认空间」。

在现有 Web Compose 配置中为 `aitoearn-web` 选用这个镜像并设置 `pull_policy: never`，保留已有启动命令、网络和数据挂载。通过 [Nginx 路由](../deploy/nginx-ops.conf) 同源代理 `/ops/`。若已安装 Ops 路由，用 [patch_nginx.py](../deploy/patch_nginx.py) 更新该段。其校验过程会执行 `nginx -t`。

在 Ops 的 `.env` 中配置以下变量。凭据仅写入部署环境。

| 变量 | 用途 |
| --- | --- |
| `OPS_CLOUD_USERNAME` | 单运营者用户名，默认 `operator`。 |
| `OPS_CLOUD_DEVICE_KEY` | 启用设备授权。使用独立生成的随机密钥，长度至少 32 字符。轮换此值会使已授权浏览器重新配对。 |
| `OPS_CLOUD_PASSWORD` | 可选 Basic Auth 兼容认证。若未设置密码或设备授权密钥，Cloud 返回 503。 |
| `OPS_CLOUD_CHANNELS_URL` | 云浏览器可访问的自建 Web 入口。例如 `https://<host>:8080/zh-CN/cloud-channels`。按钮在当前 profile 内打开该地址并复用 Web 原生频道管理。 |
| `OPS_CLOUD_SYSTEM_PROXIES` | 可选 JSON 对象，以 ID 为键。每项含 `name`、`server`，可选 `username`、`password`。如 `{"test":{"name":"Test proxy","server":"http://proxy.example:8080"}}`。 |

设备授权启用后，管理员可在服务器执行 `docker exec aitoearn-ops python -m app.cloud_access`，在私下把一次性授权码交给运营者。授权码有效期 10 分钟，使用后即失效。后续在已授权浏览器内输入用户名即可进入。设备授权有效期为 30 天，Cloud 控制会话有效期为 12 小时。独立的 TikTok 或 Facebook 网页登录在各工作区内完成。

## 批量浏览器验证

在隔离测试实例设置 `OPS_CLOUD_BROWSER_CHECKS=1`，使用临时数据目录和单个 Ops worker。任务页显示「新建浏览器验证」。此入口默认关闭，仅支持本机 Chromium 会话。验证页由 Chromium 请求拦截器提供固定内容，输入只包含工作区和时长。

每批最多 10 个工作区，同时最多 3 个。每个工作区使用自己的 Chromium 资料目录。批次状态写入 SQLite，刷新可查看。取消会让已进入启动阶段的任务完成清理，随后结束队列。重试只运行失败的条目。意外重启后，之前的未完成条目标为失败，可重试。

在仓库根目录执行浏览器验收，脚本自建临时数据库和本地服务。

```bash
PYTHONPATH=. python scripts/accept_cloud_browser_checks.py --out /tmp/cloud-browser-check-evidence
```

## 部署到腾讯云

对外入口为 [AiToEarn 云工作区](https://152.136.42.128:8080/zh-CN/cloud-space)。云端安装目录为 `/home/gxwang9/AiToEarn`。

### 2026-12-08 已部署版本

| 容器 | 部署镜像 | 本地镜像 ID |
| --- | --- | --- |
| Web | `aitoearn-web:cloud-b515ca0-candidate` | `sha256:2d2ca519f61f7258e50d91cdea9c3517d921e8275e9a4034b72150afdda43db7` |
| Ops | `aitoearn-ops:cloud-13f7a55` | `sha256:dbd5eca51e172affab57e91d4982976b0ef49341ce08d56b9bd7b27824939573` |

Web 镜像基于上游 `5c327587` 和仓库侧栏补丁。Ops 镜像来自 [提交 `13f7a55`](https://github.com/peipeijiang/aitoearn-ops/commit/13f7a555cddb3e3a6145ee43ac20303e66bc3ecf)。两套 Compose override 固定本地镜像，使用 `pull_policy: never`。切换后 Web 和 Ops 均通过健康检查，Server 容器 ID 与切换前一致。SQLite 完整性检查通过，原有 24 条授权任务仍在。发布验收未创建生产工作区。

Cloud 以单运营者账号启用。腾讯云宿主直连 TikTok 和 Facebook 首页超时，已在云工作区配置「腾讯云系统代理」。在腾讯云的一次性容器中，正式 Ops 镜像的 Chromium 通过该代理打开了两个平台的首页。选择默认网络的工作区仍使用宿主出口。代理对内网目标的限制待单独验证，当前按单运营者使用。

本次发布使用以下命令单独切换 Web 和 Ops 并重载 Nginx。`/ops/` 路由保留外部端口并转发前缀。首次检查在容器启动期间短暂返回 502，启动完成后复测通过。

```bash
cd /home/gxwang9/AiToEarn
docker compose up -d --no-deps --no-build aitoearn-web
docker compose --project-directory aitoearn-ops up -d --no-deps --no-build aitoearn-ops
docker exec aitoearn-nginx nginx -t
docker exec aitoearn-nginx nginx -s reload
```

发布前已保存上一版镜像的回滚标签，以及 Compose、Nginx、Ops 环境和 SQLite 快照。发布目录 `.cloud-release-13f7a55.DTAp8R` 含本次 `rollback.sh`，可在服务端用它恢复 Web、Ops 配置和镜像。脚本保留当前 SQLite。若要恢复数据库快照，先停止 Ops 并另外保存当前数据库，避免覆盖切换后产生的数据。

### 同步及验证

1. 服务器访问 GitHub 曾报 `SSL connection timeout`。同步源代码时使用本机 `rsync`，排除 `.env` 和 `data/`，禁止使用 `--delete`。首次同步曾删除生产 `.env`，导致 Compose 启动失败，当时从运行中的旧容器恢复了环境。
2. 服务器 Git 若报 `dubious ownership`，先确认目录所有者和执行账号，再为该用户配置准确的 `safe.directory`。
3. 宿主机 8090 由 X-MinimaxH3 使用。用 HTTPS 8080 检查 Web 和 Ops。

### 2026-12-08 Server Relay 恢复

腾讯云容器到 `aitoearn.ai` 的默认双栈连接超时，IPv6 返回网络不可达。自建频道服务把所有未能读取的 Relay 账号显示为离线，昵称退回 Relay ID。

使用 `deploy/log-redaction/build.py --relay-ipv4 BASELINE_DIR OUTPUT_DIR` 生成补丁。该选项仅将 Server Relay 客户端和 Relay 转发层的 HTTPS 请求固定为 IPv4。线上只替换 `log-redaction-patch/` 内对应的两个文件，重建 `aitoearn-server`，然后重载 Nginx。原后端镜像不变。回退脚本为 `.relay-ipv4.WRQ3iz/rollback.sh`。

切换后，容器内接口和公网 HTTPS 频道接口均返回 10 条原有 TikTok 绑定，全部在线，且没有 Relay ID 占位昵称。授权入口和会话查询均返回 200，同一新会话处于 `pending`。Relay 同步定时器也已恢复正常退出。

### 2026-12-08 Ops 批量授权

Ops 已切换到 `aitoearn-ops:cloud-5d3c382`。镜像 ID 为 `sha256:3c3a9e3a38f4177edb167638dd371887b79c49b515b5a08fd98a7ffb0dc0635c`。公网 Ops 页面、健康接口和新版 JavaScript 均返回 200。SQLite 完整性检查通过，保留 44 条授权任务及 1 个工作区。

在禁用外网的正式镜像中，两条合成任务收到匹配的授权结果后自动完成，并释放各自的浏览器。同名旧映射保持等待。真实 TikTok 登录和授权回调尚未验收。回退脚本为 `.ops-auth-5d3c382.aX8gD8/rollback.sh`。

## 验证记录

- Python 全量测试为 **223 passed / 1 skipped**。三个脚本用真实 Chromium 在合成信息流中各识别两条、确认一次点赞。分别在本地和腾讯云的正式 Ops 镜像中通过，后者使用禁用外网的容器。可用 `.venv/bin/python scripts/smoke_cloudspace.py` 重跑。
- 正式 Ops 镜像使用隔离样本连续启动两个 Chromium profile 共五次，核对 Cookie、Local Storage 的独立性与持久性。生产并发容量待压测。
- 隔离环境以 1440 和 960 像素宽验证了主侧栏、列表和详情、模式深链接、刷新与前进后退。工作区起停、实时画面、中文输入、频道入口开标签、脚本提交、执行停止和排程操作均已通过。Web 登录与频道目标使用测试数据。
- 在生产环境用 Chromium 访问主侧栏，验证已认证的工作区列表、两个页签、三张模式卡及 TikTok 创建表单。HTTPS 冒烟通过的项目包括频道页与深链接、旧路由跳转、无凭据返回 401、已认证的 HTML 和 API、静态资源、同源写入校验和三脚本目录。不涉及生产数据写入。
- 历史 MJPEG 采样为 1280 宽、q45 时约 **70 KB/s**（4 秒 277 KB，10 帧）。本次只验证了画面功能，同条件带宽采样仍有待复测。[#9](https://github.com/peipeijiang/aitoearn-ops/issues/9)
- 真实频道 OAuth 回跳、真实登录后的脚本执行及主页身份仍需用获授权的账号验收。Facebook 验收由 #8 跟踪，批量授权历史间歇失败由 #11 跟踪。[#8](https://github.com/peipeijiang/aitoearn-ops/issues/8) · [#11](https://github.com/peipeijiang/aitoearn-ops/issues/11)

## 养号失败根因：播放器编解码与 DOM 契约（2026-12-09）

一次 `tiktok-web-warmup` 在已登录工作区上 40 秒失败，`error="2 consecutive item load or transition failures"`。逐层拆开是三个独立缺陷，前一个盖住后一个：

1. **内置 Chromium 无 H.264**。`canPlayType('video/mp4; codecs="avc1.42E01E"')` 返回空串，视频 `readyState` 永远 0，`Item.ready` 恒 False。修法：`app/browser_channel.py` 优先用系统 Google Chrome（`--no-sandbox` 必需，否则 `goto` 超时），镜像内装 `google-chrome-stable`，Playwright 回退链保留。
2. **嵌套 root 被过滤器全部滤掉**。`el.closest(roots) === active` 会把条目自己的 `[data-e2e="feed-video"]` 后代排除，`first('video')` 恒 null。改为接受"owner 在 active 之内"。
3. **新版 TikTok 没有 permalink 锚点、只有一个共享播放器**。`a[href*="/video/"]` 全站为 0，条目容器内无 `<video>`，播放器挂在 `[data-e2e="anchoring-player-column"]`。key 末位回退到 `video.currentSrc`（含 `blob:`），并在条目内找不到视频时取共享播放器。

诊断工具：`GET /api/cloud-spaces/{id}/dom-probe` 返回当前条目解析结果与 DOM 事实（roots/anchors/permalinks/likeButtons/videos/rail/buttons/buttonHtml）。只有工作区在运行时可用，否则 409。

修复后实测：`dom-probe` → `key="blob:…", ready=true`；随后 75 秒 / 5 条的 `tiktok-web-warmup` → `succeeded, items_done=5, likes_done=0`。

仍未修复：点赞控件在新 DOM 里既无 `data-e2e*="like"` 也无 `aria-label*="Like"`，且不在主文档可枚举的 `button, [role="button"]` 集合里（23 个按钮无一命中），`reaction` 恒 `unknown`，`likes_done` 因此恒 0。下一步应抓一份完整 DOM 快照定位真实节点，而不是继续猜选择器。

## 网络模型统一：固定出口、系统代理节点、伪节点（2026-12-09）

工作区此前有三种网络，面板只认两种：批量登录写入的 `{"type":"pinned"}`（浏览器直连 `aitoearn-auth-proxy:790N`，中转标签是 `SG-Resi-N`）在编辑对话框里被渲染成「默认网络」，保存一次就会把它抹掉。现在 `pinned` 是一等类型：

- `public_workspace` 输出 `{type:"pinned", server:"host:port", has_auth, relay:{name,server}}`，密码不出服务端。
- 对话框多出「固定出口」卡片，只在编辑这类工作区时出现，只读展示监听地址与中转名；保存时回传 `{type:"pinned"}`，`normalize_proxy` 原样保留旧配置。新工作区不能用这个类型（`ValueError: This fixed exit is created by Ops and cannot be chosen here`）。
- 卡片现在能显示系统代理节点的真实出口：`network_summary` 对 `batch-…` 路由调 `get_route`，取链首节点的 `server:port` 作为 `exit`，节点名进 `exit_name`，卡片渲染成「出口 host:port / 节点 名字 / 中转 …」三个标签。凭证一律不进 summary。
- 订阅里的账单行曾作为节点出现（`剩余流量：452.22 GB`、`距离下次重置剩余：26 天`、`套餐到期：2027-07-28`，三条都指向落地机的 anytls）。`read_routes` 现在按 `_PSEUDO_NODE` 名字规则丢弃它们；节点目录从 46 条降到 43 条，剩下的 `勿跑大流量` 是真节点，保留。

验证：`GET /ops/api/cloud-spaces` 里 PROXY-TEST 返回 `exit=sg-fdc.aikunapp.com:6001, exit_name=新加坡1|高速下载|移动优化`；SG-01..05 返回 `exit=aitoearn-auth-proxy:790N, relay=SG-Resi-N`；在 SG-01 对话框点保存后 `proxy.type` 仍是 `pinned`、监听地址未丢。测试 `346 passed, 20 skipped`。


## 点赞链路（2026-12 取证）

养号循环里的点赞曾经恒为 0，四个各自独立的原因，缺一条都还是 0：

1. **骨架期被当成已看完**。TikTok 的 `recommend-list-item-container` 在动作栏 hydrate 之前就存在，播放器能播，但作者/文案/点赞都不在 DOM 里。现在 `_FEED_DOM` 对 `kind === "tiktok"` 把 `[data-e2e="like-icon"]`（或 `[data-key-interaction="action_like"]`）的存在作为 `ready` 的必要条件，`items_done` 不再把骨架算作一条。
2. **冷启动要等 ~55 秒**。新加坡住宅出口下，`body.innerText` 约 40 秒才有内容，点赞控件约 55 秒才挂载。`drive()` 的首条 item 用 `first_budget = max(transitionTimeoutSeconds, 120)` 等待；等不到就如实失败 `feed never rendered an actionable item`，而不是假装成功。
3. **工作区必须用真 Chrome**。Playwright 自带 Chromium 没有 H.264/AAC，`MediaSource.isTypeSupported('video/mp4; codecs="mp4a.40.29"')` 为 false，播放器直接 `addSourceBuffer` 失败；`app/browser_channel.py` 的 `preferred_channel()` 选 `chrome` 通道才正常。
4. **不能点两次**。`button.click()` 之后再补一次真实鼠标点击会把点赞切成「赞→取消赞」，接口连发两次 `POST /api/commit/item/digg/` 且都 200，`aria-pressed` 最终仍是 `false`。现在只发一次真实指针点击（`mouse.move` + `mouse.click`），并以 `aria-pressed="true"` 作为成功判据（`_confirm_like` 预算 8 秒）。

控件本身不是 `button`，而是 `div[role="button"][data-e2e="like-icon"][data-key-interaction="action_like"]`，`aria-label="Like video …"`，所以我们按 `data-e2e` / 交互名匹配，再退到 `aria-label` 近义文案。

实测（SG-02，`ws_8d15602c88d8a207`，住宅出口 7902）：`maxVideos=3`、点赞概率 100% → `succeeded · items 3 · likes 3`，日志里每条都是 `clicked=True` 后 `reaction=liked`。

## 云工作区页面对齐设计稿（2026-12）

`/cloud-space` 按 `docs/design/cloud-workspaces-v3.html` 重排为三段堆叠：

1. **数据** — 四块指标（今日养号/今日次数/今日时长/7 日时长）、窗口与平台切换、搜索、`.table.stats` 网格行（`.num` 右对齐、`近 7 天` sparkline、零行 `.dim`）、口径注释。
2. **工作区卡片** — `.grid` 三列：名称 + 状态胶囊、账号、`登录/容器` 两行 meta、`出口 / 中转` 标签行、登录态 + 平台 + 今日次数标签、底部 `养号(主) / 画面 / 启动|停止 / 网络 / 删除`。
3. **批量登录** — 由模态框改为页内 `.table.sheet`，保留原表格 DOM 与校验逻辑；`批量登录` 按钮滚动到位，`收起` 复位。

样式落在 `app/static/cloud-v3.css`（设计稿 CSS 加 `.cw` 前缀 + 少量产品胶水），`cloud.css` 继续负责空间详情页。设计 token 放在 `:root`（`--bg/--card/--line/--ink/--blue/--green/--radius` 等）。

几何校验：设计稿与实现同 1440 宽对比，`h1`、`.tiles`、`.tile` 完全一致；`.card` 高度差 ≤3px（tags/actions 行高）；卡片 x 差异来自数据排序（Facebook 工作区排首位），不是样式。

数据口径：`/api/cloud-spaces/stats` 的 `rows[].exit` 是运行出口，若为内部中转地址（如 `aitoearn-auth-proxy:7901`）在界面上显示为 `系统代理`，真实出口 IP 需看运行期探测。

## 交付验收（2026-12-11，main `6e0d4de`）

一条命令跑完整个交付面（本机，不碰生产数据）：

```bash
python3 scripts/accept_cloud_management.py
```

它起一个临时 uvicorn（`OPS_DATA_DIR` 临时目录、Basic 认证、`OPS_WARMING_ENABLED=0`），建三个工作区（外部代理 / 直连 / Facebook），用真实 Chrome 走 `launch → 会话 → 到期 → stop`，再用 SQLite 种三条执行记录覆盖三种统计来源（`items` / `legacy` / `empty`），最后在浏览器里断言列表与详情一致、密码不回显，并截图 + 录像。

最近一次结果：`ok: true`，`3/1 source=items avg=11900ms`、`5/2 source=legacy`、`0/0 source=empty`，`page_errors: []`、`failed_requests: []`。证据在 `docs/evidence/cloud-management/`（`01-cards.png`、`02-records.png`、`03-detail.png`、`04-settings.png`、`*.webm`、`summary.json`）。

另外两项：

- `python3 devtools/cloud-workspace-lab/verify.py` — 离线工作台四条 PASS（布局、筛选、只读标签、时长校验、重载；取消/部分失败/到期/刷新/重置；向导与合计；1142px / 390px 响应式，零脚本错误或外部请求）。
- `python3 -m pytest tests -q` — `382 passed, 21 skipped`。

发布：镜像 `sha256:52867ff282ebb78167d4b98d201e077f88d43a1f9d6e3003bd623f04f222e155`；回滚点 `aitoearn-ops:rollback-20261211`（上一版 `sha256:b61567ec…`）。

新增缺陷修复：`app/browser_channel.py` 在 macOS/Windows 工作站找不到 Chrome → 回退到无 H.264 解码器的 Playwright bundled Chromium，工作区启动必失败；`exitText()` 引用已删除的 `relayText`，外部代理行不显示中转。

镜像带 `org.opencontainers.image.revision` 标签：`docker inspect aitoearn-ops --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'` 直接答「线上跑的是哪个 commit」。构建时传入：`docker compose build --build-arg GIT_SHA=$(git rev-parse HEAD) aitoearn-ops`。

## 服务器如何拿到新代码

`tencent-gpu` 直连 `github.com` 会 `Host key verification failed`，现在改用镜像站拉取，git 元数据与 `main` 保持一致：

```bash
ssh tencent-gpu
cd /home/gxwang9/AiToEarn/aitoearn-ops
git remote -v
# origin  https://gh-proxy.com/https://github.com/peipeijiang/aitoearn-ops.git (fetch)
git pull --ff-only origin main
```

`gh-proxy.com` 只是 `https://github.com/<repo>` 的前缀转发，`info/refs` 与 `git-upload-pack` 都通（实测 1.3s 返回 200，`git ls-remote` 拿到同一 HEAD）。`.env`、`data/` 都在 `.gitignore` 里，`reset`/`pull` 不会碰它们。

没有外网时仍可用 rsync 兜底（排除 `.git/.env/data/.venv/.scratch`）：
`rsync -az ./ tencent-gpu:/home/gxwang9/AiToEarn/aitoearn-ops/`，但那样服务器上的 `git log` 会失真，发布后应以镜像的 `org.opencontainers.image.revision` 标签为准。

## 浏览器仿真（2026-12-17）

登录浏览器和云工作区浏览器从四处对齐真实 Chrome，减少指纹不一致：

- **有头模式**：`app/browser_channel.py` 的 `default_headless()` 先看 `OPS_BROWSER_HEADLESS`（1/true/yes/on 为 headless），否则看 `DISPLAY` 是否存在。`compose.yml` 已在容器内启动 `Xvfb :99` 并 `export DISPLAY=:99`，所以线上登录和云工作区都跑有头 Chrome；本机 macOS 没有 `DISPLAY` 时自动保持 headless。`ViewerBrowser` 和 `cloudspace._open_surface` 都用这个默认值。容器里 Chrome 会读取系统时区 `TZ`，当前 compose 未设，仍是 UTC。
- **UA 与 Client Hints 版本**：`installed_chrome_version()` 跑安装的 Chrome `--version` 取四段版本号（如 159.0.8154.107），`build_profile` 据此生成 `Chrome/159.0.0.0` 和 `sec-ch-ua`；`OPS_BROWSER_CHROMIUM_VERSION` 仍可覆盖。此前写死的 140 与真实 159 引擎不一致。
- **字体**：`docker/fontconfig/60-aitoearn-aliases.conf` 把 Helvetica Neue / Segoe UI / system-ui / -apple-system / sans-serif 映射到 Liberation Sans，serif → Liberation Serif，monospace → Liberation Mono，PingFang SC / Microsoft YaHei 等中文名 → WenQuanYi Zen Hei，避免文本度量被 CJK 回退字体改变。
- **出口节流**：批量自动登录同一出口同时只跑一个浏览器，相邻两次启动间隔 `OPS_AUTO_EXIT_GAP_SECONDS`（默认 60 秒，0 关闭）；不同出口仍按 `OPS_AUTO_STAGGER_SECONDS`（默认 4 秒）错峰。
