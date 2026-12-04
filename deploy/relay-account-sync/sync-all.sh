#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
mode="${1:---check}"
[[ "$mode" == --check || "$mode" == --apply ]] || { echo '用法: sync-all.sh --check|--apply' >&2; exit 2; }

# Serialize runs. A timer must never start a second Nest maintenance context while
# the previous one is still importing accounts.
lock_file="${TMPDIR:-/tmp}/aitoearn-relay-account-sync.lock"
exec 9>"$lock_file"
if ! flock -w 30 9; then
  echo '{"result":"busy","message":"已有同步任务在运行"}'
  exit 0
fi

user_id="$(docker exec aitoearn-ops python -c 'import json,base64; s=open("/run/aitoearn/token.txt").read().strip().split(".")[1]; print(json.loads(base64.urlsafe_b64decode(s+"="*(-len(s)%4)))["id"])')"
[[ -n "$user_id" ]] || { echo '读取本地用户失败' >&2; exit 1; }

# Bound the container call so a stuck Nest bootstrap cannot leave the timer unit
# running forever. The import itself is idempotent and safe to retry.
exec timeout 150 docker exec -i -w /app \
  -e "SYNC_LOCAL_USER_ID=$user_id" \
  -e "SYNC_PLATFORM=${SYNC_PLATFORM:-tiktok}" \
  -e "SYNC_SINCE=${SYNC_SINCE:-}" \
  aitoearn-server node - "$mode" < "$here/sync-all.js"
