#!/usr/bin/env bash
# Deploy raspberry-scanner/ to a device (default SSH host: dinamics).
# Usage: ./scripts/deploy-to-device.sh [user@host]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:-dinamics}"
REMOTE_DIR="${REMOTE_DIR:-/opt/dinamic-raspberry-scanner}"
RSYNC_EXCLUDES=(
  --exclude '.git'
  --exclude '__pycache__'
  --exclude '.pytest_cache'
  --exclude 'node_modules'
  --exclude '.env'
)
rsync -avz --delete "${RSYNC_EXCLUDES[@]}" "${ROOT}/" "${TARGET}:${REMOTE_DIR}/"
ssh "${TARGET}" "sudo systemctl restart dinamic-raspberry-scanner && sudo systemctl is-active dinamic-raspberry-scanner"
echo "Deploy complete: ${TARGET}:${REMOTE_DIR}"