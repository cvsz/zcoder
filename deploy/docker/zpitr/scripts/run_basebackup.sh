#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="${BASE_BACKUP_DIR:-/var/backups/base_backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_DIR="${BASE_DIR}/base_${TIMESTAMP}_$$"

if [[ -n "${PGPASSWORD_FILE:-}" && -f "$PGPASSWORD_FILE" ]]; then
    export PGPASSWORD
    PGPASSWORD="$(cat "$PGPASSWORD_FILE")"
fi

mkdir -m 0700 "$TARGET_DIR"

echo "[zPITR] Initiating physical base backup into: ${TARGET_DIR}..."

pg_basebackup \
    -h "$PGHOST" \
    -p "$PGPORT" \
    -U "$PGUSER" \
    -D "$TARGET_DIR" \
    -Ft \
    -z \
    -Xs \
    -P

if [[ ! -s "${TARGET_DIR}/base.tar.gz" || ! -s "${TARGET_DIR}/pg_wal.tar.gz" ]]; then
    echo "[zPITR] Base backup is incomplete; expected base.tar.gz and pg_wal.tar.gz." >&2
    exit 1
fi

# เก็บ checksum ของทั้ง data files และ WAL ที่ pg_basebackup stream มาพร้อม snapshot
sha256sum "${TARGET_DIR}/base.tar.gz" "${TARGET_DIR}/pg_wal.tar.gz" > "${TARGET_DIR}/backup.sha256"
echo "[zPITR] Base backup completed successfully. Checksum:"
cat "${TARGET_DIR}/backup.sha256"
