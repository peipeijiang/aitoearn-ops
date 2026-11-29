# AiToEarn MCP Relay patch

This deployment patch fixes `createChannelPublishFlow` for TikTok accounts that
are owned by the official AiToEarn Relay service while the UI and MCP server run
on a self-hosted instance.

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

## Rollback

Remove or restore the backed-up `docker-compose.override.yml`, remove
`mcp-relay-patch/channels.mcp.service.js`, then run:

```bash
cd /home/gxwang9/AiToEarn
docker compose up -d --no-deps --force-recreate --pull never aitoearn-server
```

## Upgrade note

The overlay targets the current compiled file path and service constructor.
After upgrading `aitoearn/aitoearn-server`, run `verify.sh`; if the health check
or checksum fails, regenerate the overlay from the new container image before
starting production traffic.
