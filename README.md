**简体中文** · [English](README.en.md)

![AiToEarn Ops](docs/assets/aitoearn-ops-hero.svg)

# AiToEarn Ops

> 为自建 [AiToEarn](https://github.com/yikart/AiToEarn) 增加本地素材管理、视觉文案生成、TikTok 发布和 Relay-aware MCP 运维能力。

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-ready-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![MCP Relay](https://img.shields.io/badge/MCP-Relay_patch-EA5A3C?style=for-the-badge)](deploy/aitoearn-mcp-relay/)
[![MIT License](https://img.shields.io/badge/License-MIT-2F855A?style=for-the-badge)](LICENSE)

AiToEarn Ops 是运行在现有 AiToEarn 部署旁边的独立创作与发布层。它把视频和元数据保存在自己的 SQLite 与媒体目录中，使用 AiToEarn 已配置的多模态模型理解画面、生成文案，再通过 AiToEarn Flow 发布到 TikTok。

仓库还包含 [MCP Relay 补丁](deploy/aitoearn-mcp-relay/)，用于修复自建实例中官方 Relay 账号的 MCP 发布、任务管理、作品读取和数据分析。

![AiToEarn Ops 素材台](docs/assets/ops-workspace.png)

## 三个入口

| 入口 | 适合场景 | 默认行为 |
| --- | --- | --- |
| Web 素材台 | 上传、预览、生成文案和交互式发布 | API/UI 默认 `PUBLIC_TO_EVERYONE` |
| 本地发布 CLI | 直接把 Mac 或本机视频文件交给 Ops 发布 | 默认 `SELF_ONLY`，可显式公开 |
| MCP Relay 补丁 | 让 Codex 等 MCP 客户端操作官方 Relay 账号 | 不改变 AiToEarn 核心 Web 镜像 |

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

## 快速开始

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
./install.sh
```

编辑 `.env` 中的 `OPS_PUBLIC_BASE_URL`，使其同时满足：

1. 浏览器能够访问。
2. AiToEarn AI 容器能够访问，因为该地址会进入多模态图片消息。

安装完成后打开：

```text
http://YOUR_HOST:8080/ops/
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

指定账号与定时时间：

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --account-id tiktok_xxx \
  --title "Título" \
  --body "Texto del video" \
  --tags "#retro #digicam" \
  --publish-at 2026-12-01T12:00:00+08:00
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

Codex 配置示例：

```toml
[mcp_servers.aitoearn]
url = "http://YOUR_HOST:8080/api/unified/mcp"
startup_timeout_sec = 30

[mcp_servers.aitoearn.http_headers]
x-api-key = "YOUR_SELF_HOSTED_MCP_API_KEY"
```

车间里的 MCP 工具名为 `aitoearn`，工具命名空间为 `mcp__aitoearn`。

## 架构

```mermaid
flowchart TD
    B["Browser / MCP client"]:::client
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
    N --> O
    C --> N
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

Ops 使用独立 SQLite 和媒体目录，不写入 AiToEarn MongoDB，也不替换 AiToEarn Web 镜像。长期登录令牌从只读初始化卷读取，不进入浏览器。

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
> Ops 当前没有登录、权限隔离或多租户能力。任何能访问 `/ops/` 的人都可以查看账号、上传文件、删除草稿和创建发布任务。请仅在可信网络中运行，或在前置代理增加认证。

- Web/API 发布默认是 `PUBLIC_TO_EVERYONE`；本地 CLI 默认是 `SELF_ONLY`。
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
pip install -r requirements.txt
pytest -q
```

本地运行 FastAPI 需要设置可写 `OPS_DATA_DIR`，并提供可访问的 AiToEarn API、AI 地址和令牌。

## 已知限制

- 当前发布版本仅面向 TikTok 视频。TikTok 图文需要至少两张图片，Ops 暂未提供完整图文发布流程。
- MCP 与 Ops 素材台使用两套独立草稿数据。
- TikTok 评论、互动和已发布内容更新不支持。
- 未实现登录、RBAC、素材访问签名和操作审计。
- 仓库当前没有 CI、版本标签或公开在线 Demo。

## Relay 已授权账号同步

可将当前官网 Relay 已授权的单个平台账号映射到自建 AiToEarn。先运行只读检查，再按用户名同步；命令和版本兼容说明见 [Relay 账号同步维护工具](deploy/relay-account-sync/README.md)。同步不会复制平台密码，也不等于发布已验证。

## License

[MIT](LICENSE)

批量账号授权的部署、升级和真实验收状态见 [交付说明](docs/batch-authorization-delivery.md)。该功能尚未通过真实账号、证书续期和完整日志安全验收，不能上线使用。
