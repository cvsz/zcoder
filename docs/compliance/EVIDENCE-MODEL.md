# ZCoder Evidence Model & Single Source of Truth

## Evidence Tiers

- **E0 (Implementation)**: Source code written and structurally complete.
- **E1 (Unit)**: Function-level logic verified in isolation.
- **E2 (Integration)**: Multi-component workflows verified against mock/embedded stores.
- **E3 (System)**: Multi-process concurrency and live database constraints verified.
- **E4 (Live External)**: Live external provider or infrastructure integration tested.
- **E5 (Production Observed)**: Live telemetry metrics observed under operational production load.

## Status Classifications

- `PASS`: Complete requirements fulfilled with matching evidence tier.
- `PASS_WITH_LIMITATIONS`: Core architecture and automation proven; documented environmental boundaries remain.
- `FAIL`: Requirement unmet or broken.
- `STALE`: Previously valid evidence that has exceeded its TTL.

## PITR evidence boundary

The zPITR service writes local rehearsal records as
`docs/evidence/pitr-local-drill-<SHA>.json`. These records are useful for
debugging and synthetic recovery validation. They contain
`qualified_for_production: false` and are never loaded by the production
release gate.

The gate accepts PITR evidence only from the protected GitHub Actions variable
`ZCODER_PITR_EVIDENCE_JSON`. Operations must set schema version 2 after a real
production WAL archive and isolated restore drill. The JSON record is bound to
the exact candidate SHA and includes production environment/source, archive
target reference, WAL continuity, isolated recovery, application-data
validation, UTC recovery target and test times, and a reference plus SHA-256
digest for the independently reviewable operational record. Never include
credentials, DSNs, backup contents, or personal data.

A local test or local evidence file cannot qualify production PITR, even when
its WAL and recovery mechanics pass. If the Operations record is missing,
stale, incomplete, or for another SHA, the PITR and dependent final release
gates remain unqualified.
