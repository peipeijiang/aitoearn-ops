#!/usr/bin/env bash
set -euo pipefail

patch_source="$(cd "$(dirname "$0")" && pwd)"
ai_root="$(cd "$patch_source/../../.." && pwd)"
container_file="/app/apps/aitoearn-server/src/core/channels/mcp/channels.mcp.service.js"

cd "$ai_root"
docker compose config >/dev/null
docker exec aitoearn-server node --check "$container_file"
docker exec aitoearn-server sh -lc "grep -q 'prepareRelayPublishBody' '$container_file'"

expected="$(sha256sum "$patch_source/channels.mcp.service.js" | awk '{print $1}')"
actual="$(docker exec aitoearn-server sha256sum "$container_file" | awk '{print $1}')"
[[ "$expected" == "$actual" ]]
curl -fsS http://127.0.0.1:8080/api/health
printf '\nMCP Relay patch verified: %s\n' "$actual"
