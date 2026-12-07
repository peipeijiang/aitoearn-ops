#!/usr/bin/env bash
# Fails closed: no proxy, no network, no warming.
set -euo pipefail

if [ -z "${WARMING_PROXY:-}" ]; then
  echo "[warming] WARMING_PROXY is not set; refusing to start a leaking container" >&2
  exit 2
fi

scheme="${WARMING_PROXY%%://*}"
rest="${WARMING_PROXY#*://}"
hostport="${rest%%@*}"
proxy_host="${hostport%:*}"
proxy_port="${hostport##*:}"
echo "[warming] exit address: $scheme://$proxy_host:$proxy_port"

# Resolve once, inside the container: the rules must not depend on DNS later.
mapfile -t proxy_ips < <(getent ahostsv4 "$proxy_host" | awk '{print $1}' | sort -u)
if [ "${#proxy_ips[@]}" -eq 0 ]; then
  echo "[warming] cannot resolve proxy host $proxy_host" >&2
  exit 3
fi

# Default deny egress. Only loopback, the Docker DNS resolver and the proxy
# itself stay reachable; everything else — including DNS to the internet and
# link-local metadata — is dropped rather than rejected so scans see a black hole.
iptables -F OUTPUT
iptables -P OUTPUT DROP
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -d 127.0.0.11 -j ACCEPT          # Docker embedded DNS (proxy hostname only)
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
for ip in "${proxy_ips[@]}"; do
  iptables -A OUTPUT -d "$ip" -p tcp --dport "$proxy_port" -j ACCEPT
done
iptables -A OUTPUT -d 169.254.169.254 -j DROP        # cloud metadata
iptables -A OUTPUT -j DROP
if command -v ip6tables >/dev/null 2>&1; then
  ip6tables -F OUTPUT 2>/dev/null || true
  ip6tables -P OUTPUT DROP 2>/dev/null || true
fi

# Prove the exit works before any account touches the browser.
if ! egress_ip="$(curl -sS -m 15 --proxy "$WARMING_PROXY" https://api.ipify.org)"; then
  echo "[warming] exit probe failed; keeping the container offline" >&2
  exit 4
fi
echo "[warming] exit IP: $egress_ip"
if [ -n "${WARMING_EXPECTED_IP:-}" ] && [ "$egress_ip" != "$WARMING_EXPECTED_IP" ]; then
  echo "[warming] exit IP $egress_ip != expected $WARMING_EXPECTED_IP; refusing to start" >&2
  exit 5
fi

if [ "${WARMING_CHECK_ONLY:-0}" = "1" ]; then
  echo "[warming] check-only run finished"
  exit 0
fi

echo "[warming] ready"
exec "$@"
