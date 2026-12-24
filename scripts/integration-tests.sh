#!/usr/bin/env bash
# Isolated integration harness: pinned containers, bootstrap, migrate, pytest.
# Usage: ./scripts/integration-tests.sh --slice foundation [--test {roles|provisioning|isolation|pool|audit-api|api|explain|smoke|ingest-db}]
set -euo pipefail

usage() {
  sed -n '2,4p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

SLICE=""
TEST_FILTER=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --slice)
      [[ $# -ge 2 ]] || { echo "integration-tests: --slice needs a value" >&2; exit 2; }
      SLICE="$2"
      shift 2
      ;;
    --test)
      [[ $# -ge 2 ]] || { echo "integration-tests: --test needs a value" >&2; exit 2; }
      TEST_FILTER="$2"
      shift 2
      ;;
    *)
      echo "integration-tests: unexpected argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done
if [[ "$SLICE" != "foundation" ]]; then
  echo "integration-tests: only --slice foundation is supported (got: ${SLICE:-empty})" >&2
  exit 2
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if ! docker info >/dev/null 2>&1; then
  echo "integration-tests: Docker daemon unavailable; refusing to report unverified tests as green" >&2
  exit 3
fi

TMP_DIR="$(mktemp -d)"
ENV_FILE="$TMP_DIR/integration.env"
PROJECT_NAME="ragg_integration_$$"

read -r POSTGRES_PORT REDIS_PORT MINIO_API_PORT MINIO_CONSOLE_PORT < <(
  python3 - <<'PY'
import socket
sockets = []
ports = []
for _ in range(4):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sockets.append(sock)
    ports.append(str(sock.getsockname()[1]))
print(" ".join(ports))
PY
)

cat > "$ENV_FILE" <<EOF
ENV=test
EVAL_LOG_QUERIES=false
POSTGRES_DB=hybrid_rag_test
POSTGRES_ADMIN_USER=postgres
POSTGRES_ADMIN_PASSWORD=integration-admin-password
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=${POSTGRES_PORT}
RAG_APP_DB_USER=rag_app
RAG_APP_DB_PASSWORD=integration-app-password
RAG_MIGRATOR_DB_USER=rag_migrator
RAG_MIGRATOR_DB_PASSWORD=integration-migrator-password
RAG_PROVISIONER_DB_USER=rag_provisioner
RAG_PROVISIONER_DB_PASSWORD=integration-provisioner-password
RAG_PROVISION_OWNER_ROLE=rag_provision_owner
REDIS_PASSWORD=integration-redis-password
REDIS_HOST=127.0.0.1
REDIS_PORT=${REDIS_PORT}
MINIO_ROOT_USER=integration_minio
MINIO_ROOT_PASSWORD=integration-minio-password
MINIO_ENDPOINT=127.0.0.1:${MINIO_API_PORT}
MINIO_API_PORT=${MINIO_API_PORT}
MINIO_CONSOLE_PORT=${MINIO_CONSOLE_PORT}
MINIO_BUCKET=documents
GROQ_API_KEY=
EOF
chmod 600 "$ENV_FILE"

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
export ENV_FILE
export COMPOSE_PROJECT_NAME="$PROJECT_NAME"

COMPOSE=(docker compose -f "$ROOT_DIR/compose.yaml" -p "$PROJECT_NAME" --env-file "$ENV_FILE")

cleanup() {
  local status=$?
  trap - EXIT
  if [[ "${KEEP_INTEGRATION_STACK:-0}" == "1" ]]; then
    echo "integration-tests: leaving stack project=$PROJECT_NAME due to KEEP_INTEGRATION_STACK=1" >&2
    exit "$status"
  fi
  "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$TMP_DIR"
  exit "$status"
}
trap cleanup EXIT

echo "integration-tests: starting isolated pinned stack project=$PROJECT_NAME"
"${COMPOSE[@]}" up -d paradedb redis minio

tcp_ready() {
  python3 - "$POSTGRES_PORT" <<'PY'
import socket
import sys
sock = socket.socket()
sock.settimeout(1)
try:
    sock.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    sock.close()
PY
}

healthy=0
for _ in $(seq 1 60); do
  all_healthy=1
  for service in paradedb redis minio; do
    container_id="$("${COMPOSE[@]}" ps -q "$service" 2>/dev/null || true)"
    status="missing"
    if [[ -n "$container_id" ]]; then
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container_id" 2>/dev/null || echo missing)"
    fi
    if [[ "$status" != "healthy" ]]; then
      all_healthy=0
    fi
  done
  if [[ "$all_healthy" -eq 1 ]] && tcp_ready; then
    healthy=1
    break
  fi
  sleep 2
done
if [[ "$healthy" -ne 1 ]]; then
  echo "integration-tests: stack did not become healthy" >&2
  "${COMPOSE[@]}" ps >&2 || true
  exit 1
fi

echo "integration-tests: bootstrap (run 1)"
ENV_FILE="$ENV_FILE" ./scripts/bootstrap-db.sh
echo "integration-tests: bootstrap (run 2, idempotency)"
ENV_FILE="$ENV_FILE" ./scripts/bootstrap-db.sh
echo "integration-tests: alembic upgrade head"
uv --directory backend run alembic upgrade head

case "$TEST_FILTER" in
  "")
    TARGETS=(tests/integration)
    ;;
  roles)
    TARGETS=(tests/integration/test_roles.py)
    ;;
  provisioning)
    TARGETS=(tests/integration/test_provisioning.py)
    ;;
  isolation)
    TARGETS=(tests/integration/test_rls_isolation.py)
    ;;
  pool)
    TARGETS=(tests/integration/test_pool_reuse.py)
    ;;
  audit-api)
    TARGETS=(tests/integration/test_audit.py tests/integration/test_api_contracts.py)
    ;;
  api)
    TARGETS=(tests/integration/test_api_contracts.py)
    ;;
  audit)
    TARGETS=(tests/integration/test_audit.py)
    ;;
  explain)
    TARGETS=(tests/integration/test_explain.py)
    ;;
  smoke)
    TARGETS=(tests/integration/test_harness_smoke.py)
    ;;
  ingest-db)
    TARGETS=(tests/integration/test_worker_resolution.py)
    ;;
  *)
    TARGETS=(tests/integration -k "$TEST_FILTER")
    ;;
esac

echo "integration-tests: running pytest ${TARGETS[*]}"
uv --directory backend run pytest "${TARGETS[@]}" -q
