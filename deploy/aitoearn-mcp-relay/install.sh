#!/usr/bin/env bash
set -euo pipefail

patch_source="$(cd "$(dirname "$0")" && pwd)"
ai_root="$(cd "$patch_source/../../.." && pwd)"
target_dir="$ai_root/mcp-relay-patch"
backup_dir="$ai_root/backups/mcp-relay-$(date +%Y%m%d-%H%M%S)"

mkdir -p "$target_dir" "$backup_dir"
if [[ -f "$ai_root/docker-compose.override.yml" ]]; then
  cp -p "$ai_root/docker-compose.override.yml" "$backup_dir/docker-compose.override.yml"
fi
if [[ -f "$target_dir/channels.mcp.service.js" ]]; then
  cp -p "$target_dir/channels.mcp.service.js" "$backup_dir/channels.mcp.service.js"
fi
if [[ -f "$target_dir/relay-client.service.js" ]]; then
  cp -p "$target_dir/relay-client.service.js" "$backup_dir/relay-client.service.js"
fi
if [[ -f "$target_dir/draft-generation.mcp.controller.js" ]]; then
  cp -p "$target_dir/draft-generation.mcp.controller.js" "$backup_dir/draft-generation.mcp.controller.js"
fi

install -m 0644 "$patch_source/channels.mcp.service.js" "$target_dir/channels.mcp.service.js"
install -m 0644 "$patch_source/relay-client.service.js" "$target_dir/relay-client.service.js"
install -m 0644 "$patch_source/draft-generation.mcp.controller.js" "$target_dir/draft-generation.mcp.controller.js"
install -m 0644 "$patch_source/docker-compose.override.yml" "$ai_root/docker-compose.override.yml"

cd "$ai_root"
docker compose config >/dev/null
docker compose up -d --no-deps --force-recreate --pull never aitoearn-server

for _ in {1..30}; do
  if curl -fsS http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
    printf 'MCP Relay patch installed. Backup: %s\n' "$backup_dir"
    exit 0
  fi
  sleep 2
done

printf 'aitoearn-server did not become healthy. Check: docker logs aitoearn-server\n' >&2
exit 1
