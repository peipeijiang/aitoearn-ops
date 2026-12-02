#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
nginx_conf="${AITOEARN_NGINX_CONF:-/home/gxwang9/AiToEarn/nginx/nginx.conf}"
nginx_container="${AITOEARN_NGINX_CONTAINER:-aitoearn-nginx}"

if ! command -v docker >/dev/null 2>&1; then
  printf '%s\n' "未找到 docker 命令" >&2
  exit 1
fi

if [[ ! -f "$root_dir/.env" ]]; then
  cp "$root_dir/.env.example" "$root_dir/.env"
  printf '%s\n' "已创建 .env；如需修改公开 URL 或模型，请编辑 $root_dir/.env 后重跑。"
fi

install -d -m 0755 "$root_dir/data" "$root_dir/data/media" "$root_dir/data/thumbnails"
if [[ "$(id -u)" == "0" ]]; then
  chown -R 10001:10001 "$root_dir/data"
fi
docker network inspect aitoearn-network >/dev/null
docker volume inspect aitoearn_init-data >/dev/null
docker compose -f "$root_dir/compose.yml" up -d --build

python3 "$root_dir/deploy/patch_nginx.py" \
  --nginx "$nginx_conf" \
  --container "$nginx_container"

printf '%s\n' "等待 Ops 服务健康检查…"
for _ in $(seq 1 30); do
  if docker inspect aitoearn-ops --format '{{.State.Health.Status}}' 2>/dev/null | grep -qx healthy; then
    printf '%s\n' "部署完成：https://152.136.42.128:8080/ops/"
    exit 0
  fi
  sleep 2
done

docker logs --tail 80 aitoearn-ops >&2
printf '%s\n' "Ops 容器未在限定时间内通过健康检查" >&2
exit 1

