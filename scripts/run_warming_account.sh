#!/usr/bin/env bash
# Render and start one warming container for one account.
# Usage: run_warming_account.sh ACCOUNT_ID "socks5://user:pass@HOST:PORT" [EXPECTED_IP]
set -euo pipefail
account="${1:?account id}"
proxy="${2:?proxy url}"
expected="${3:-}"
cd "$(dirname "$0")/.."
mkdir -p "data/warming_profiles/$account"
WARMING_ACCOUNT="$account" WARMING_PROXY="$proxy" WARMING_EXPECTED_IP="$expected" \
  docker compose -f docker-compose.warming.yml up -d --build
echo "started warming-$account; follow with: docker logs -f warming-$account"
