#!/usr/bin/env bash
set -euo pipefail

# Foreclosure Intelligence — PostgreSQL & Document Storage Backup Script
# Usage: ./scripts/backup_db.sh [backup_dir]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKUP_DIR="${1:-${REPO_ROOT}/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

POSTGRES_USER="${POSTGRES_USER:-foreclosure}"
POSTGRES_DB="${POSTGRES_DB:-foreclosure_db}"

mkdir -p "${BACKUP_DIR}"
DB_DUMP_PATH="${BACKUP_DIR}/${POSTGRES_DB}_${TIMESTAMP}.dump"
DOCS_ARCHIVE_PATH="${BACKUP_DIR}/documents_${TIMESTAMP}.tar.gz"

echo "[backup] Dumping PostgreSQL database '${POSTGRES_DB}' to ${DB_DUMP_PATH}..."
docker compose -f "${REPO_ROOT}/docker-compose.yml" exec -T postgres \
  pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -Fc --no-owner --no-acl > "${DB_DUMP_PATH}"

if [[ ! -s "${DB_DUMP_PATH}" ]]; then
  echo "[backup] ERROR: Database dump file is empty: ${DB_DUMP_PATH}" >&2
  rm -f "${DB_DUMP_PATH}"
  exit 1
fi

echo "[backup] Archiving persistent documents volume to ${DOCS_ARCHIVE_PATH}..."
docker compose -f "${REPO_ROOT}/docker-compose.yml" run --rm --no-deps --entrypoint "" \
  -v "${BACKUP_DIR}:/backup_out" api \
  sh -c "tar -C /app/data/documents -czf /backup_out/$(basename "${DOCS_ARCHIVE_PATH}") ."

echo "[backup] Pruning backups older than ${RETENTION_DAYS} days in ${BACKUP_DIR}..."
find "${BACKUP_DIR}" -type f \( -name "*.dump" -o -name "documents_*.tar.gz" \) -mtime "+${RETENTION_DAYS}" -delete

echo "[backup] Completed successfully:"
ls -lh "${DB_DUMP_PATH}" "${DOCS_ARCHIVE_PATH}"
