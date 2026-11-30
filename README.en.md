[简体中文](README.md) · **English**

![AiToEarn Ops](docs/assets/aitoearn-ops-hero.svg)

# AiToEarn Ops

> A local-first creative operations layer for [AiToEarn](https://github.com/yikart/AiToEarn), covering asset management, visual captions, TikTok publishing, and Relay-aware MCP operations.

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-ready-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![MCP Relay](https://img.shields.io/badge/MCP-Relay_patch-EA5A3C?style=for-the-badge)](deploy/aitoearn-mcp-relay/)
[![MIT License](https://img.shields.io/badge/License-MIT-2F855A?style=for-the-badge)](LICENSE)

AiToEarn Ops runs beside an existing AiToEarn deployment. It keeps videos and metadata in its own SQLite database and media directory, uses AiToEarn's configured multimodal model to understand frames and write captions, then publishes through AiToEarn flows to TikTok.

The repository also includes an [MCP Relay patch](deploy/aitoearn-mcp-relay/) that restores MCP publishing, task management, work lookup, and analytics for official Relay-backed accounts on a self-hosted AiToEarn instance.

![AiToEarn Ops library](docs/assets/ops-workspace.png)

## Three entry points

| Entry point | Best for | Default behavior |
| --- | --- | --- |
| Web library | Upload, preview, generate copy, and publish interactively | API/UI defaults to `PUBLIC_TO_EVERYONE` |
| Local publish CLI | Hand a local video path directly to Ops | Defaults to `SELF_ONLY`; public visibility must be explicit |
| MCP Relay patch | Operate official Relay accounts from Codex or another MCP client | Does not replace the AiToEarn Web image |

## Core capabilities

### Local-first asset library

- Upload MP4, MOV, and WebM files with a default 1 GiB limit.
- Deduplicate uploads with SHA-256 and reuse existing assets.
- Extract a poster frame, dimensions, duration, and file metadata.
- Search and filter by title, body, tags, filename, media type, and publish state.

### Vision-based AI copy

- Extract up to five representative video frames.
- Generate an objective visual summary through AiToEarn's configured multimodal model.
- Produce three title candidates, a caption, and three to five niche hashtags.
- Support Mexican Spanish, Simplified Chinese, and American English.
- Offer natural, curiosity, humor, and conversion-oriented tones.

### TikTok publishing and status recovery

- Create an AiToEarn publish flow directly from a library asset.
- Support public, mutual-follow, follower-only, and private visibility.
- Support immediate and scheduled publishing.
- Refresh AiToEarn task status and the final TikTok work link.
- Treat `queued` as submission only. A refreshed task and TikTok URL are required to confirm publication.

### Local video CLI

No pre-existing video URL or SSH access is required:

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --ai
```

The CLI uploads through the Ops HTTP API, generates copy, selects the only available TikTok account, and creates a `SELF_ONLY` publish flow.

### MCP Relay compatibility patch

On a self-hosted AiToEarn instance, MCP originally returned `This account requires relay` for official Relay accounts. This patch maps publishing, tasks, works, platform categories, and analytics to the official Relay and preserves official business errors.

![MCP capability map](deploy/aitoearn-mcp-relay/capability-map.svg)

See [CAPABILITY_MATRIX.md](deploy/aitoearn-mcp-relay/CAPABILITY_MATRIX.md) for per-tool verification status.

## Quick start

### Prerequisites

- A running AiToEarn Docker Compose deployment.
- A Docker network named `aitoearn-network`.
- An initialization volume named `aitoearn_init-data`.
- `python3` on the host for idempotent Nginx updates.
- A working text or multimodal model configured in AiToEarn.

Change [compose.yml](compose.yml) if your real network or volume names differ.

### Install the Ops library

Place the repository inside the AiToEarn deployment directory:

```bash
cd /path/to/AiToEarn
git clone https://github.com/peipeijiang/aitoearn-ops.git
cd aitoearn-ops
cp .env.example .env
./install.sh
```

Set `OPS_PUBLIC_BASE_URL` in `.env` so that it is reachable by both:

1. The browser.
2. The AiToEarn AI container, because this URL is sent in multimodal image messages.

Open:

```text
http://YOUR_HOST:8080/ops/
```

The installer builds Ops, writes the `/ops/` Nginx route idempotently, runs `nginx -t`, rolls back on failure, and waits for the health check.

### Publish from the web UI

1. Upload or drag in a local video.
2. Add creative notes and choose a language and tone.
3. Select “识别画面并生成”, then review the title, caption, and tags.
4. Choose TikTok accounts, visibility, and publish time.
5. Publish, then refresh the asset later for the final status.

### Publish with the local CLI

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --ai
```

Publish publicly:

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --ai \
  --privacy PUBLIC_TO_EVERYONE
```

Choose an account and schedule the publish:

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --account-id tiktok_xxx \
  --title "Título" \
  --body "Texto del video" \
  --tags "#retro #digicam" \
  --publish-at 2026-12-01T12:00:00+08:00
```

Upload without publishing:

```bash
python scripts/publish_local.py /absolute/path/video.mp4 --upload-only
```

### Install the MCP Relay patch

```bash
cd /path/to/AiToEarn/aitoearn-ops
deploy/aitoearn-mcp-relay/install.sh
deploy/aitoearn-mcp-relay/verify.sh
```

The installer backs up existing overrides, recreates only `aitoearn-server`, and uses `--pull never` to avoid an accidental image upgrade.

Codex configuration:

```toml
[mcp_servers.aitoearn]
url = "http://YOUR_HOST:8080/api/unified/mcp"
startup_timeout_sec = 30

[mcp_servers.aitoearn.http_headers]
x-api-key = "YOUR_SELF_HOSTED_MCP_API_KEY"
```

The MCP server name is `aitoearn`; tools are exposed under the `mcp__aitoearn` namespace.

## Architecture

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

Ops uses its own SQLite database and media directory. It does not write to AiToEarn MongoDB or replace the AiToEarn Web image. The long-lived login token is mounted read-only from the initialization volume and is never sent to the browser.

## MCP capability snapshot

The patch currently covers 35 MCP tools. Verified capabilities include:

- Create, update, cancel, and inspect publish tasks.
- List TikTok works and resolve work details, links, and ownership.
- Query TikTok account analytics and per-work analytics.
- Create, inspect, and delete AiToEarn drafts and media.
- Read platform limits, schemas, and category lists.

TikTok currently does not support comment listing or creation, engagement functions, or updates to already published posts through this API. AI image and video generation tools have schema validation coverage but were not invoked with paid generation during testing.

## Security and operating boundaries

> [!WARNING]
> Ops has no authentication, authorization, or tenant isolation. Anyone who can reach `/ops/` can inspect accounts, upload files, delete drafts, and create publish jobs. Run it only on a trusted network or behind an authenticated proxy.

- Web/API publishing defaults to `PUBLIC_TO_EVERYONE`; the local CLI defaults to `SELF_ONLY`.
- `/media/` and thumbnails currently have no access control and use long-lived caching.
- Do not expose Ops directly to the public internet.
- Status and metrics come from AiToEarn and TikTok APIs. A zero value immediately after publishing may be data lag.
- CTR, CVR, GMV, retention, and completion rate are not currently available.

## Configuration

Edit `.env`, then recreate Ops:

```bash
docker compose up -d --force-recreate
docker exec aitoearn-nginx nginx -s reload
```

| Variable | Default | Description |
| --- | --- | --- |
| `AITOEARN_API_BASE` | `http://aitoearn-server:3002` | AiToEarn backend |
| `AITOEARN_AI_BASE` | `http://aitoearn-ai:3010` | AiToEarn AI service |
| `AITOEARN_TOKEN_FILE` | `/run/aitoearn/token.txt` | Long-lived deployment token |
| `AITOEARN_AI_MODEL` | `DeepSeek-V4.1-Flash` | Display name for the copy model |
| `OPS_PUBLIC_BASE_URL` | Example value in `.env.example` | Ops URL reachable by the browser and AiToEarn AI |
| `OPS_MAX_UPLOAD_BYTES` | `1073741824` | Maximum upload size |
| `OPS_REQUEST_TIMEOUT` | `90` | AiToEarn request timeout in seconds |

## API overview

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Service health |
| `GET` | `/api/meta` | Model and upload limits |
| `GET` | `/api/accounts` | Bound TikTok accounts |
| `GET` | `/api/drafts` | Search and filter assets |
| `POST` | `/api/drafts` | Multipart upload |
| `GET` | `/api/drafts/{id}` | Draft details |
| `PATCH` | `/api/drafts/{id}` | Update title, caption, and tags |
| `DELETE` | `/api/drafts/{id}` | Delete a draft record |
| `POST` | `/api/drafts/{id}/ai` | Vision and caption generation |
| `POST` | `/api/drafts/{id}/publish` | Create an AiToEarn publish flow |
| `POST` | `/api/drafts/{id}/refresh` | Refresh task and work link |

FastAPI's generated documentation is available at `/ops/docs` after deployment.

## Data and backup

| Data | Path |
| --- | --- |
| SQLite metadata | `data/ops.sqlite3` |
| Original videos and images | `data/media/` |
| Video posters | `data/thumbnails/` |

Back up the entire `data/` directory. To restore, stop the Ops container, place `data/` back, and restart. Deleting an Ops asset does not remove a TikTok post that was already published.

## Upgrades and maintenance

AiToEarn upgrades may overwrite the Nginx configuration:

```bash
git pull
./install.sh
```

Check only Ops:

```bash
./doctor.sh
```

The MCP patch overlays compiled files inside `aitoearn-server:latest`. After upgrading the Server image, re-check compatibility and run:

```bash
deploy/aitoearn-mcp-relay/verify.sh
```

## Development and tests

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

Running FastAPI locally requires a writable `OPS_DATA_DIR` plus reachable AiToEarn API and AI endpoints and a valid token.

## Known limitations

- The current publishing flow supports TikTok video only. TikTok image posts require at least two images, and Ops does not yet provide the full image-post workflow.
- MCP and the Ops library use separate draft stores.
- TikTok comments, engagement functions, and updates to published posts are not supported.
- Authentication, RBAC, signed media URLs, and an audit trail are not implemented.
- The repository has no CI, tagged release, or public live demo yet.

## License

[MIT](LICENSE)
