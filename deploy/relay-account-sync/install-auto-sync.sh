#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

[[ "$(id -u)" == 0 ]] || { echo '请用 root 安装 systemd 定时器' >&2; exit 1; }
command -v systemctl >/dev/null || { echo '缺少 systemctl' >&2; exit 1; }

state_dir=/etc/aitoearn-relay-sync
unit_dir=/etc/systemd/system
install -d -m 0755 "$state_dir"

# Keep the first cutoff stable across reinstalls. Accounts older than this are
# never imported automatically; the exact manual sync tool remains available.
if [[ ! -f "$state_dir/env" ]]; then
  since="$(date -u -d '10 minutes ago' +%Y-%m-%dT%H:%M:%SZ)"
  printf 'SYNC_SINCE=%s\n' "$since" > "$state_dir/env"
  chmod 0644 "$state_dir/env"
fi

cat > "$unit_dir/aitoearn-relay-sync.service" <<EOF
[Unit]
Description=Reconcile AiToEarn relay accounts into the self-hosted instance
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=oneshot
WorkingDirectory=$repo
EnvironmentFile=$state_dir/env
ExecStart=/usr/bin/env bash $repo/deploy/relay-account-sync/sync-all.sh --apply
TimeoutStartSec=180
Nice=10
EOF

cat > "$unit_dir/aitoearn-relay-sync.timer" <<'EOF'
[Unit]
Description=Periodically reconcile AiToEarn relay accounts

[Timer]
OnBootSec=90s
OnUnitActiveSec=2min
AccuracySec=15s
Unit=aitoearn-relay-sync.service

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now aitoearn-relay-sync.timer
systemctl start aitoearn-relay-sync.service

echo "installed: aitoearn-relay-sync.timer (every 2min, cutoff $(sed -n 's/^SYNC_SINCE=//p' "$state_dir/env"))"
systemctl --no-pager --full status aitoearn-relay-sync.timer | sed -n '1,8p'
