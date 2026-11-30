#!/usr/bin/env bash
set -euo pipefail

patch_source="$(cd "$(dirname "$0")" && pwd)"
ai_root="$(cd "$patch_source/../../.." && pwd)"
container_file="/app/apps/aitoearn-server/src/core/channels/mcp/channels.mcp.service.js"
relay_client_file="/app/apps/aitoearn-server/src/core/channels/relay/relay-client.service.js"
draft_controller_file="/app/apps/aitoearn-server/src/core/unified-mcp/draft-generation.mcp.controller.js"

cd "$ai_root"
docker compose config >/dev/null
docker exec aitoearn-server node --check "$container_file"
docker exec aitoearn-server sh -lc "grep -q 'prepareRelayPublishBody' '$container_file'"
docker exec aitoearn-server sh -lc "grep -q 'shouldForwardTaskOperation' '$container_file'"
docker exec aitoearn-server sh -lc "grep -q 'v2/channels/works' '$container_file'"
docker exec aitoearn-server sh -lc "grep -q 'v2/channels/accounts' '$container_file'"
docker exec aitoearn-server node --check "$relay_client_file"
docker exec aitoearn-server sh -lc "grep -q 'error instanceof common_2.AppException' '$relay_client_file'"
docker exec aitoearn-server node --check "$draft_controller_file"
docker exec aitoearn-server sh -lc "grep -q 'Draft task not found' '$draft_controller_file'"

expected="$(sha256sum "$patch_source/channels.mcp.service.js" | awk '{print $1}')"
actual="$(docker exec aitoearn-server sha256sum "$container_file" | awk '{print $1}')"
[[ "$expected" == "$actual" ]]
relay_expected="$(sha256sum "$patch_source/relay-client.service.js" | awk '{print $1}')"
relay_actual="$(docker exec aitoearn-server sha256sum "$relay_client_file" | awk '{print $1}')"
[[ "$relay_expected" == "$relay_actual" ]]
draft_expected="$(sha256sum "$patch_source/draft-generation.mcp.controller.js" | awk '{print $1}')"
draft_actual="$(docker exec aitoearn-server sha256sum "$draft_controller_file" | awk '{print $1}')"
[[ "$draft_expected" == "$draft_actual" ]]
curl -fsS http://127.0.0.1:8080/api/health
printf '\nMCP Relay patch verified: service=%s client=%s draft=%s\n' "$actual" "$relay_actual" "$draft_actual"
