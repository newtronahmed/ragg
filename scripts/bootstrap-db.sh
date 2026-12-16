#!/usr/bin/env bash
# Idempotent bootstrap for local ParadeDB/Postgres: extensions and roles only.
# Run only against the local Compose stack; uses the Postgres superuser inside
# the container solely for bootstrap. Passwords come from .env, are passed to
# psql over stdin (not argv), and are never printed.
set -euo pipefail

usage() {
  sed -n '2,5p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
  -h|--help)
    usage
    exit 0
    ;;
  "")
    ;;
  *)
    echo "bootstrap-db: unexpected argument: $1" >&2
    usage >&2
    exit 2
    ;;
esac

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ENV_FILE"
  set +a
fi

required_vars=(
  POSTGRES_DB POSTGRES_ADMIN_USER POSTGRES_ADMIN_PASSWORD
  RAG_APP_DB_USER RAG_APP_DB_PASSWORD
  RAG_MIGRATOR_DB_USER RAG_MIGRATOR_DB_PASSWORD
  RAG_PROVISIONER_DB_USER RAG_PROVISIONER_DB_PASSWORD
  RAG_PROVISION_OWNER_ROLE
)
for var_name in "${required_vars[@]}"; do
  if [[ -z "${!var_name:-}" ]]; then
    echo "bootstrap-db: missing required env var: $var_name" >&2
    exit 1
  fi
done

# Targets the project implied by exported COMPOSE_PROJECT_NAME (or compose name: ragg).
compose=(docker compose -f "$ROOT_DIR/compose.yaml")
"${compose[@]}" exec -T paradedb true >/dev/null 2>&1 || {
  echo "bootstrap-db: paradedb service is not running; start the stack first" >&2
  exit 1
}

# Single-quote escaping for psql \set. Supported local passwords: single-line
# values without backslashes or newlines; real credentials must use a secret
# mechanism or the escaping extended before use.
psql_quote() {
  printf "%s" "$1" | sed "s/'/''/g"
}

{
  printf "\\set app_password '%s'\n" "$(psql_quote "$RAG_APP_DB_PASSWORD")"
  printf "\\set migrator_password '%s'\n" "$(psql_quote "$RAG_MIGRATOR_DB_PASSWORD")"
  printf "\\set provisioner_password '%s'\n" "$(psql_quote "$RAG_PROVISIONER_DB_PASSWORD")"
  cat <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_search CASCADE;

-- rag_app: runtime role, non-superuser, non-owner, no BYPASSRLS
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
    :'app_user', :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec
ALTER ROLE :"app_user" WITH LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

-- rag_migrator: schema owner used only by Alembic; non-superuser, no BYPASSRLS
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
    :'migrator_user', :'migrator_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migrator_user')
\gexec
ALTER ROLE :"migrator_user" WITH LOGIN PASSWORD :'migrator_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

-- rag_provisioner: admin CLI login; table/function privileges granted by migrations
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
    :'provisioner_user', :'provisioner_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'provisioner_user')
\gexec
ALTER ROLE :"provisioner_user" WITH LOGIN PASSWORD :'provisioner_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

-- rag_provision_owner: non-login owner of SECURITY DEFINER provisioning functions
SELECT format(
    'CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
    :'owner_role'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'owner_role')
\gexec
ALTER ROLE :"owner_role" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;

-- Migrator owns the schema and may transfer function ownership to the non-login
-- provision owner; runtime/provisioning roles keep only required grants.
ALTER SCHEMA public OWNER TO :"migrator_user";
GRANT CREATE, USAGE ON SCHEMA public TO :"migrator_user";
GRANT USAGE ON SCHEMA public TO :"app_user", :"provisioner_user";
GRANT :"owner_role" TO :"migrator_user";
GRANT CONNECT ON DATABASE :"db" TO :"app_user", :"migrator_user", :"provisioner_user";
SQL
} | "${compose[@]}" exec -T paradedb psql \
  -v ON_ERROR_STOP=1 \
  -U "$POSTGRES_ADMIN_USER" \
  -d "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v app_user="$RAG_APP_DB_USER" \
  -v migrator_user="$RAG_MIGRATOR_DB_USER" \
  -v provisioner_user="$RAG_PROVISIONER_DB_USER" \
  -v owner_role="$RAG_PROVISION_OWNER_ROLE"

echo "bootstrap-db: extensions and roles ensured"
