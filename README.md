**简体中文** · [English](README.en.md)

![AiToEarn Ops](docs/assets/aitoearn-ops-hero.svg)

# AiToEarn Ops

> 从 Codex 发布本地 TikTok 视频，在自建 [AiToEarn](https://github.com/yikart/AiToEarn) 中管理账号、素材和发布记录。

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-ready-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![MCP Relay](https://img.shields.io/badge/MCP-Relay_patch-EA5A3C?style=for-the-badge)](deploy/aitoearn-mcp-relay/)
[![MIT License](https://img.shields.io/badge/License-MIT-2F855A?style=for-the-badge)](LICENSE)

把本地视频交给 Codex，指定账号、文案和发布时间。用同一个 `aitoearn` MCP 入口发布视频、查状态、查作品和账号数据。浏览器工作台还支持素材管理、批量 OAuth 授权和云工作区。

[安装本地 MCP](#安装本地-mcp) · [在 Codex 发布视频](#在-codex-发布视频) · [报表模板](#周报和视频效果统计) · [服务端安装](#部署与安装)

## 安装本地 MCP

在存放视频的电脑上配置一次。Codex 会自动启动本地脚本。脚本通过 Ops 上传视频，通过服务器 MCP 查询发布记录和分析。若还没有运行中的自建 AiToEarn 和 Ops，先看[服务端安装](#部署与安装)。

### 1. 安装 uv 并克隆仓库

安装 Codex 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。macOS 用户可用 `brew install uv`。在终端克隆完整仓库，然后查找配置需要的两个绝对路径。

```bash
git clone https://github.com/peipeijiang/aitoearn-ops.git
cd aitoearn-ops
command -v uv
printf '%s/scripts/mcp_publish.py\n' "$(pwd -P)"
```

已有仓库且当前在主分支时，先运行 `git pull --ff-only`，再执行最后两行。安装所用的版本必须包含统一 MCP 改动。保留仓库目录结构，`mcp_publish.py` 会导入同目录的 `publish_local.py`。首次启动时 `uv` 会按脚本声明准备 Python 和依赖。

### 2. 填一段 Codex 配置

向自建实例管理员获取下面三个值。

| 配置项 | 用途与取值 |
| --- | --- |
| `AITOEARN_OPS_BASE_URL` | 上传视频、提交发布和查草稿状态。填通常以 `/ops` 结尾的 Ops 地址。 |
| `AITOEARN_MCP_URL` | 查发布记录、账号和作品分析。填以 `/api/unified/mcp` 结尾的服务器 MCP 地址。 |
| `AITOEARN_MCP_API_KEY` | 填该自建 MCP 的客户端密钥。脚本将它作为 `x-api-key` 发送给服务器 MCP。 |

在 `~/.codex/config.toml` 填入以下配置，用第一步得到的绝对路径和管理员提供的值替换占位符。`.env` 小节属于同一个 `aitoearn` 条目。

```toml
[mcp_servers.aitoearn]
command = "/absolute/path/to/uv"
args = ["run", "--script", "/absolute/path/to/aitoearn-ops/scripts/mcp_publish.py"]
startup_timeout_sec = 30
tool_timeout_sec = 720

[mcp_servers.aitoearn.env]
AITOEARN_OPS_BASE_URL = "https://YOUR_HOST:PORT/ops"
AITOEARN_MCP_URL = "https://YOUR_HOST:PORT/api/unified/mcp"
AITOEARN_MCP_API_KEY = "YOUR_SELF_HOSTED_MCP_API_KEY"
```

如果已配置过旧版，整段替换旧 `[mcp_servers.aitoearn]` 及其 `.http_headers`，并移除旧 `[mcp_servers.aitoearn-publish]` 及其 `.env`。保留其他 MCP 配置。自建 MCP 客户端密钥只填本机配置，Relay Key 由管理员保管在服务器。

### 3. 重启 Codex 并做只读检查

用 `codex mcp list` 确认 AiToEarn 只有一条启用的 `aitoearn` 配置。随后在 Codex 对话里让它调用这两个工具。

| 只读工具 | 成功时看到什么 |
| --- | --- |
| `list_video_publish_accounts` | Ops 返回的账号列表。检查目标 TikTok 账号是否在列表中。 |
| `listChannelPlatforms` | 服务器 MCP 返回的平台能力列表。 |

`codex mcp list` 用于确认配置已登记，工具有返回才说明对应接口可调用。若只看到三个本地发布工具，核对服务器 MCP 地址、客户端密钥和 HTTPS 连通性。若 `aitoearn` 无法启动，检查 `uv` 和脚本路径。若账号查询失败，检查 Ops 地址和实例访问权限。

## 在 Codex 发布视频

给 Codex 一个本机可读的视频绝对路径和已授权的 TikTok 账号名。

> 用 aitoearn 把 /absolute/path/video.mp4 发到「TikTok 账号名」。按视频画面写墨西哥西语文案和标签，设为仅自己可见，立即提交。确认发布后给我作品链接。

| 工具 | 用法 |
| --- | --- |
| `list_video_publish_accounts` | 把账号昵称和用户名对应到实际渠道 ID |
| `publish_local_video` | 按本地路径上传一条视频，指定账号、可见性和时间，可选 AI 文案 |
| `get_video_publish_status` | 按 `draft_id` 查询发布状态及可用作品链接 |

本地发布默认 `SELF_ONLY`。公开发布时明确指定 `PUBLIC_TO_EVERYONE`。定时发布使用带时区的 ISO 8601 时间。多条视频分别调用，每条指定对应账号。`queued` 表示已受理，`published` 表示平台已确认。结果为 `unknown` 时，保存 `draft_id` 并查询状态后再决定是否重试。日常操作全程在 Codex 完成，上传和回写仍由服务端 Ops API 处理。

## 功能范围

| 功能 | 已实现 | 从哪里使用 |
| --- | --- | --- |
| 本地视频发布 | 文件上传、视觉文案、立即或定时提交、多账号选择、状态回查 | `aitoearn` MCP，或 [CLI](#从本地-cli-发布) |
| 素材工作台 | 素材库、去重、封面和元数据、筛选、文案编辑及发布状态回收 | `/ops/` |
| 远程 MCP | URL 素材发布、改期、取消、发布记录、作品、草稿与媒体、平台参数和分析 | [`aitoearn` MCP](#安装-mcp-relay-补丁) |
| TikTok 授权 | 单个与批量任务、授权画面、人工接管、失败重试、取消与结果核对 | `/ops/` 的批量授权工作台。[授权画面说明](docs/authorization-viewer.md) |
| 代理与云工作区 | 管理 Mihomo 订阅或 YAML、选节点和测速。按工作区保留浏览器会话、远程操作、执行记录和排程 | [Cloud Workspace](docs/cloud.md) |
| Relay 运维 | [账号映射同步](deploy/relay-account-sync/)、[渠道连接修复](deploy/relay-channel-connect/)和[日志脱敏](deploy/log-redaction/) | 部署管理员按各补丁说明操作 |
| 分析与周报 | 账号与作品指标、周报和视频效果统计离线模板 | `aitoearn` MCP 和 [报表模板](reports/templates/) |

在 `/ops/` 的批量授权工作台新建授权任务，按状态检查结果或接管授权画面。云工作区可从 `/ops/cloud-space` 进入。安装自建 Web 侧栏补丁后，也可以从主导航打开。每个工作区保留独立的 Chromium 用户目录，多个工作区共享宿主机资源。

![AiToEarn Ops 素材台](docs/assets/ops-workspace.png)

## 周报和视频效果统计

- [周报模板](reports/templates/weekly-report.html)包含发布概况、作品表现、账号矩阵、Git 工程进展和下周行动。
- [视频效果统计模板](reports/templates/video-performance.html)包含实发量、播放互动、逐日节奏、账号覆盖和作品台账。

克隆仓库后，保留 `reports/templates/` 内的共享文件。按 [模板说明](reports/templates/) 替换 HTML 内的示例数据，用浏览器打开。使用 `listChannelPublishRecords`、`listChannelWorks`、`getChannelAccountAnalytics` 和 `getChannelWorkAnalytics` 取数。模板离线渲染，区分实际零值、指标缺失和作品列表未返回。

## 核心能力

### 本地优先的素材库

- 支持 MP4、MOV、WebM 等视频上传，单文件默认上限 1 GiB。
- 使用 SHA-256 去重，重复上传会复用已有素材。
- 自动提取首帧封面、分辨率、时长和文件信息。
- 支持标题、正文、标签、名称和发布状态筛选。

### 基于画面的 AI 文案

- 从视频中抽取最多 5 个关键画面。
- 通过 AiToEarn 已配置的多模态模型生成画面摘要。
- 同时返回 3 个标题候选、正文和 3–5 个垂类 hashtag。
- 支持墨西哥西语、简体中文和美式英语。
- 支持自然、悬念、轻松幽默和种草等表达风格。

### TikTok 发布与状态回收

- 从素材直建 AiToEarn 发布 Flow。
- 支持公开、互关、粉丝和仅自己四种可见范围。
- 支持立即发布和定时发布。
- 发布后可刷新 AiToEarn task 状态和 TikTok 作品链接。
- `queued` 只表示 Flow 已入队；必须等刷新后的任务完成才算最终发布成功。

### 本地视频 CLI

无需预先准备视频 URL，也无需 SSH 登录服务器：

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --ai
```

脚本会通过 Ops HTTP API 上传文件、生成文案、自动选择唯一的 TikTok 账号并以 `SELF_ONLY` 创建发布任务。

### MCP Relay 兼容补丁

自建 AiToEarn 使用官方 Relay 账号时，MCP 原本会返回 `This account requires relay`。本仓库的补丁会把发布、任务、作品、平台分类和分析请求映射到官方 Relay，并保留官方业务错误信息。

![MCP capability map](deploy/aitoearn-mcp-relay/capability-map.svg)

完整逐工具状态见 [CAPABILITY_MATRIX.md](deploy/aitoearn-mcp-relay/CAPABILITY_MATRIX.md)。

## 部署与安装

### 前置条件

- 已通过 Docker Compose 运行 AiToEarn。
- Docker 网络名为 `aitoearn-network`。
- 初始数据卷名为 `aitoearn_init-data`。
- 主机提供 `python3`，用于幂等更新 Nginx 配置。
- AiToEarn 已配置可用的文本或多模态模型。

若实际网络或卷名不同，请同步修改 [compose.yml](compose.yml)。

### 安装 Ops 素材台

推荐把仓库放在 AiToEarn 部署目录内部：

```bash
cd /path/to/AiToEarn
git clone https://github.com/peipeijiang/aitoearn-ops.git
cd aitoearn-ops
cp .env.example .env
```

编辑 `.env` 中的 `OPS_PUBLIC_BASE_URL`，使其同时满足：

1. 浏览器能够访问。
2. AiToEarn AI 容器能够访问，因为该地址会进入多模态图片消息。

保存 `.env` 后运行 `./install.sh`。安装完成后打开：

```text
https://YOUR_HOST:PORT/ops/
```

安装器会构建 Ops 容器、幂等写入 `/ops/` Nginx 路由、执行 `nginx -t`、失败回滚并等待健康检查。

### 从网页发布

1. 上传或拖入本地视频。
2. 填写创作说明并选择语言、语气。
3. 点击“识别画面并生成”，核对标题、正文和标签。
4. 选择 TikTok 账号、可见范围和发布时间。
5. 点击“发布”，稍后在素材卡中刷新状态。

### 从本地 CLI 发布

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --ai
```

公开可见：

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --ai \
  --privacy PUBLIC_TO_EVERYONE
```

指定账号与定时时间，替换示例账号 ID 和未来发布时间：

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --account-id tiktok_xxx \
  --title "Título" \
  --body "Texto del video" \
  --tags "#retro #digicam" \
  --publish-at 2099-01-01T12:00:00+08:00
```

仅上传到素材库：

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --upload-only
```

### 安装 MCP Relay 补丁

```bash
cd /path/to/AiToEarn/aitoearn-ops
deploy/aitoearn-mcp-relay/install.sh
deploy/aitoearn-mcp-relay/verify.sh
```

补丁会备份已有 override，只重建 `aitoearn-server`，并使用 `--pull never` 避免意外升级镜像。

统一入口通过 `AITOEARN_MCP_URL` 连接服务器的 MCP，使用上面配置的自建 MCP API Key。Relay Key 由服务器单独保管。

## 架构

```mermaid
flowchart TD
    B["Browser"]:::client
    M["Codex 启动本机 aitoearn MCP"]:::client
    C["Local publish CLI"]:::client
    N["Nginx
/ops/ and /api/unified/mcp"]:::edge
    O["AiToEarn Ops
FastAPI"]:::runtime
    D[("Ops SQLite
and media")]:::data
    A["AiToEarn Server
channels and flows"]:::runtime
    I["AiToEarn AI
vision and copy"]:::runtime
    R["Official Relay"]:::external
    T["TikTok"]:::external

    B --> N
    N -->|Ops API| O
    C --> N
    M -->|上传文件或转发查询| N
    N -->|远程 MCP| A
    O --> D
    O --> A
    O --> I
    A --> R
    R --> T

    classDef client fill:#f2e9dc,stroke:#bda98e,color:#3e3428
    classDef edge fill:#e7eff6,stroke:#6d93b4,color:#284d6d
    classDef runtime fill:#e4f1e8,stroke:#68a281,color:#28543f
    classDef data fill:#f7ead8,stroke:#d1a168,color:#724b1f
    classDef external fill:#f5e4df,stroke:#cb7a68,color:#7a392d
```

Ops 使用独立 SQLite 和媒体目录。普通发布沿用现有 AiToEarn Web 镜像，云工作区的侧栏入口可选装 Web 补丁。长期登录令牌从只读初始化卷读取，不进入浏览器。

## MCP 能力快照

当前补丁覆盖 35 个 MCP 工具，已验证的核心能力包括：

- 创建、修改、取消和查询发布任务
- 查询账号作品、作品详情、作品链接和归属
- 查询 TikTok 账号分析与单作品分析
- 创建、查询和删除 AiToEarn 草稿与媒体
- 读取平台限制、参数 Schema 和分类

TikTok 当前不支持通过该 API 查询或创建评论、执行互动函数，也不支持更新已发布作品。AI 图片与视频生成工具只完成了参数验证，没有为测试消耗生成额度。

## 安全与运行边界

> [!WARNING]
> Ops 的通用素材与发布 API 需要可信网络或前置访问控制。Cloud 工作区认证和授权画面会话仅保护各自入口。HTTPS 负责传输加密。

- Web/API 发布默认 `PUBLIC_TO_EVERYONE`。本地 CLI 和 `aitoearn` 的本地视频工具默认 `SELF_ONLY`。
- `/media/` 与缩略图地址当前没有访问控制，并使用长期缓存。
- 不要把 Ops 直接暴露到公网。
- 发布状态和平台指标来自 AiToEarn/TikTok API，短时间内的零值可能是数据回填延迟。
- 当前不提供 CTR、CVR、GMV、完播率或停留时长。

## 配置

编辑 `.env` 后重建 Ops：

```bash
docker compose up -d --force-recreate
docker exec aitoearn-nginx nginx -s reload
```

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AITOEARN_API_BASE` | `http://aitoearn-server:3002` | AiToEarn 后端 |
| `AITOEARN_AI_BASE` | `http://aitoearn-ai:3010` | AiToEarn AI 服务 |
| `AITOEARN_TOKEN_FILE` | `/run/aitoearn/token.txt` | 部署时生成的长期令牌 |
| `AITOEARN_AI_MODEL` | `DeepSeek-V4.1-Flash` | 文案模型展示名 |
| `OPS_PUBLIC_BASE_URL` | `.env.example` 中的示例地址 | 浏览器及 AiToEarn AI 均可访问的 Ops 地址 |
| `OPS_MAX_UPLOAD_BYTES` | `1073741824` | 单文件上限 |
| `OPS_REQUEST_TIMEOUT` | `90` | AiToEarn 上游超时秒数 |

## API 概览

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/api/health` | 服务状态 |
| `GET` | `/api/meta` | 模型和上传限制 |
| `GET` | `/api/accounts` | 当前 TikTok 账号 |
| `GET` | `/api/drafts` | 搜索和筛选素材 |
| `POST` | `/api/drafts` | Multipart 上传 |
| `GET` | `/api/drafts/{id}` | 草稿详情 |
| `PATCH` | `/api/drafts/{id}` | 修改标题、正文和标签 |
| `DELETE` | `/api/drafts/{id}` | 删除草稿记录 |
| `POST` | `/api/drafts/{id}/ai` | 视觉识别与文案生成 |
| `POST` | `/api/drafts/{id}/publish` | 创建 AiToEarn 发布 Flow |
| `POST` | `/api/drafts/{id}/refresh` | 刷新任务和作品链接 |

FastAPI 自动文档位于部署后的 `/ops/docs`。

## 数据与备份

| 数据 | 路径 |
| --- | --- |
| SQLite 元数据 | `data/ops.sqlite3` |
| 原视频/图片 | `data/media/` |
| 视频封面 | `data/thumbnails/` |

备份整个 `data/` 目录即可。恢复时停止 Ops 容器、放回 `data/`，再重新启动。删除 Ops 素材记录不会删除已经发布到 TikTok 的作品。

## 升级与维护

AiToEarn 升级可能覆盖 Nginx 配置：

```bash
git pull
./install.sh
```

只检查 Ops：

```bash
./doctor.sh
```

MCP 补丁绑定 `aitoearn-server:latest` 内部的编译文件路径。升级 Server 镜像后必须重新核对并执行：

```bash
deploy/aitoearn-mcp-relay/verify.sh
```

## 开发与测试

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

本地运行 FastAPI 需要设置可写 `OPS_DATA_DIR`，并提供可访问的 AiToEarn API、AI 地址和令牌。

## 已知限制

- 当前发布版本仅面向 TikTok 视频。TikTok 图文需要至少两张图片，Ops 暂未提供完整图文发布流程。
- MCP 与 Ops 素材台使用两套独立草稿数据。
- TikTok 评论、互动和已发布内容更新不支持。
- 通用 Ops 素材接口没有多租户 RBAC 或素材访问签名。云工作区使用单运营者认证。
- 仓库当前没有 CI、版本标签或公开在线 Demo。

## Relay 已授权账号同步

可将当前官网 Relay 已授权的单个平台账号映射到自建 AiToEarn。先运行只读检查，再按用户名同步；命令和版本兼容说明见 [Relay 账号同步维护工具](deploy/relay-account-sync/README.md)。同步不会复制平台密码，也不等于发布已验证。

## License

[MIT](LICENSE)

批量账号授权的部署、升级和真实验收状态见 [交付说明](docs/batch-authorization-delivery.md)。该功能尚未通过真实账号、证书续期和完整日志安全验收，不能上线使用。
