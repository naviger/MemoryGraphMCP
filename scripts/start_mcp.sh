#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

RUN_DIR="$REPO_ROOT/.run"
CID_FILE="$RUN_DIR/memorygraphmcp.cid"
COMPOSE_FILE="$REPO_ROOT/docker-compose.yml"
CONTAINER_NAME="memorygraphmcp"
ARANGO_CONTAINER_NAME="memorygraphmcp-arangodb"
EMBED_CONTAINER_NAME="mgmcp-ollama-embed"
DOCKER_NETWORK_NAME="memorygraphmcp-net"
IMAGE_NAME="memorygraphmcp:local"
mkdir -p "$RUN_DIR"

COMPOSE_CMD=()
if command -v docker-compose >/dev/null 2>&1; then
  COMPOSE_CMD=(docker-compose)
elif docker compose version >/dev/null 2>&1; then
  COMPOSE_CMD=(docker compose)
else
  echo "❌ Docker Compose is not available. Install docker-compose or the Docker Compose plugin."
  exit 1
fi

if [[ -f "$REPO_ROOT/.env" ]]; then
  set -a
  source "$REPO_ROOT/.env"
  set +a
fi

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY="localhost,127.0.0.1,0.0.0.0,host.docker.internal,.local,.internal"
export no_proxy="${NO_PROXY}"

: "${KEYCLOAK_URL:=http://localhost:8080}"
: "${KEYCLOAK_REALM:=naviger}"
: "${KEYCLOAK_CLIENT_ID:=memorygraphmcp}"
: "${KEYCLOAK_CLIENT_SECRET:=}"
: "${ARANGO_HOST:=http://localhost:8530}"
: "${ARANGO_DATABASE:=architecture}"
: "${ARANGO_USERNAME:=architect}"
: "${ARANGO_PASSWORD:=}"
: "${ARANGO_ROOT_PASSWORD:=${ARANGO_PASSWORD:?Set ARANGO_PASSWORD or ARANGO_ROOT_PASSWORD in .env}}"
: "${MGMCP_AUTH_REQUIRED:=true}"
: "${MGMCP_AUTH_MODE:=oidc_proxy}"
: "${MGMCP_HTTP_HOST:=0.0.0.0}"
: "${MGMCP_HTTP_PORT:=3100}"
: "${MGMCP_REVIEW_PORT:=3200}"
: "${MGMCP_MCP_MOUNT_PATH:=/mcp}"
: "${MGMCP_EMBED_OLLAMA_BASE_URL:=http://localhost:11435}"
: "${MGMCP_EMBED_MODEL:=nomic-embed-text}"
: "${MGMCP_EMBED_AUTO_PULL:=true}"
: "${MGMCP_EMBED_REQUIRE_READY:=false}"
: "${MGMCP_EMBED_TIMEOUT_SECONDS:=30}"
: "${MGMCP_DOCKER_BUILD:=true}"
: "${MGMCP_DOCKER_NETWORK_MODE:=bridge}"

is_port_in_use() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

wait_for_container_exit() {
  local container_name="$1"
  local timeout_seconds="${2:-15}"
  local waited=0
  while docker ps --format '{{.Names}}' | grep -qx "$container_name"; do
    if (( waited >= timeout_seconds )); then
      return 1
    fi
    sleep 1
    ((waited+=1))
  done
  return 0
}

rewrite_localhost_url_for_container() {
  local url="$1"

  if [[ "$MGMCP_DOCKER_NETWORK_MODE" == "host" ]]; then
    printf '%s' "$url"
    return
  fi

  case "$url" in
    http://localhost*|https://localhost*|http://127.0.0.1*|https://127.0.0.1*|http://0.0.0.0*|https://0.0.0.0*)
      local rewritten="${url/http://localhost/http://host.docker.internal}"
      rewritten="${rewritten/https:\/\/localhost/https:\/\/host.docker.internal}"
      rewritten="${rewritten/http:\/\/127.0.0.1/http:\/\/host.docker.internal}"
      rewritten="${rewritten/https:\/\/127.0.0.1/https:\/\/host.docker.internal}"
      rewritten="${rewritten/http:\/\/0.0.0.0/http:\/\/host.docker.internal}"
      rewritten="${rewritten/https:\/\/0.0.0.0/https:\/\/host.docker.internal}"
      printf '%s' "$rewritten"
      ;;
    *)
      printf '%s' "$url"
      ;;
  esac
}

