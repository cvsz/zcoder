# ZCoder Disaster Recovery (DR) & Incident Response Runbook

## Overview
This runbook provides actionable standard operating procedures (SOP) for recovering the ZCoder control plane, worker fleet, and underlying databases during production outages.

---

### 1. Database Outage / Loss (`DB-DOWN`)
**Symptoms**: API returns 503 / DB connection timeout; workers log `PostgreSQL connection failed`.

**First Diagnostic Steps**:
1. Check database connectivity: `python main.py doctor --json`
2. Check PostgreSQL service status / pod logs: `kubectl logs -l app.kubernetes.io/name=postgres`
3. Verify connection pool metrics: `curl -s http://localhost:9090/metrics | grep zcoder_db_pool`

**Recovery Procedures**:
- **Transient Connection Loss**: PostgreSQL connection pool auto-reconnects with exponential backoff.
- **Backup restore rehearsal (isolated target only)**: follow
  [`docs/operations/dr-rehearsal.md`](dr-rehearsal.md). Use a real backup ID
  from its manifest and set `RESTORE_DRILL_DATABASE_URL` to a separate,
  disposable PostgreSQL database. The drill does not perform production
  recovery or WAL replay; never point its target URL at the production database.
- **Production recovery**: use the approved, environment-specific recovery
  procedure and incident authority. Do not treat a logical `pg_dump` restore
  rehearsal or `--health-check-deep` as a production restore or schema migration.

---

### 2. Worker Fleet Loss / Pod Termination (`WORKER-LOSS`)
**Symptoms**: `zcoder_worker_active` drops to 0; `zcoder_jobs_queued` rises steadily.

**Recovery Procedures**:
1. Leases on in-flight jobs will expire automatically after configured `lease_duration_seconds` (default 120s).
2. The control plane reconciler marks expired RUNNING jobs back to READY.
3. Newly launched replacement worker pods register into `worker_registry` and atomically claim READY jobs with new monotonic fencing tokens.
4. If a previously crashed worker resumes, its writes are rejected by database fencing token checks.

---

### 3. API Control Plane Crash (`API-DOWN`)
**Symptoms**: Ingress health check `/health/live` fails; 502 Bad Gateway at ingress.

**Recovery Procedures**:
1. Workers continue processing claimed jobs independently using durable PostgreSQL state.
2. Ingress routes traffic to surviving API replicas.
3. Restart or roll API deployment: `kubectl rollout restart deployment/zcoder-api`.
4. Check readiness probe `/health/ready` before receiving traffic.

---

### 4. Integration and Local Model Availability
**GitHub Outage**: Outbox messages buffer mutations with exponential backoff up to 5 attempts before DEAD-lettering. Replay via `POST /api/v1/outbox/retry`.
**Local model server unavailable**: Inference requests fail with a bounded error. Restore the Ollama process and validate its health endpoint (`/api/version`) before resuming model-backed jobs. Do not retry indefinitely while the model server is down.
