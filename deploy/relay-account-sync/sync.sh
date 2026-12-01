#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
[[ $# == 3 && ( "$3" == --check || "$3" == --apply ) ]] || { echo '用法: sync.sh <platform> <username> --check|--apply' >&2; exit 2; }
user_id="$(docker exec aitoearn-ops python -c 'import json,base64; s=open("/run/aitoearn/token.txt").read().strip().split(".")[1]; print(json.loads(base64.urlsafe_b64decode(s+"="*(-len(s)%4)))["id"])')"
[[ -n "$user_id" ]] || { echo '读取本地用户失败' >&2; exit 1; }
docker exec -i -w /app -e "SYNC_LOCAL_USER_ID=$user_id" aitoearn-server node - "$1" "$2" "$3" < "$here/sync.js"
