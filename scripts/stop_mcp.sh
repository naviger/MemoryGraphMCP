#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

COMPOSE_CMD=()
if command -v docker-compose >/dev/null 2>&1; then
  COMPOSE_CMD=(docker-compose)
elif docker compose version >/dev/null 2>&1; then
  COMPOSE_CMD=(docker compose)
else
  echo "❌ Docker Compose is not available."
  exit 1
fi

"${COMPOSE_CMD[@]}" -f docker-compose.yml down --remove-orphans

echo "✅ MemoryGraphMCP stack stopped."
