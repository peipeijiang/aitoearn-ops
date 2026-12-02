#!/usr/bin/env bash
set -euo pipefail

base_url="${OPS_URL:-https://152.136.42.128:8080/ops}"
curl -fsS "$base_url/api/health"
printf '\n'
curl -fsS "$base_url/api/meta"
printf '\n'
curl -fsS "$base_url/api/accounts" | head -c 2000
printf '\n%s\n' "Ops 路由、公开素材域名和 AiToEarn 账号读取均可用。"

