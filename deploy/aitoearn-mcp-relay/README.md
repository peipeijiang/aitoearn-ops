# AiToEarn MCP Relay patch

This deployment patch makes MCP operations work for TikTok accounts that are
owned by the official AiToEarn Relay service while the UI and MCP server run on a
self-hosted instance.

## Problem

The self-hosted REST publish route catches `RelayAccountException` in the global
Relay exception filter, replaces the local account ID with its Relay reference,
and forwards the flow to `https://aitoearn.ai/api`.

The MCP tool invokes the service directly. The MCP handler turns the same
exception into a tool error before the HTTP exception filter can forward it.
The result is `This account requires relay`, with no local publish record.

## Patch behavior

- Keeps the existing local-first publish path for locally owned accounts.
- Catches `RelayAccountException` inside the channels MCP service.
- Replaces local account IDs with their official Relay references.
- Uploads local/private media URLs to official Relay assets.
- Creates the publish flow through the official Relay API.
- Leaves externally hosted media URLs unchanged.
- Routes publish task scheduling, cancellation and immediate-publish requests to
  the official Relay task API.
- Routes work listing, work detail, link resolution, ownership verification,
  account analytics and work analytics through the official Relay.
- Preserves official Relay business error codes/messages instead of rewriting
  every failure as `Relay server unavailable`.
- Validates draft-generation task IDs before calling the AI service, so malformed
  IDs return `Draft task not found` instead of `Internal server error`.

The deployment uses a compiled-JS overlay because the base deployment consumes
the prebuilt `aitoearn/aitoearn-server:latest` image.

## Install

```bash
cd /home/gxwang9/AiToEarn/aitoearn-ops
deploy/aitoearn-mcp-relay/install.sh
deploy/aitoearn-mcp-relay/verify.sh
```

The installer backs up the previous override and overlay under
`/home/gxwang9/AiToEarn/backups/mcp-relay-*`, then recreates only the
`aitoearn-server` container with `--pull never`.

## Verified

- MCP `createChannelPublishFlow` returned an official flow and TikTok task.
- A private `rustfs.local` media URL was uploaded before Relay forwarding.
- The smoke-test task was cancelled through Relay with response code `0`.
- No local database, media volume, or AiToEarn configuration file is replaced.
- TikTok work listing, detail, link resolution and ownership verification pass.
- TikTok account analytics and work analytics pass. These calls can take one to
  two minutes because they trigger the official analytics crawler.
- Scheduled publish time update and cancellation pass for an official Relay task.

See `CAPABILITY_MATRIX.md` for the per-tool verification status. TikTok comment
listing, comment creation, and engagement functions remain unsupported by the
platform itself. Paid AI image/video generation tools were not invoked merely to
test the patch.

Capability overview graphic: `capability-map.svg`.

## Rollback

Remove or restore the backed-up `docker-compose.override.yml`, remove the
`mcp-relay-patch` overlays, then run:

```bash
cd /home/gxwang9/AiToEarn
docker compose up -d --no-deps --force-recreate --pull never aitoearn-server
```

## Upgrade note

The overlay targets the current compiled file path and service constructor.
After upgrading `aitoearn/aitoearn-server`, run `verify.sh`; if the health check
or checksum fails, regenerate the overlay from the new container image before
starting production traffic.
