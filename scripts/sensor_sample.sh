#!/usr/bin/env bash
# One inbound sample for the non-listening estimator (run by sensor.timer).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATADIR="${BITCOIN_DATADIR:-/mnt/t7/asus-fullnode/bitcoin}"
cd "$ROOT"
bitcoin-cli -datadir="$DATADIR" getpeerinfo \
  | "$ROOT/.venv/bin/python" -m knots_network_crawler.sensor record --log "$ROOT/data/sensor.jsonl"
