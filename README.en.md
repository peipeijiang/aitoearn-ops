[简体中文](README.md) · **English**

![AiToEarn Ops](docs/assets/aitoearn-ops-hero.svg)

# AiToEarn Ops

> Publish local TikTok videos from Codex and manage accounts, assets, and publishing records on self-hosted [AiToEarn](https://github.com/yikart/AiToEarn).

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-ready-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![MCP Relay](https://img.shields.io/badge/MCP-Relay_patch-EA5A3C?style=for-the-badge)](deploy/aitoearn-mcp-relay/)
[![MIT License](https://img.shields.io/badge/License-MIT-2F855A?style=for-the-badge)](LICENSE)

Give Codex a local video, the account, and your caption and timing preferences. Use the single `aitoearn` MCP entry to publish, check status, and query account and post analytics. The web workbench also manages assets, batch OAuth authorization, and cloud workspaces.

[Install local MCP](#install-local-mcp) · [Publish from Codex](#publish-from-codex) · [Report templates](#weekly-report-and-video-performance) · [Server setup](#deployment-and-setup)

## Install local MCP

Set up the MCP on the computer that holds your videos. Codex starts the local script, which uploads files through Ops and queries publish records and analytics through the server MCP. If you do not already run AiToEarn and Ops, see [server setup](#deployment-and-setup).

### 1. Install uv and clone the repository

Install Codex and [uv](https://docs.astral.sh/uv/getting-started/installation/). On macOS you can run `brew install uv`. Clone the full repository and find the two absolute paths you need for the configuration.

```bash
git clone https://github.com/peipeijiang/aitoearn-ops.git
cd aitoearn-ops
command -v uv
printf '%s/scripts/mcp_publish.py\n' "$(pwd -P)"
```

If your clone is on the main branch, run `git pull --ff-only` and then rerun the last two commands. Use a version that includes the unified MCP change. Keep the repository directory structure because `mcp_publish.py` imports `publish_local.py` from the same directory. On first launch, `uv` prepares Python and the dependencies declared in the script.

### 2. Add one Codex configuration

Get these three values from the administrator of your self-hosted instance.

| Setting | What to enter |
| --- | --- |
| `AITOEARN_OPS_BASE_URL` | The Ops address, typically ending in `/ops`. It handles uploads, publish submissions, and draft status. |
| `AITOEARN_MCP_URL` | The server MCP address ending in `/api/unified/mcp`. It supplies publish records and analytics. |
| `AITOEARN_MCP_API_KEY` | The client key for that server MCP. The script sends it in the `x-api-key` header. |

Add the following to `~/.codex/config.toml`. Replace the placeholders with the two absolute paths from step 1 and the values from your administrator. The `.env` subsection belongs to the same `aitoearn` entry.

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

To upgrade, replace the old `[mcp_servers.aitoearn]` block and its `.http_headers` subsection. Remove the old `[mcp_servers.aitoearn-publish]` block and its `.env` subsection. Keep unrelated MCP entries. Enter the client key in your local configuration and keep the Relay key on the server.

### 3. Restart Codex and run read-only checks

Use `codex mcp list` to confirm there is one enabled AiToEarn entry named `aitoearn`. In a Codex chat, ask it to call both tools below.

| Read-only tool | Expected result |
| --- | --- |
| `list_video_publish_accounts` | The account list from Ops. Check that it includes the intended TikTok account. |
| `listChannelPlatforms` | Platform capabilities from the server MCP. |

`codex mcp list` confirms registration. A successful tool response confirms the corresponding connection. If only the three local publishing tools appear, check the server MCP URL, client key, and HTTPS connectivity. If the process fails to start, check the `uv` and script paths. If account lookup fails, check the Ops address and your access to it.

## Publish from Codex

Give Codex an absolute path it can read and the name of an authorized TikTok account.

> Use aitoearn to post /absolute/path/video.mp4 to [TikTok account]. Write a Mexican Spanish caption and tags based on the footage. Submit now with private visibility, then share the link when the platform confirms publication.

| Tool | Use |
| --- | --- |
| `list_video_publish_accounts` | Match nicknames and handles to channel IDs |
| `publish_local_video` | Upload one local video and submit it with accounts, visibility, timing, and optional AI copy |
| `get_video_publish_status` | Look up the status and available post link by `draft_id` |

Local publishing defaults to `SELF_ONLY`. Set `PUBLIC_TO_EVERYONE` explicitly for a public post. Use ISO 8601 with a time zone for scheduling. Submit each video with its intended accounts. `queued` means the service accepted the job. `published` means the platform confirmed it. For `unknown`, save the `draft_id` and check its status before retrying. Operators can stay in Codex. The server-side Ops API still handles uploads and status updates.

## Capabilities

| Capability | What it does | Where to use it |
| --- | --- | --- |
| Local video publishing | File upload, visual captions, immediate or scheduled submission, account selection, and status lookup | `aitoearn` MCP or the [CLI](#publish-with-the-local-cli) |
| Asset workbench | Media library, deduplication, thumbnails, metadata, filters, caption editing, and status recovery | `/ops/` |
| Remote MCP | Publish URLs, reschedule, cancel, read publish records and works, manage drafts and media, query platform parameters and analytics | [`aitoearn` MCP](#install-the-mcp-relay-patch) |
| TikTok authorization | Single and batch tasks, authorization viewer, operator takeover, retry, cancellation, and result checks | Batch authorization in `/ops/`. [Authorization viewer guide](docs/authorization-viewer.md) |
| Proxies and cloud workspaces | Mihomo subscription or YAML management, node selection and latency tests, persistent browser sessions, remote control, execution history, and schedules | [Cloud Workspace](docs/cloud.md) |
| Relay maintenance | [Account mapping sync](deploy/relay-account-sync/), [channel connection patch](deploy/relay-channel-connect/), and [log redaction](deploy/log-redaction/) | Follow each deployment guide |
| Analytics and reporting | Account and video metrics, offline weekly report and video performance templates | `aitoearn` MCP and [report templates](reports/templates/) |

Create authorization tasks in the batch workbench at `/ops/`, then check their results or take over the authorization viewer. Open cloud workspaces at `/ops/cloud-space` or from the main sidebar after applying the optional Web patch. Each workspace keeps a separate Chromium profile. Workspaces share host resources.

![AiToEarn Ops library](docs/assets/ops-workspace.png)

## Weekly report and video performance

- The [weekly report template](reports/templates/weekly-report.html) covers publishing, video results, accounts, Git engineering work, and next actions.
- The [video performance template](reports/templates/video-performance.html) shows confirmed posts, plays and interactions, publishing cadence, account coverage, and a post ledger.

Keep the shared files in `reports/templates/`. Follow the [template instructions](reports/templates/) to replace the sample data embedded in each HTML file, then open it in a browser. Query `listChannelPublishRecords`, `listChannelWorks`, `getChannelAccountAnalytics`, and `getChannelWorkAnalytics` for data. The templates render offline and distinguish reported zero values from missing metrics and works omitted from the list.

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

## Deployment and setup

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
```

Set `OPS_PUBLIC_BASE_URL` in `.env` so that it is reachable by both:

1. The browser.
2. The AiToEarn AI container, because this URL is sent in multimodal image messages.

Save `.env`, run `./install.sh`, and open:

```text
https://YOUR_HOST:PORT/ops/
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

Replace the account ID and a future publish time:

```bash
python scripts/publish_local.py /absolute/path/video.mp4 \
  --account-id tiktok_xxx \
  --title "Título" \
  --body "Texto del video" \
  --tags "#retro #digicam" \
  --publish-at 2099-01-01T12:00:00+08:00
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

The unified entry connects to the server MCP at `AITOEARN_MCP_URL` with the self-hosted MCP API key configured above. Keep the separate Relay key on the server.

## Architecture

```mermaid
flowchart TD
    B["Browser"]:::client
    M["Codex starts local aitoearn MCP"]:::client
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
    M -->|Upload files or forward queries| N
    N -->|Remote MCP| A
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

Ops uses its own SQLite database and media directory. Normal publishing uses the existing AiToEarn Web image. The cloud workspace sidebar has an optional Web patch. The long-lived login token is mounted read-only from the initialization volume and stays on the server.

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
> Protect the general Ops asset and publishing API with a trusted network or an authenticated proxy. Cloud workspace authentication and authorization viewer sessions cover their own endpoints. HTTPS encrypts transport.

- Web/API publishing defaults to `PUBLIC_TO_EVERYONE`. The local CLI and the local video tool in `aitoearn` default to `SELF_ONLY`.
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
pip install -r requirements-dev.txt
pytest -q
```

Running FastAPI locally requires a writable `OPS_DATA_DIR` plus reachable AiToEarn API and AI endpoints and a valid token.

## Known limitations

- The current publishing flow supports TikTok video only. TikTok image posts require at least two images, and Ops does not yet provide the full image-post workflow.
- MCP and the Ops library use separate draft stores.
- TikTok comments, engagement functions, and updates to published posts are not supported.
- The general Ops asset API has no multi-tenant RBAC or signed media URLs. Cloud workspaces have single-operator authentication.
- The repository has no CI, tagged release, or public live demo yet.

## Sync existing Relay accounts

Map an account already authorized through Relay to a self-hosted channel with the [Relay account sync utilities](deploy/relay-account-sync/). Start with a read-only check, then sync the account by handle. Sync maps the account. Verify publishing separately.

## License

[MIT](LICENSE)
