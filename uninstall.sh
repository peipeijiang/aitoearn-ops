#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
nginx_conf="${AITOEARN_NGINX_CONF:-/home/gxwang9/AiToEarn/nginx/nginx.conf}"
nginx_container="${AITOEARN_NGINX_CONTAINER:-aitoearn-nginx}"

docker compose -f "$root_dir/compose.yml" down --remove-orphans || true

if [[ -f "$nginx_conf" ]]; then
  python3 - "$nginx_conf" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
updated = re.sub(
    r"        # BEGIN AITOEARN_OPS.*?        # END AITOEARN_OPS\n?",
    "",
    text,
    flags=re.DOTALL,
)
if updated != text:
    backup = path.with_suffix(path.suffix + ".bak-ops-remove")
    backup.write_text(text, encoding="utf-8")
    path.write_text(updated, encoding="utf-8")
PY
  docker exec "$nginx_container" nginx -t
  docker exec "$nginx_container" nginx -s reload
fi

printf '%s\n' "AiToEarn Ops 已停止；data/ 中的素材和数据库已保留。"

