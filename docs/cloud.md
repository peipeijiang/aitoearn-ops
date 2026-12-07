# 云工作区

从自建 AiToEarn 主侧栏进入 **云工作区**。**云浏览器**管理持久浏览器环境，**账号自动化**按 TikTok Web、Facebook 首页和 Facebook Reels 选择工作区和脚本。完整流程见[功能规格](specs/cloud-space.md)，预设及官网证据见[养号规则](warming.md#官方预设与养号原理2026-12-07-实测不是推测)。

## 会话与数据

- 一个工作区使用一个 `data/cloud_spaces/<id>` Chromium profile。人工输入与脚本使用同一个会话和网络。停止或到期回收浏览器，保留 profile。删除会归档工作区并停用排程，历史执行仍可核对。
- 每个工作区使用真实 Chromium 的独立持久 profile。Cookie、Local Storage、IndexedDB 和浏览器缓存按目录隔离。标签页级 `sessionStorage` 随标签页生命周期存在。所有工作区共享 Ops 容器、Chromium 可执行文件、宿主机 CPU 与内存。工作区不是独立 VM、云手机或独立 Docker 容器。
- Cloud Workspace 启动时使用统一的 `BrowserProfile`。它设置桌面 Chrome UA、UA Client Hints、`Accept-Language`、`sec-ch-ua-platform`、locale、时区、视口、硬件并发数、设备内存、WebRTC 代理策略和页面初始化脚本。CDP 可用时由 Chromium 应用完整 UA metadata。
- 这套配置保证浏览器身份内部一致。它不等于完整仿真真实设备。当前没有把 TLS 指纹、字体集合、Canvas、WebGL 物理 GPU、音频指纹和网络栈指纹变成真实设备的可验证副本。
- 会话面板提供实时画面、截图备用、地址栏、标签和远程输入。画面与输入关联会话 ID 和当前标签。脚本持有控制权时，操作者可停止执行后再输入。
- 执行记录保存脚本和参数、触发来源、状态、已处理条目、确认点赞数和错误。登录墙与验证码会标记为 `needs_login`。计划以一次性时间或带时区的五字段 Cron 保存，服务每 60 秒检查到期计划。同工作区有执行时延后尝试，Cron 恢复后按当前时间推进。一条计划触发在同一 SQLite 事务内创建执行并推进计划状态。
- 当前为单运营者部署。工作区共享 Ops Basic Auth 账号，Web 登录后仍需 Ops 凭据。系统代理由管理员配置。浏览器运行容器应通过部署网络策略限制对内部服务、宿主机和实例元数据的访问。地址栏的输入校验仅覆盖直接输入，页面的重定向及子资源仍取决于网络策略。

## 页面与接口

| 入口 | 用途 |
| --- | --- |
| `/{locale}/cloud-space`、`/{locale}/cloud-space/{id}` | 自建 Web 主侧栏入口与详情。通过同源 iframe 连接 Ops，支持刷新、前进后退和复制模式深链接。 |
| `/ops/cloud-space`、`/ops/cloud-space/{id}` | 独立 Ops 入口。本地直连去掉 `/ops`，旧 `/cloud` 链接自动跳转。 |
| `/api/cloud-spaces`、`/{id}`、`/proxies` | 工作区管理与系统代理目录。以下 API 路径同样相对于 `/api/cloud-spaces`。 |
| `/{id}/start`、`/stop`、`/session`、`/tabs`、`/input` | 起停、会话状态、标签操作、远程输入。除 `/session` 外均在工作区下以 POST 调用。 |
| `/{id}/stream`、`/{id}/screenshot` | MJPEG 流和截图。 |
| `/rpa/scripts`、`/{id}/rpa/executions`、`/{id}/rpa/schedules` | 脚本参数、执行与排程。 |

## 接入自建 Web

在 AiToEarn Web 源码的仓库根目录应用[侧栏补丁](../deploy/aitoearn-web-cloud.patch)。已用上游提交 [5c327587](https://github.com/yikart/AiToEarn/tree/5c327587468445ce7dfb9364212a5402a166f50d) 完成 `git apply --check` 和生产构建。升级到其他提交时先重新检查补丁。

```bash
git apply --check /path/to/aitoearn-ops/deploy/aitoearn-web-cloud.patch
git apply /path/to/aitoearn-ops/deploy/aitoearn-web-cloud.patch
docker build -t aitoearn-web:cloud-space project/aitoearn-web
```

在现有 Web Compose 配置中为 `aitoearn-web` 选用这个镜像并设置 `pull_policy: never`，保留已有启动命令、网络和数据挂载。通过 [Nginx 路由](../deploy/nginx-ops.conf) 同源代理 `/ops/`。若已安装 Ops 路由，用 [patch_nginx.py](../deploy/patch_nginx.py) 更新该段。其校验过程会执行 `nginx -t`。

在 Ops 的 `.env` 中配置以下变量。凭据仅写入部署环境。

| 变量 | 用途 |
| --- | --- |
| `OPS_CLOUD_USERNAME`、`OPS_CLOUD_PASSWORD` | 启用并保护工作区。默认用户名为 `operator`。密码为空时 Cloud 请求返回 503。 |
| `OPS_CLOUD_CHANNELS_URL` | 云浏览器可访问的自建 Web 入口。例如 `https://<host>:8080/zh-CN/cloud-channels`。按钮在当前 profile 内打开该地址并复用 Web 原生频道管理。 |
| `OPS_CLOUD_SYSTEM_PROXIES` | 可选 JSON 对象，以 ID 为键。每项含 `name`、`server`，可选 `username`、`password`。如 `{"test":{"name":"Test proxy","server":"http://proxy.example:8080"}}`。 |

## 部署到腾讯云

腾讯云宿主曾出现 GitHub SSL 连接超时。用本机同步 Ops，保留服务器的 `.env` 和数据。

```bash
rsync -az --exclude .env --exclude .git --exclude .venv --exclude __pycache__ --exclude data ./ tencent-gpu:/home/gxwang9/AiToEarn/aitoearn-ops/
ssh tencent-gpu 'cd /home/gxwang9/AiToEarn/aitoearn-ops && docker compose up -d --build'
```

1. **同步命令禁止使用 `--delete`**。首次同步曾删除生产 `.env`，Compose 随即启动失败。当时从仍在运行的旧容器恢复了环境。本地源缺少的文件应留在服务器上。
2. 服务器 Git 操作若报告 `dubious ownership`，先确认目录所有者和实际执行账号，再为该用户配置准确的 `safe.directory`。
3. 宿主机 **8090** 属于 X-MinimaxH3。验证 Web 和 Ops 时走反代 HTTPS **8080**，分别检查 `/zh-CN/cloud-space` 和 `/ops/cloud-space`。Cloud 请求需要已配置的凭据。

## 验证记录

- 完整 Python 测试为 **215 passed / 1 skipped**。三种本地脚本冒烟各识别两条并确认一次点赞，可用 `.venv/bin/python scripts/smoke_cloudspace.py` 重跑。
- 用上游 Web 生产构建和 Ops 组成同源本地环境，在 Chromium 的 1440 和 960 像素宽视口检查了主侧栏、列表及详情，以及模式深链接、刷新和前进后退。工作区起停、画面与中文输入、频道入口开标签、脚本参数提交、执行详情与停止、排程编辑及操作均通过隔离验收。Web 登录与频道目标使用本地测试数据。
- [#9](https://github.com/peipeijiang/aitoearn-ops/issues/9) 曾在固定条件下记录 1280 宽、q45 的 MJPEG 约 **70 KB/s**（4 秒 277 KB，10 帧）。本次验证了实时画面，尚未复跑同样的带宽采样。
- 腾讯云部署和真实频道 OAuth 回跳尚待验收。Facebook 登录态的真实执行见 [#8](https://github.com/peipeijiang/aitoearn-ops/issues/8)，历史批量授权间歇失败见 [#11](https://github.com/peipeijiang/aitoearn-ops/issues/11)。
