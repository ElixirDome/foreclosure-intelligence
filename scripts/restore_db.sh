#!/usr/bin/env bash
set -euo pipefail

# Foreclosure Intelligence — PostgreSQL & Document Storage Restore Script
# Usage: ./scripts/restore_db.sh <path-to-dump.dump> [--documents <path-to-documents.tar.gz>] --yes

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

DUMP_FILE=""
DOCS_ARCHIVE=""
CONFIRMED="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --documents)
      DOCS_ARCHIVE="${2:-}"
      shift 2
      ;;
    --yes)
      CONFIRMED="true"
      shift
      ;;
    *)
      if [[ -z "${DUMP_FILE}" ]]; then
        DUMP_FILE="$1"
        shift
      else
        echo "Unknown argument: $1" >&2
        exit 1
      fi
      ;;
  esac
done

if [[ -z "${DUMP_FILE}" || ! -f "${DUMP_FILE}" ]]; then
  echo "Usage: $0 <path-to-dump.dump> [--documents <documents.tar.gz>] --yes" >&2
  exit 1
fi

if [[ "${CONFIRMED}" != "true" ]]; then
  echo "Refusing destructive database restore without explicit --yes flag." >&2
  exit 1
fi

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

POSTGRES_USER="${POSTGRES_USER:-foreclosure}"
POSTGRES_DB="${POSTGRES_DB:-foreclosure_db}"

echo "[restore] Stopping api and worker containers to prevent active writes..."
docker compose -f "${REPO_ROOT}/docker-compose.yml" stop api worker

echo "[restore] Ensuring postgres is healthy..."
docker compose -f "${REPO_ROOT}/docker-compose.yml" up -d postgres

echo "[restore] Restoring ${DUMP_FILE} into '${POSTGRES_DB}'..."
cat "${DUMP_FILE}" | docker compose -f "${REPO_ROOT}/docker-compose.yml" exec -T postgres \
  pg_restore -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --clean --if-exists --no-owner --no-acl

if [[ -n "${DOCS_ARCHIVE}" ]]; then
  if [[ ! -f "${DOCS_ARCHIVE}" ]]; then
    echo "[restore] ERROR: Documents archive not found: ${DOCS_ARCHIVE}" >&2
    exit 1
  fi
  echo "[restore] Restoring documents volume from ${DOCS_ARCHIVE}..."
  DOCS_DIR="$(cd "$(dirname "${DOCS_ARCHIVE}")" && pwd)"
  DOCS_NAME="$(basename "${DOCS_ARCHIVE}")"
  docker compose -f "${REPO_ROOT}/docker-compose.yml" run --rm --no-deps --entrypoint "" \
    -v "${DOCS_DIR}:/backup_in:ro" api \
    sh -c "rm -rf /app/data/documents/* && tar -C /app/data/documents -xzf /backup_in/${DOCS_NAME}"
fi

echo "[restore] Verifying Alembic migrations and restarting services..."
docker compose -f "${REPO_ROOT}/docker-compose.yml" run --rm migrate
docker compose -f "${REPO_ROOT}/docker-compose.yml" up -d api worker frontend

echo "[restore] Restore complete."
