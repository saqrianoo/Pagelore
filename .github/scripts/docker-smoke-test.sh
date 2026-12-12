#!/usr/bin/env bash
# Start a Pagelore image and check it works end to end: the entrypoint
# migrates the metadata DB, the app starts, and a document can be indexed and
# retrieved with the image's embedding model.
#
#   .github/scripts/docker-smoke-test.sh <image> [EMBEDDING_PROVIDER]
#
# Needs a Postgres the container can reach on localhost (it runs with
# --network host), set with POSTGRES_* (defaults: the CI service container).
# The vector DB is embedded Qdrant, so nothing else is needed. The embedding
# model downloads on first start.
set -euo pipefail

IMAGE="$1"
PROVIDER="${2:-SENTENCE_TRANSFORMERS}"
NAME="pagelore-smoke-$$"
API="http://localhost:${APP_PORT:-8000}/api/v1"
TIMEOUT_SECONDS="${SMOKE_TIMEOUT_SECONDS:-300}"

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        echo "::group::Container logs"
        docker logs "$NAME" 2>&1 | tail -n 200 || true
        echo "::endgroup::"
    fi
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    exit "$status"
}
trap cleanup EXIT

fail() { echo "Smoke test failed: $*" >&2; exit 1; }

# POST JSON; prints the response body, fails on an unexpected status.
post() {
    local path="$1" body="$2" expect="$3" out code
    out=$(mktemp)
    code=$(curl -sS -o "$out" -w '%{http_code}' -X POST "$API$path" \
        -H 'Content-Type: application/json' -d "$body")
    if [ "$code" != "$expect" ]; then
        cat "$out" >&2
        fail "POST $path returned $code, expected $expect"
    fi
    cat "$out"
}

json() { python3 -c "import json, sys; data = json.load(sys.stdin); print($1)"; }

echo "Starting $IMAGE with EMBEDDING_PROVIDER=$PROVIDER"
docker run -d --name "$NAME" --network host \
    -e APP_NAME=pagelore-smoke -e APP_VERSION=smoke \
    -e POSTGRES_HOST="${POSTGRES_HOST:-localhost}" \
    -e POSTGRES_PORT="${POSTGRES_PORT:-5432}" \
    -e POSTGRES_USERNAME="${POSTGRES_USERNAME:-pagelore}" \
    -e POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-pagelore}" \
    -e POSTGRES_MAIN_DATABASE="${POSTGRES_MAIN_DATABASE:-pagelore}" \
    -e VECTOR_DB_BACKEND=QDRANT -e VECTOR_DB_URL= \
    -e EMBEDDING_PROVIDER="$PROVIDER" \
    "$IMAGE" >/dev/null

echo "Waiting for the API (up to ${TIMEOUT_SECONDS}s; the first start downloads the model)"
deadline=$((SECONDS + TIMEOUT_SECONDS))
until curl -fsS "$API/" >/dev/null 2>&1; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" != "true" ]; then
        fail "the container exited"
    fi
    [ "$SECONDS" -lt "$deadline" ] || fail "the API did not start in ${TIMEOUT_SECONDS}s"
    sleep 3
done
echo "Health: $(curl -fsS "$API/")"
curl -fsS -o /dev/null "http://localhost:${APP_PORT:-8000}/docs" || fail "/docs is not served"

project_id=$(post /projects '{"project_name": "smoke"}' 201 | json 'data["project_id"]')

status=$(post "/projects/$project_id/documents/text" '{"items": [{
    "text": "Pagelore keeps projects and documents in Postgres. Each chunk is embedded and stored in a vector database, so a question finds the passages that answer it.",
    "file_name": "smoke.txt"}]}' 200 | json 'data["results"][0]["status"]')
[ "$status" = "indexed" ] || fail "the document was not indexed (status: $status)"

results=$(post "/projects/$project_id/retrieve" \
    '{"query": "Where are the documents kept?", "top_k": 3}' 200 \
    | json 'len(data["results"])')
[ "$results" -ge 1 ] || fail "retrieval returned no results"

# The MCP server (/mcp): its search tool finds the same document.
out=$(mktemp)
code=$(curl -sS -o "$out" -w '%{http_code}' -X POST "http://localhost:${APP_PORT:-8000}/mcp" \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -H 'MCP-Protocol-Version: 2025-06-18' \
    -d "{\"jsonrpc\": \"2.0\", \"id\": 1, \"method\": \"tools/call\", \"params\": {
        \"name\": \"search\", \"arguments\": {\"query\": \"Where are the documents kept?\",
        \"project_ids\": [$project_id], \"top_k\": 1}}}")
[ "$code" = "200" ] || { cat "$out" >&2; fail "POST /mcp returned $code, expected 200"; }
found=$(json 'json.loads(data["result"]["content"][0]["text"])["results"][0]["file_name"]' < "$out")
[ "$found" = "smoke.txt" ] || fail "the MCP search tool found '$found', not smoke.txt"

echo "Smoke test passed: migrated, started, indexed and retrieved ($results result(s)), also through MCP."
