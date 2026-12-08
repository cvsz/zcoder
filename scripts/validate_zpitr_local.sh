#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_MAJOR="${ZCODER_PITR_PG_MAJOR:-16}"
[[ "$PG_MAJOR" =~ ^(15|16)$ ]] || {
    echo "ZCODER_PITR_PG_MAJOR must be 15 or 16." >&2
    exit 2
}

SUFFIX="$(date -u +%Y%m%d%H%M%S)-$$"
NETWORK="zcoder-pitr-validation-${SUFFIX}"
PRIMARY="zcoder-pitr-primary-${SUFFIX}"
RECEIVER="zcoder-pitr-receiver-${SUFFIX}"
WAL_VOLUME="zcoder-pitr-wal-${SUFFIX}"
BASE_VOLUME="zcoder-pitr-base-${SUFFIX}"
IMAGE="zcoder-zpitr-validation:${SUFFIX}"
WORK_DIR="$(mktemp -d /tmp/zcoder-pitr-validation.XXXXXX)"
SECRET_FILE="${WORK_DIR}/password"
EVIDENCE_DIR="${WORK_DIR}/evidence"

cleanup() {
    docker rm -f "$RECEIVER" "$PRIMARY" >/dev/null 2>&1 || true
    docker volume rm "$WAL_VOLUME" "$BASE_VOLUME" >/dev/null 2>&1 || true
    docker network rm "$NETWORK" >/dev/null 2>&1 || true
    docker image rm "$IMAGE" >/dev/null 2>&1 || true
    rm -rf -- "$WORK_DIR"
}
trap cleanup EXIT INT TERM

mkdir -m 0700 "$EVIDENCE_DIR"
: > "$SECRET_FILE"
chmod 0600 "$SECRET_FILE"

docker build \
    --build-arg "PG_MAJOR=${PG_MAJOR}" \
    --tag "$IMAGE" \
    --file "$ROOT_DIR/deploy/docker/zpitr/Dockerfile" \
    "$ROOT_DIR/deploy/docker/zpitr"
docker network create --internal "$NETWORK" >/dev/null
docker volume create "$WAL_VOLUME" >/dev/null
docker volume create "$BASE_VOLUME" >/dev/null
docker run -d \
    --name "$PRIMARY" \
    --network "$NETWORK" \
    --network-alias pitr-primary \
    --env POSTGRES_HOST_AUTH_METHOD=trust \
    --env POSTGRES_USER=postgres \
    --env POSTGRES_DB=postgres \
    "postgres:${PG_MAJOR}-alpine" \
    -c wal_level=replica \
    -c max_wal_senders=10 \
    -c max_replication_slots=5 >/dev/null

ready=0
for _ in $(seq 1 60); do
    if docker exec "$PRIMARY" pg_isready -U postgres -d postgres >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
[[ "$ready" == 1 ]] || { echo "Synthetic PostgreSQL did not become ready." >&2; exit 1; }

docker exec "$PRIMARY" psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c 'CREATE ROLE zcoder_pitr LOGIN REPLICATION' \
    -c 'CREATE TABLE public.pitr_sentinel(value text primary key)' \
    -c "INSERT INTO public.pitr_sentinel VALUES ('base-backup')" >/dev/null
docker exec "$PRIMARY" sh -c 'printf "host replication all all trust\\n" >> "$PGDATA/pg_hba.conf"'
docker exec "$PRIMARY" psql -U postgres -d postgres -Atqc 'SELECT pg_reload_conf()' >/dev/null

docker run -d \
    --name "$RECEIVER" \
    --network "$NETWORK" \
    --env PGHOST=pitr-primary \
    --env PGPORT=5432 \
    --env PGUSER=zcoder_pitr \
    --env PGDATABASE=postgres \
    --env PGPASSWORD_FILE=/run/secrets/zcoder_pitr_password \
    --env CANDIDATE_SHA="$(git -C "$ROOT_DIR" rev-parse HEAD)" \
    --env PITR_EVIDENCE_DIR=/app/evidence \
    --env PITR_EVIDENCE_UID="$(id -u)" \
    --env PITR_EVIDENCE_GID="$(id -g)" \
    --volume "$SECRET_FILE:/run/secrets/zcoder_pitr_password:ro" \
    --volume "$EVIDENCE_DIR:/app/evidence" \
    --volume "$WAL_VOLUME:/var/backups/wal_archive" \
    --volume "$BASE_VOLUME:/var/backups/base_backups" \
    "$IMAGE" daemon >/dev/null

streaming=0
for _ in $(seq 1 60); do
    if docker logs "$RECEIVER" 2>&1 | rg -q 'pg_receivewal: starting log streaming'; then
        streaming=1
        break
    fi
    if [[ "$(docker inspect --format '{{.State.Running}}' "$RECEIVER")" != true ]]; then
        docker logs "$RECEIVER" >&2
        exit 1
    fi
    sleep 1
done
[[ "$streaming" == 1 ]] || { docker logs "$RECEIVER" >&2; exit 1; }

docker exec "$RECEIVER" /app/scripts/run_basebackup.sh
docker exec "$PRIMARY" psql -U postgres -d postgres -c \
    "INSERT INTO public.pitr_sentinel VALUES ('before-target')" >/dev/null
PITR_TARGET_TIME="$(date -u -d '+5 seconds' '+%Y-%m-%dT%H:%M:%SZ')"
sleep 6
docker exec "$PRIMARY" psql -U postgres -d postgres -c \
    "INSERT INTO public.pitr_sentinel VALUES ('after-target')" \
    -c 'SELECT pg_switch_wal()' >/dev/null

docker exec \
    --env CANDIDATE_SHA="$(git -C "$ROOT_DIR" rev-parse HEAD)" \
    --env "PITR_TARGET_TIME=${PITR_TARGET_TIME}" \
    "$RECEIVER" /app/scripts/run_restore_drill.sh

CANDIDATE_SHORT="$(git -C "$ROOT_DIR" rev-parse --short=8 HEAD)"
docker exec "$RECEIVER" python3 -c '
import json
import os
import pathlib
import sys

evidence_path = pathlib.Path(sys.argv[1])
evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
assert evidence["schema"] == 1
assert evidence["wal_archive_verified"] is True
assert evidence["restore_drill_passed"] is True
assert evidence["evidence_sha256"]
assert evidence_path.stat().st_mode & 0o077 == 0
assert evidence_path.stat().st_uid == int(os.environ["PITR_EVIDENCE_UID"])
assert evidence_path.stat().st_gid == int(os.environ["PITR_EVIDENCE_GID"])
assert evidence["environment"] == "local"
assert evidence["qualified_for_production"] is False
print("Synthetic local WAL streaming, base backup, PITR recovery, and evidence checks passed.")
' "/app/evidence/pitr-local-drill-${CANDIDATE_SHORT}.json"
