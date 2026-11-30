# AiToEarn Ops

给自建 [AiToEarn](https://github.com/yikart/AiToEarn) 增加一个独立素材台：上传视频、保存标题/正文/标签、用 AiToEarn 已配置的模型生成文案，再直接提交到 AiToEarn 的 TikTok 发布队列。

它不修改 AiToEarn 的 Web 镜像，也不把数据写入 AiToEarn 的 MongoDB。升级 AiToEarn 后重跑安装器，即可重新接回 `/ops/` 路由。

## 功能

- 素材上传与 SHA-256 去重，文件只保存在自己的服务器。
- 视频首帧封面、时长与分辨率识别。
- 素材搜索、类型和发布状态筛选。
- 从素材发起 TikTok 视频发布，支持立即或定时进入 AiToEarn 发布队列。
- 抽取最多 5 个视频关键画面，用 AiToEarn 已配置的多模态模型生成画面摘要、3 个候选标题、正文和垂类标签。
- 生成规则采用本地 `tiktok-captions` 约定：短钩子、画面上下文、可选 CTA 和 3–5 个相关 hashtag。
- 在素材卡内查看 AiToEarn 发布 Flow 的最新任务状态与作品链接。
- Docker Compose 独立部署，Nginx 补丁幂等，可重复应用。

## 直接用本地视频发布

服务器启动后，无需 SSH，也无需预先准备视频 URL。在仓库根目录执行：

```bash
python scripts/publish_local.py /绝对路径/video.mp4 --ai
```

脚本会通过公开的 Ops HTTP API 上传本地文件、按需识别画面生成文案、自动选择唯一的
TikTok 账号并发布。默认可见范围是 `SELF_ONLY`，避免误公开。

常用参数：

```bash
# 仅上传到素材库，不发布
python scripts/publish_local.py video.mp4 --upload-only

# 发布给指定账号，公开可见
python scripts/publish_local.py video.mp4 \
  --account-id tiktok_xxx \
  --privacy PUBLIC_TO_EVERYONE

# 文案和定时时间都由命令提供
python scripts/publish_local.py video.mp4 \
  --title "Título" \
  --body "Texto del video" \
  --tags "#retro #digicam" \
  --publish-at 2026-12-01T12:00:00+08:00
```

当前版本不展示曝光、CTR、CVR 或 GMV。当前 Relay TikTok 账号没有这些字段的真实回传，界面不会用估算值代替。

## 架构

```text
Browser
  │
  └── /ops/ ── Nginx ── aitoearn-ops (FastAPI + SQLite)
                          ├── AiToEarn API  /v2/channels/...
                          ├── AiToEarn AI   /ai/chat
                          └── /data/media  公开素材
```

Ops 容器加入现有 `aitoearn-network`，读取 `aitoearn_init-data` 卷中的长期登录令牌。令牌不写入仓库、不进入浏览器。

## 前置条件

- 已用 Docker Compose 部署 AiToEarn。
- 网络名为 `aitoearn-network`。
- 初始化数据卷名为 `aitoearn_init-data`。
- 主机有 `python3`，用于幂等更新 Nginx 配置。
- AiToEarn 已配置可用的聊天模型。

如果卷名不同，请修改 `compose.yml` 中的外部卷名。

## 安装

推荐部署到 AiToEarn 目录内部：

```bash
cd /home/gxwang9/AiToEarn
git clone https://github.com/peipeijiang/aitoearn-ops.git
cd aitoearn-ops
cp .env.example .env
./install.sh
```

打开：

```text
http://152.136.42.128:8080/ops/
```

`install.sh` 会：

1. 构建并启动 `aitoearn-ops` 容器。
2. 将带标记的 `/ops/` 配置写入 AiToEarn Nginx。
3. 运行 `nginx -t`，失败时自动回滚。
4. 重载 Nginx 并等待健康检查。

默认使用腾讯云 PyPI 镜像以适配大陆服务器。其他网络可覆盖：

```bash
PIP_INDEX_URL=https://pypi.org/simple ./install.sh
```

## 配置

编辑 `.env`：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AITOEARN_API_BASE` | `http://aitoearn-server:3002` | AiToEarn 后端 |
| `AITOEARN_AI_BASE` | `http://aitoearn-ai:3010` | AiToEarn AI 服务 |
| `AITOEARN_TOKEN_FILE` | `/run/aitoearn/token.txt` | 自建实例长期令牌 |
| `AITOEARN_AI_MODEL` | `DeepSeek-V4.1-Flash` | 模型内部名称 |
| `OPS_PUBLIC_BASE_URL` | `http://152.136.42.128:8080/ops` | 浏览器访问与素材预览地址 |
| `OPS_MAX_UPLOAD_BYTES` | `1073741824` | 单文件上限，默认 1 GiB |
| `OPS_REQUEST_TIMEOUT` | `90` | AiToEarn 请求超时秒数 |

修改后重启：

```bash
docker compose up -d --force-recreate
docker exec aitoearn-nginx nginx -s reload
```

## AiToEarn 升级后重新打补丁

升级可能覆盖 `nginx/nginx.conf`。进入 Ops 目录执行：

```bash
git pull
./install.sh
```

安装器会保留上游配置、替换标记内的 Ops 路由并重建容器。不要手工改标记段落之外的内容。

只检查健康状态：

```bash
./doctor.sh
```

## 数据与备份

- 元数据：`data/ops.sqlite3`
- 原素材：`data/media/`
- 视频封面：`data/thumbnails/`
- 删除素材记录不会删除已发布平台作品。

备份整个 `data/` 目录即可。恢复时停止容器，放回 `data/`，再启动。

## API

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/api/health` | 服务状态 |
| `GET` | `/api/meta` | 模型和上传限制 |
| `GET` | `/api/accounts` | 当前 TikTok 账号 |
| `GET` | `/api/drafts` | 搜索和筛选素材 |
| `POST` | `/api/drafts` | multipart 上传 |
| `PATCH` | `/api/drafts/{id}` | 保存标题、正文、标签 |
| `POST` | `/api/drafts/{id}/ai` | 生成文案 |
| `POST` | `/api/drafts/{id}/publish` | 创建 AiToEarn 发布 Flow |
| `POST` | `/api/drafts/{id}/refresh` | 刷新发布状态 |

## 兼容性边界

- 当前发布版本面向 TikTok 视频账号。
- TikTok 图文要求一次至少 2 张图，当前单素材草稿不会提交图文，避免无效任务。
- 返回“已入队”只表示 AiToEarn 接受了发布 Flow；最终发布成功以刷新后的任务状态和作品链接为准。
- 发布前 Ops 会自动把草稿上传到 AiToEarn 素材库。Relay 账号发布时，AiToEarn 会继续把素材转存到 Relay，避免外链域名校验和回源失败。

## 卸载

```bash
./uninstall.sh
```

卸载只停止 Ops 并移除 Nginx 标记段，`data/` 保留。

