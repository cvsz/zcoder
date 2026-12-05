#!/usr/bin/env bash
set -euo pipefail

ARCHIVE_DIR="/var/backups/wal_archive"
BASE_DIR="/var/backups/base_backups"
PASSWORD_FILE="${PGPASSWORD_FILE:-/run/secrets/zcoder_pitr_password}"

[[ -r "$PASSWORD_FILE" ]] || { echo "[zPITR] PITR replication password secret is not readable." >&2; exit 1; }
export PGPASSWORD
PGPASSWORD="$(cat "$PASSWORD_FILE")"

mkdir -p "$ARCHIVE_DIR" "$BASE_DIR"
chown postgres:postgres "$ARCHIVE_DIR" "$BASE_DIR"

echo "=========================================================="
echo "[zPITR] Starting zPITR Service for ${PGHOST}:${PGPORT}..."
echo "  Target Database: ${PGDATABASE:-zcoder_db}"
echo "  WAL Destination: ${ARCHIVE_DIR}"
echo "  Base Backup Dir: ${BASE_DIR}"
echo "=========================================================="

# ตรวจสอบการเข้าถึง Primary Database
deadline=$((SECONDS + 60))
until pg_isready -h "$PGHOST" -p "$PGPORT" -U "$PGUSER"; do
    if (( SECONDS >= deadline )); then
        echo "[zPITR] PostgreSQL did not become ready within 60 seconds." >&2
        exit 1
    fi
    sleep 2
done

CLIENT_MAJOR="$(pg_receivewal --version | sed -E 's/.*\) ([0-9]+).*/\1/')"
SERVER_MAJOR="$(psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" -Atqc \
    "SELECT current_setting('server_version_num')::integer / 10000")"
if [[ "$CLIENT_MAJOR" != "$SERVER_MAJOR" || "$CLIENT_MAJOR" != "$PG_MAJOR" ]]; then
    echo "[zPITR] PostgreSQL server/client major mismatch (server=${SERVER_MAJOR}, client=${CLIENT_MAJOR}, image=${PG_MAJOR})." >&2
    exit 1
fi

echo "[zPITR] Primary PostgreSQL is ready."

# ตรวจสอบว่าโหมดคำสั่งเป็นอะไร (Default คือ continuous daemon)
CMD="${1:-daemon}"

if [[ "$CMD" == "drill" ]]; then
    echo "[zPITR] Executing on-demand restore drill..."
    exec /app/scripts/run_restore_drill.sh
elif [[ "$CMD" == "basebackup" ]]; then
    echo "[zPITR] Executing manual base backup..."
    exec /app/scripts/run_basebackup.sh
elif [[ "$CMD" == "daemon" ]]; then
    echo "[zPITR] Starting continuous WAL streaming via pg_receivewal..."
    exec su-exec postgres pg_receivewal \
        -h "$PGHOST" \
        -p "$PGPORT" \
        -U "$PGUSER" \
        -D "$ARCHIVE_DIR" \
        --synchronous \
        --verbose
else
    exec "$@"
fi