ensure_docker_ready() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "❌ Docker CLI not found. Install Docker Desktop first."
    exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    echo "❌ Docker daemon is not running. Start Docker Desktop and retry."
    exit 1
  fi
}

ensure_docker_network() {
  if ! docker network inspect "$DOCKER_NETWORK_NAME" >/dev/null 2>&1; then
    docker network create "$DOCKER_NETWORK_NAME" >/dev/null
  fi
}

is_localhost_url() {
  local url="$1"
  [[ "$url" == http://localhost* || "$url" == https://localhost* || "$url" == http://127.0.0.1* || "$url" == https://127.0.0.1* ]]
}

configure_docker_network_mode() {
  echo "ℹ️ Using Docker network mode: ${MGMCP_DOCKER_NETWORK_MODE}"
  # if is_localhost_url "$KEYCLOAK_URL" || is_localhost_url "$ARANGO_HOST"; then
  #   MGMCP_DOCKER_NETWORK_MODE="host"
  #   echo "ℹ️ Localhost endpoints detected; using Docker network mode: host"
  # fi
}

stop_existing_container_if_running() {
  local existing_id
  existing_id="$(docker ps -aq --filter "name=^/${CONTAINER_NAME}$")"

  if [[ -n "$existing_id" ]]; then
    if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
      echo "ℹ️ Stopping existing MemoryGraphMCP container (${CONTAINER_NAME})..."
      docker stop "$CONTAINER_NAME" >/dev/null || true
      if wait_for_container_exit "$CONTAINER_NAME" 20; then
        echo "✅ Existing container stopped (${CONTAINER_NAME})."
      else
        echo "⚠️ Graceful stop timed out for ${CONTAINER_NAME}. Forcing removal..."
        docker rm -f "$CONTAINER_NAME" >/dev/null || true
        if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
          echo "❌ Unable to stop existing container (${CONTAINER_NAME})."
          exit 1
        else
          echo "✅ Existing container force-stopped (${CONTAINER_NAME})."
        fi
      fi
    fi

    if docker ps -aq --filter "name=^/${CONTAINER_NAME}$" >/dev/null; then
      docker rm "$CONTAINER_NAME" >/dev/null 2>&1 || true
    fi
  fi

  rm -f "$CID_FILE"

  if is_port_in_use "$MGMCP_HTTP_PORT"; then
    echo "❌ Port ${MGMCP_HTTP_PORT} is still in use after stop attempt."
    echo "   Refusing to start to avoid colliding with another process."
    lsof -nP -iTCP:"$MGMCP_HTTP_PORT" -sTCP:LISTEN || true
    exit 1
  fi
}

stop_existing_arangodb_container_if_running() {
  echo "ℹ️ Resetting ArangoDB container via Docker Compose..."
  ARANGO_ROOT_PASSWORD="$ARANGO_ROOT_PASSWORD" "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" down --remove-orphans >/dev/null 2>&1 || true

  if docker ps -aq --filter "name=^/${ARANGO_CONTAINER_NAME}$" >/dev/null; then
    docker rm -f "$ARANGO_CONTAINER_NAME" >/dev/null 2>&1 || true
  fi

  if is_port_in_use 8530; then
    echo "❌ Port 8530 is already in use."
    echo "   Refusing to start ArangoDB to avoid colliding with another process."
    lsof -nP -iTCP:8530 -sTCP:LISTEN || true
    exit 1
  fi
}

start_compose_stack() {
  echo "ℹ️ Starting Docker Compose stack for MCP infrastructure..."
  ARANGO_ROOT_PASSWORD="$ARANGO_ROOT_PASSWORD" "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" up -d arangodb mgmcp-ollama-embed

  local waited=0
  until curl -sf -u "root:${ARANGO_ROOT_PASSWORD}" "http://localhost:8530/_api/version" >/dev/null 2>&1 && curl -sf "http://localhost:11435/api/tags" >/dev/null 2>&1; do
    if (( waited >= 90 )); then
      echo "❌ Timed out waiting for the Docker Compose stack to become ready."
      docker logs "$ARANGO_CONTAINER_NAME" || true
      docker logs "$EMBED_CONTAINER_NAME" || true
      exit 1
    fi
    sleep 2
    ((waited+=2))
  done

  if ! curl -sf -u "root:${ARANGO_ROOT_PASSWORD}" "http://localhost:8530/_api/database" | grep -q "\"${ARANGO_DATABASE}\""; then
    echo "ℹ️ Creating database ${ARANGO_DATABASE} and user ${ARANGO_USERNAME} in ArangoDB..."
    curl -sf -u "root:${ARANGO_ROOT_PASSWORD}" \
      -H "Content-Type: application/json" \
      -d "{\"name\":\"${ARANGO_DATABASE}\",\"users\":[{\"username\":\"${ARANGO_USERNAME}\",\"password\":\"${ARANGO_PASSWORD}\",\"active\":true}] }" \
      "http://localhost:8530/_api/database" >/dev/null
  fi

  echo "✅ Docker Compose infrastructure ready (ArangoDB + Ollama embed)."
}

provision_arangodb_user() {
  if [[ ! -x "$REPO_ROOT/.venv/bin/python" ]]; then
    echo "⚠️ Skipping ArangoDB user provisioning because .venv/bin/python is missing."
    return
  fi

  ARANGO_DATABASE="$ARANGO_DATABASE" \
  ARANGO_USERNAME="$ARANGO_USERNAME" \
  ARANGO_PASSWORD="$ARANGO_PASSWORD" \
  ARANGO_ROOT_PASSWORD="$ARANGO_ROOT_PASSWORD" \
  "$REPO_ROOT/.venv/bin/python" - <<'PY'
from arango import ArangoClient
import os

client = ArangoClient(hosts="http://localhost:8530")
db = client.db(name=os.environ["ARANGO_DATABASE"], username="root", password=os.environ["ARANGO_ROOT_PASSWORD"])

username = os.environ["ARANGO_USERNAME"]
password = os.environ["ARANGO_PASSWORD"]

if db.has_user(username):
    db.update_user(username, password=password, active=True, extra={})
else:
    db.create_user(username, password=password, active=True, extra={})

db.update_permission(username, "rw", os.environ["ARANGO_DATABASE"])
db.update_permission(username, "rw", "_system")
PY
}

ensure_docker_ready
ensure_docker_network
configure_docker_network_mode
stop_existing_arangodb_container_if_running
stop_existing_container_if_running
start_compose_stack
provision_arangodb_user

if [[ "${MGMCP_EMBED_AUTO_PULL:-true}" == "true" ]]; then
  echo "ℹ️ Ensuring embedding model ${MGMCP_EMBED_MODEL} is available via the MCP embed runtime..."
  MGMCP_EMBED_OLLAMA_BASE_URL="$MGMCP_EMBED_OLLAMA_BASE_URL" \
  MGMCP_EMBED_MODEL="$MGMCP_EMBED_MODEL" \
  MGMCP_EMBED_AUTO_PULL="$MGMCP_EMBED_AUTO_PULL" \
  MGMCP_EMBED_REQUIRE_READY="$MGMCP_EMBED_REQUIRE_READY" \
  MGMCP_EMBED_TIMEOUT_SECONDS="$MGMCP_EMBED_TIMEOUT_SECONDS" \
  "$REPO_ROOT/scripts/ensure_embed_model.sh" || {
    echo "⚠️ The embed-model bootstrap script reported a non-zero exit code."
    echo "   The Docker Compose Ollama service should still carry the required model preload."
  }
fi

if is_port_in_use "$MGMCP_HTTP_PORT"; then
  echo "❌ Port ${MGMCP_HTTP_PORT} is already in use."
  echo "   This MCP server will not auto-switch ports."
  echo "   Set MGMCP_HTTP_PORT and MGMCP_PUBLIC_BASE_URL explicitly in .env."
  exit 1
fi

export KEYCLOAK_URL KEYCLOAK_REALM KEYCLOAK_CLIENT_ID KEYCLOAK_CLIENT_SECRET
export ARANGO_HOST ARANGO_DATABASE ARANGO_USERNAME ARANGO_PASSWORD
export MGMCP_AUTH_REQUIRED MGMCP_AUTH_MODE MGMCP_HTTP_HOST MGMCP_HTTP_PORT MGMCP_MCP_MOUNT_PATH
PUBLIC_HOST="$MGMCP_HTTP_HOST"
if [[ "$PUBLIC_HOST" == "0.0.0.0" || "$PUBLIC_HOST" == "::" ]]; then
  PUBLIC_HOST="127.0.0.1"
fi

if [[ -z "${MGMCP_PUBLIC_BASE_URL:-}" ]]; then
  export MGMCP_PUBLIC_BASE_URL="http://${PUBLIC_HOST}:${MGMCP_HTTP_PORT}"
else
  export MGMCP_PUBLIC_BASE_URL="${MGMCP_PUBLIC_BASE_URL}"
fi

echo "ℹ️ MCP endpoint: ${MGMCP_PUBLIC_BASE_URL}${MGMCP_MCP_MOUNT_PATH}"
KEYCLOAK_URL_CONTAINER="$(rewrite_localhost_url_for_container "$KEYCLOAK_URL")"
ARANGO_HOST_CONTAINER="http://${ARANGO_CONTAINER_NAME}:8529"

export MGMCP_KEYCLOAK_URL="${KEYCLOAK_URL_CONTAINER}"
export MGMCP_KEYCLOAK_REALM="${KEYCLOAK_REALM}"
export MGMCP_KEYCLOAK_CLIENT_ID="${KEYCLOAK_CLIENT_ID}"
export MGMCP_KEYCLOAK_CLIENT_SECRET="${KEYCLOAK_CLIENT_SECRET}"
: "${DEV_MODE:=false}"
export DEV_MODE

if [[ "$DEV_MODE" == "true" ]]; then
  echo "🔧 Running in development mode (storage check skipped)"
fi
export MGMCP_ARANGO_URL="${ARANGO_HOST_CONTAINER}"
export MGMCP_ARANGO_DATABASE="${ARANGO_DATABASE}"
export MGMCP_ARANGO_USERNAME="root"
export MGMCP_ARANGO_PASSWORD="${ARANGO_ROOT_PASSWORD}"
export MGMCP_EMBED_OLLAMA_BASE_URL="${MGMCP_EMBED_OLLAMA_BASE_URL}"
export MGMCP_EMBED_MODEL="${MGMCP_EMBED_MODEL}"
export MGMCP_EMBED_AUTO_PULL="${MGMCP_EMBED_AUTO_PULL}"
export MGMCP_EMBED_REQUIRE_READY="${MGMCP_EMBED_REQUIRE_READY}"
export MGMCP_EMBED_TIMEOUT_SECONDS="${MGMCP_EMBED_TIMEOUT_SECONDS}"
export MGMCP_OIDC_ISSUER="${MGMCP_OIDC_ISSUER:-${KEYCLOAK_URL%/}/realms/${KEYCLOAK_REALM}}"
export MGMCP_OIDC_AUDIENCE="${MGMCP_OIDC_AUDIENCE:-${KEYCLOAK_CLIENT_ID}}"
export MGMCP_OIDC_JWKS_URI="${MGMCP_OIDC_JWKS_URI:-${KEYCLOAK_URL_CONTAINER%/}/realms/${KEYCLOAK_REALM}/protocol/openid-connect/certs}"

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  echo "ℹ️ Preflight compile check: app/"
  "$REPO_ROOT/.venv/bin/python" -m compileall -q app
fi

app_start_flags=(-d)
if [[ "$MGMCP_DOCKER_BUILD" == "true" ]]; then
  app_start_flags+=(--build)
fi
export MGMCP_REVIEW_PORT

cleanup() {
  "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" stop review-ui memorygraphmcp >/dev/null 2>&1 || true
  rm -f "$CID_FILE"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "ℹ️ Starting MemoryGraphMCP and the review UI..."
"${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" up "${app_start_flags[@]}" memorygraphmcp review-ui

echo "✅ Docker Compose startup complete."
echo "ℹ️ Review queue: http://127.0.0.1:${MGMCP_REVIEW_PORT}/"
echo "ℹ️ Streaming combined logs (Ctrl+C to stop)."
"${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" logs -f
