# zPITR — Point-in-Time Recovery

`zPITR` streams PostgreSQL WAL, takes physical base backups, and runs an
isolated recovery drill. Its Docker Compose file fails closed until an operator
supplies a dedicated ZCoder PostgreSQL host/network, a least-privilege
replication role, and a separate password file.

## Scope and limits

- Physical base backups and WAL contain the entire PostgreSQL cluster. The
  source cluster must contain ZCoder data only. Do not point this service at
  the shared development PostgreSQL cluster or another product's cluster.
- `docker-compose.zpitr.yml` stores backup data in local Docker volumes. It
  does not configure an external object-storage target, retention policy, or
  scheduled base backups. Those must be provided and monitored by Operations
  before production use.
- The PostgreSQL client and recovery server major version must match the
  primary server. `ZCODER_PITR_PG_MAJOR` defaults to `16`; set it explicitly
  when the dedicated primary uses another supported major version.
- A local or synthetic recovery drill is not production PITR qualification.
  Only an Operations-controlled restore from the production archive, with
  application-level integrity checks, can satisfy the release gate.

## Provision the target

Create a dedicated PostgreSQL cluster and a dedicated Docker network shared
only by that cluster and zPITR. The source cluster must have `wal_level=replica`
and enough `max_wal_senders` for the application and backup clients. Provision
a separate role with `LOGIN REPLICATION` on that cluster; do not reuse the
application role or a role from a shared cluster:

```sql
CREATE ROLE zcoder_pitr LOGIN REPLICATION;
```

Set its password interactively with `\password zcoder_pitr`, then place the
same value in an operator-managed host file with mode `0600`. Do not put the
password in the repository or `.env`.

Set these non-secret Compose variables to the dedicated target:

```bash
export ZCODER_PITR_PGHOST=<dedicated-postgres-host>
export ZCODER_PITR_NETWORK=<dedicated-docker-network>
export ZCODER_PITR_PGUSER=zcoder_pitr
export ZCODER_PITR_PG_MAJOR=16
export ZCODER_PITR_SECRET_SOURCE=<path-to-mode-0600-password-file>
export PITR_EVIDENCE_UID="$(id -u)"
export PITR_EVIDENCE_GID="$(id -g)"
```

The host and network variables are required; Compose has no fallback to the
shared `zpostgressql` service. The evidence UID/GID keep mode-`0600` drill
records readable by the invoking host operator without making them
world-readable. Start the WAL receiver with:

```bash
docker compose -p zcoder-pitr -f docker-compose.zpitr.yml up -d --build
docker compose -p zcoder-pitr -f docker-compose.zpitr.yml logs --tail=100 zpitr
```

Startup checks database readiness and verifies that the image and primary
PostgreSQL major versions match before opening the replication stream. Check
the logs for the WAL receiver to remain connected and inspect the archive
volume for completed WAL segments.

## Base backup and restore drill

Run a base backup after confirming the WAL receiver is connected:

```bash
docker compose -p zcoder-pitr -f docker-compose.zpitr.yml exec zpitr \
  /app/scripts/run_basebackup.sh
```

The drill requires a UTC target time that is covered by the selected base
backup and archived WAL. It starts a PostgreSQL server from the backup in an
isolated temporary directory, waits for recovery to pause at that exact target,
and checks the recovered database catalog before emitting local rehearsal
evidence. If recovery cannot reach the target or validation fails, the command
exits unsuccessfully and emits no evidence.

```bash
export CANDIDATE_SHA="$(git rev-parse HEAD)"
export PITR_TARGET_TIME=2026-12-06T12:00:00Z
docker compose -p zcoder-pitr -f docker-compose.zpitr.yml exec \
  -e CANDIDATE_SHA -e PITR_TARGET_TIME zpitr \
  /app/scripts/run_restore_drill.sh
```

The generated file is a local drill record only. It does not prove production
object-storage durability, retention, or application-level correctness and
must not be used as the Operations release-gate record.

For a repeatable synthetic acceptance check, run:

```bash
ZCODER_PITR_PG_MAJOR=16 scripts/validate_zpitr_local.sh
```

This builds a temporary matching PostgreSQL/zPITR pair on an internal Docker
network, exercises WAL streaming, base backup, and point-in-time recovery, then
removes only the temporary containers, volumes, network, and image it created.
It never connects to the configured/shared database and does not qualify
production PITR.

## Production qualification

Operations must configure and verify an approved external object-storage
archive, access policy, encryption, retention, monitoring, and rollback. Then
run a restore into a separate non-production cluster from the production
archive. Record the archive target and time window, WAL continuity, exact
candidate SHA, restored-data/application validation, UTC completion time, and
the SHA-256 of the auditable drill record. Put that exact-candidate record in
the protected `ZCODER_PITR_EVIDENCE_JSON` Actions variable using the repository
release procedure. Never create or update that record from a local synthetic
drill.
