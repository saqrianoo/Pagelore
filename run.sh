#!/usr/bin/env bash
# Run Pagelore.
#
#   ./run.sh                 Postgres + Qdrant in Docker, migrations, then the API
#                            with uv (auto reload). Settings: src/.env
#   ./run.sh docker          Everything in Docker: API, Postgres, Qdrant, pgAdmin.
#                            Settings: docker/env/.env.app
#   ./run.sh stop            Stop the Docker services (their data is kept).
#
# Options (local mode):
#   --extras a,b    Install these extras first (uv sync), e.g. ollama,ocr
#   --no-db         Don't start Postgres / Qdrant (they already run elsewhere)
#   --no-migrate    Skip `alembic upgrade head`
#   --no-reload     Don't restart the API when the code changes
#   --host HOST     Default 127.0.0.1
#   --port PORT     Default 8000
# Options (docker mode):
#   --extras a,b    Optional dependencies baked into the image (PAGELORE_EXTRAS)
#
# Host ports of the Docker services come from docker/.env (POSTGRES_HOST_PORT,
# QDRANT_HOST_PORT, ...); POSTGRES_PORT in src/.env must match.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE=(docker compose -f "$ROOT/docker/docker-compose.yml")

mode="local"
extras=""
start_db=1
migrate=1
reload=1
host="127.0.0.1"
port="8000"

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; }
info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        local | docker | stop) mode="$1" ;;
        --extras) [ $# -ge 2 ] || die "--extras needs a value"; extras="$2"; shift ;;
        --extras=*) extras="${1#*=}" ;;
        --no-db) start_db=0 ;;
        --no-migrate) migrate=0 ;;
        --no-reload) reload=0 ;;
        --host) [ $# -ge 2 ] || die "--host needs a value"; host="$2"; shift ;;
        --port) [ $# -ge 2 ] || die "--port needs a value"; port="$2"; shift ;;
        -h | --help) usage; exit 0 ;;
        *) die "unknown argument: $1 (see ./run.sh --help)" ;;
    esac
    shift
done

need() { command -v "$1" >/dev/null 2>&1 || die "$1 is not installed. $2"; }

# Copy an example config to its real name the first time.
from_example() {
    if [ ! -f "$2" ]; then
        cp "$1" "$2"
        info "Created ${2#"$ROOT"/} from the example: review it"
    fi
}

# A value from docker/.env (compose's own overrides), or a default.
compose_var() {
    local value=""
    if [ -f "$ROOT/docker/.env" ]; then
        value="$(sed -n "s/^$1=//p" "$ROOT/docker/.env" | tail -n 1 | tr -d "\"'")"
    fi
    echo "${value:-$2}"
}

compose_env_files() {
    from_example "$ROOT/docker/env/.env.example.postgres" "$ROOT/docker/env/.env.postgres"
    from_example "$ROOT/docker/env/.env.example.app" "$ROOT/docker/env/.env.app"
}

run_docker() {
    need docker "Install Docker: https://docs.docker.com/get-docker/"
    compose_env_files
    if [ -n "$extras" ]; then
        export PAGELORE_EXTRAS="$extras"
    fi
    info "Building and starting Pagelore, Postgres, Qdrant and pgAdmin"
    info "The first start can take a few minutes (image build, model download)"
    if ! "${COMPOSE[@]}" up -d --build --wait; then
        "${COMPOSE[@]}" logs --tail 50 fastapi || true
        die "the services did not become healthy (logs above)"
    fi
    echo
    info "API docs: http://localhost:$(compose_var APP_PORT 8000)/docs"
    info "pgAdmin:  http://localhost:$(compose_var PGADMIN_HOST_PORT 8080)"
    info "Logs:     docker compose -f docker/docker-compose.yml logs -f fastapi"
    info "Stop:     ./run.sh stop"
}

run_local() {
    need uv "Install uv: https://docs.astral.sh/uv/getting-started/installation/"
    from_example "$ROOT/src/.env.example" "$ROOT/src/.env"

    cd "$ROOT"
    if [ -n "$extras" ]; then
        local args=() list=() extra
        IFS=',' read -ra list <<<"$extras"
        for extra in "${list[@]}"; do
            if [ -n "$extra" ]; then
                args+=(--extra "$extra")
            fi
        done
        [ ${#args[@]} -gt 0 ] || die "--extras names no extra"
        info "Installing dependencies (extras: $extras)"
        uv sync "${args[@]}"
    elif [ ! -d "$ROOT/.venv" ]; then
        die "no .venv yet: run ./run.sh --extras <your providers>, e.g. --extras sentence-transformers"
    fi

    if [ "$start_db" -eq 1 ]; then
        need docker "Install Docker, or run with --no-db if Postgres is already running"
        compose_env_files
        info "Starting Postgres and Qdrant"
        "${COMPOSE[@]}" up -d --wait postgres qdrant
    fi

    cd "$ROOT/src"
    if [ "$migrate" -eq 1 ]; then
        info "Migrating the metadata DB"
        # The database settings come from src/.env, read the way the app reads
        # them; the example ini has no URL, so env.py builds it from them.
        uv run --no-sync python - <<'PY'
import os

from alembic import command
from alembic.config import Config

from utils.config import get_settings

settings = get_settings()
os.environ.update(
    POSTGRES_USERNAME=settings.POSTGRES_USERNAME,
    POSTGRES_PASSWORD=settings.POSTGRES_PASSWORD,
    POSTGRES_HOST=settings.POSTGRES_HOST,
    POSTGRES_PORT=str(settings.POSTGRES_PORT),
    POSTGRES_MAIN_DATABASE=settings.POSTGRES_MAIN_DATABASE,
)
os.chdir("models/db_schemes/pagelore")  # env.py imports `schemes` from here
command.upgrade(Config("alembic.ini.example"), "head")
PY
    fi

    local uvicorn=(uvicorn main:app --host "$host" --port "$port")
    if [ "$reload" -eq 1 ]; then
        uvicorn+=(--reload)
    fi
    info "API docs: http://$host:$port/docs (Ctrl+C to stop)"
    exec uv run --no-sync "${uvicorn[@]}"
}

case "$mode" in
    local) run_local ;;
    docker) run_docker ;;
    stop)
        need docker "Install Docker: https://docs.docker.com/get-docker/"
        info "Stopping the Docker services"
        "${COMPOSE[@]}" stop
        ;;
esac
