#!/usr/bin/env bash
set -euo pipefail

: "${MGMCP_EMBED_OLLAMA_BASE_URL:=http://localhost:11435}"
: "${MGMCP_EMBED_MODEL:=nomic-embed-text}"
: "${MGMCP_EMBED_AUTO_PULL:=true}"
: "${MGMCP_EMBED_REQUIRE_READY:=false}"
: "${MGMCP_EMBED_TIMEOUT_SECONDS:=30}"

curl --silent --show-error --fail "${MGMCP_EMBED_OLLAMA_BASE_URL}/api/tags" >/dev/null || {
  echo "Embedding Ollama service unavailable at ${MGMCP_EMBED_OLLAMA_BASE_URL}"
  if [[ "${MGMCP_EMBED_REQUIRE_READY:-false}" == "true" ]]; then
    exit 1
  fi
  echo "Degraded mode enabled; MCP will continue without embedding capability"
  exit 0
}

if [[ "${MGMCP_EMBED_AUTO_PULL:-true}" != "true" ]]; then
  echo "Embedding auto-pull disabled; using existing model if present"
  exit 0
fi

echo "Pulling embedding model ${MGMCP_EMBED_MODEL} via ${MGMCP_EMBED_OLLAMA_BASE_URL}"
curl --silent --show-error --fail -X POST "${MGMCP_EMBED_OLLAMA_BASE_URL}/api/pull" \
  -H 'Content-Type: application/json' \
  -d "{\"name\":\"${MGMCP_EMBED_MODEL}\"}" >/tmp/mgmcp_embed_pull.json || {
  echo "Failed to pull embedding model ${MGMCP_EMBED_MODEL}"
  if [[ "${MGMCP_EMBED_REQUIRE_READY:-false}" == "true" ]]; then
    exit 1
  fi
  exit 0
}

probe_payload='{"model":"'"${MGMCP_EMBED_MODEL}"'","input":"probe"}'
response=$(curl --silent --show-error --fail -X POST "${MGMCP_EMBED_OLLAMA_BASE_URL}/api/embed" \
  -H 'Content-Type: application/json' \
  -d "${probe_payload}") || {
  echo "Embedding probe failed for model ${MGMCP_EMBED_MODEL}"
  if [[ "${MGMCP_EMBED_REQUIRE_READY:-false}" == "true" ]]; then
    exit 1
  fi
  exit 0
}

printf '%s\n' "$response" | grep -q '"embeddings"\|"embedding"' || {
  echo "Embedding probe response did not include a vector payload"
  if [[ "${MGMCP_EMBED_REQUIRE_READY:-false}" == "true" ]]; then
    exit 1
  fi
  exit 0
}

echo "Embedding capability ready for model ${MGMCP_EMBED_MODEL}"
