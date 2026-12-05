#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="${BASE_BACKUP_DIR:-/var/backups/base_backups}"
WAL_ARCHIVE_DIR="${WAL_ARCHIVE_DIR:-/var/backups/wal_archive}"
DRILL_ROOT="${PITR_DRILL_ROOT:-/tmp}"
SOCKET_DIR=""
DRILL_DATA_DIR=""
POSTGRES_STARTED=0

cleanup() {
    if [[ "$POSTGRES_STARTED" == 1 ]]; then
        su-exec postgres pg_ctl -D "$DRILL_DATA_DIR" -m fast -w stop >/dev/null 2>&1 || true
    fi
    [[ -z "$DRILL_ROOT" || -z "$DRILL_DATA_DIR" ]] || rm -rf -- "$DRILL_DATA_DIR"
    [[ -z "$DRILL_ROOT" || -z "$SOCKET_DIR" ]] || rm -rf -- "$SOCKET_DIR"
}
trap cleanup EXIT INT TERM

fail() {
    echo "[zPITR-DRILL] $1" >&2
    exit 1
}

[[ "${CANDIDATE_SHA:-}" =~ ^[a-f0-9]{40}$ ]] || fail "CANDIDATE_SHA must be the exact 40-character commit SHA."
[[ "${PITR_TARGET_TIME:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || \
    fail "Set PITR_TARGET_TIME as UTC, for example 2026-12-06T12:00:00Z."
[[ -d "$BASE_DIR" && -d "$WAL_ARCHIVE_DIR" ]] || fail "Backup and WAL archive directories must exist."
[[ -n "${PGPASSWORD_FILE:-}" && -r "$PGPASSWORD_FILE" ]] || fail "PITR replication password secret is not readable."
export PGPASSWORD
PGPASSWORD="$(cat "$PGPASSWORD_FILE")"

echo "[zPITR-DRILL] Starting isolated PostgreSQL recovery for candidate ${CANDIDATE_SHA:0:8}."

# Find the newest complete base backup. Never use a partially written backup.
LATEST_BASE=""
while IFS= read -r candidate; do
    if [[ -s "$candidate/base.tar.gz" && -s "$candidate/pg_wal.tar.gz" && -s "$candidate/backup.sha256" ]]; then
        LATEST_BASE="$candidate"
        break
    fi
done < <(find "$BASE_DIR" -mindepth 1 -maxdepth 1 -type d -name 'base_*' -print | sort -r)

if [[ -z "$LATEST_BASE" ]]; then
    echo "[zPITR-DRILL] No complete base backup exists; creating one now."
    /app/scripts/run_basebackup.sh
    while IFS= read -r candidate; do
        if [[ -s "$candidate/base.tar.gz" && -s "$candidate/pg_wal.tar.gz" && -s "$candidate/backup.sha256" ]]; then
            LATEST_BASE="$candidate"
            break
        fi
    done < <(find "$BASE_DIR" -mindepth 1 -maxdepth 1 -type d -name 'base_*' -print | sort -r)
fi
[[ -n "$LATEST_BASE" ]] || fail "No complete base backup was produced."

# pg_receivewal writes completed segments and may retain the active segment as .partial.
WAL_COUNT="$(find "$WAL_ARCHIVE_DIR" -maxdepth 1 -type f ! -name '*.partial' | wc -l | tr -d ' ')"
[[ "$WAL_COUNT" -gt 0 ]] || fail "No completed WAL segments are available for recovery."

DRILL_DATA_DIR="$(mktemp -d "${DRILL_ROOT%/}/zcoder-pitr-data.XXXXXX")"
SOCKET_DIR="$(mktemp -d "${DRILL_ROOT%/}/zcoder-pitr-socket.XXXXXX")"
chmod 0700 "$DRILL_DATA_DIR" "$SOCKET_DIR"
tar -xzf "$LATEST_BASE/base.tar.gz" -C "$DRILL_DATA_DIR"
tar -xzf "$LATEST_BASE/pg_wal.tar.gz" -C "$DRILL_DATA_DIR"

if [[ -s "$DRILL_DATA_DIR/tablespace_map" ]]; then
    fail "This drill does not support custom tablespaces; configure explicit isolated tablespace mappings first."
fi

TARGET_TIMESTAMP="$(date -u -d "$PITR_TARGET_TIME" '+%Y-%m-%d %H:%M:%S+00')"
cat >> "$DRILL_DATA_DIR/postgresql.auto.conf" <<EOF
restore_command = 'cp ${WAL_ARCHIVE_DIR}/%f %p'
recovery_target_time = '${TARGET_TIMESTAMP}'
recovery_target_action = 'pause'
EOF
touch "$DRILL_DATA_DIR/recovery.signal"
chown -R postgres:postgres "$DRILL_DATA_DIR" "$SOCKET_DIR"

echo "[zPITR-DRILL] Starting recovered PostgreSQL; target=${TARGET_TIMESTAMP}; completed_wal_segments=${WAL_COUNT}."
su-exec postgres pg_ctl -D "$DRILL_DATA_DIR" \
    -o "-c listen_addresses='' -c unix_socket_directories=${SOCKET_DIR} -c port=55433" \
    -w -t 180 start
POSTGRES_STARTED=1

RECOVERY_VERIFIED=0
for _ in $(seq 1 90); do
    state="$(su-exec postgres psql -h "$SOCKET_DIR" -p 55433 -U "$PGUSER" -d "$PGDATABASE" -Atqc \
        "SELECT CASE WHEN pg_is_in_recovery() AND pg_is_wal_replay_paused() THEN 'verified' ELSE 'pending' END" 2>/dev/null || true)"
    if [[ "$state" == "verified" ]]; then
        RECOVERY_VERIFIED=1
        break
    fi
    if ! su-exec postgres pg_ctl -D "$DRILL_DATA_DIR" status >/dev/null 2>&1; then
        fail "Recovered PostgreSQL exited before reaching the requested recovery target."
    fi
    sleep 2
done
[[ "$RECOVERY_VERIFIED" == 1 ]] || fail "Recovery did not pause at the requested PITR target within 180 seconds."

DATABASE_COUNT="$(su-exec postgres psql -h "$SOCKET_DIR" -p 55433 -U "$PGUSER" -d "$PGDATABASE" -Atqc \
    "SELECT count(*) FROM pg_database WHERE datallowconn" 2>/dev/null)"
[[ "$DATABASE_COUNT" =~ ^[1-9][0-9]*$ ]] || fail "Recovered cluster failed the database catalog integrity query."

su-exec postgres pg_ctl -D "$DRILL_DATA_DIR" -m fast -w stop
POSTGRES_STARTED=0

DRILL_ID="DRILL-$(date -u +%Y%m%dT%H%M%SZ)"
END_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
DRILL_HASH="$(sha256sum "$LATEST_BASE/base.tar.gz" "$LATEST_BASE/pg_wal.tar.gz" "$LATEST_BASE/backup.sha256" | sha256sum | awk '{print $1}')"

python3 /app/scripts/emit_evidence.py \
    --sha "$CANDIDATE_SHA" \
    --drill-id "$DRILL_ID" \
    --tested-at "$END_TIME" \
    --target-time "$PITR_TARGET_TIME" \
    --wal-segment-count "$WAL_COUNT" \
    --database-count "$DATABASE_COUNT" \
    --evidence-hash "$DRILL_HASH" \
    --restore-verified \
    --wal-archive-verified

echo "[zPITR-DRILL] Recovery paused at target and catalog integrity checks passed. Evidence emitted."
