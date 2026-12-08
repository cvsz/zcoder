# ZCoder PostgreSQL rename follow-up

## Design

Keep the shared external Docker network, but make the documented setup command
create it and start the PostgreSQL service before provisioning the ZCoder role.
Before startup, detect the prior Compose volume, stop only containers using that
volume, copy its PostgreSQL data into the new volume, and retain the source for
rollback. Refuse ambiguous destinations rather than overwrite data. Require
explicit `TEST_DATABASE_URL` for live PostgreSQL tests and isolate test rows.
Correct migration guidance while preserving historical report provenance.

## Tasks and verification

### Task 1: Bootstrap and volume continuity
   - Tests: `test_setup_creates_network_and_database_before_role_provisioning`,
     `test_legacy_volume_is_copied_and_retained`,
     `test_existing_non_database_destination_fails_closed`,
     `test_two_valid_volumes_without_migration_marker_fail_closed`,
     `test_marked_destination_makes_legacy_volume_migration_idempotent`,
     `test_network_inspection_permission_failure_does_not_attempt_creation`,
     `test_missing_network_is_created`.
   - Implement network creation, legacy Compose-volume detection/copy, new
     service startup, and database-role provisioning in that order.
   - Verify with the focused local PostgreSQL unit module and Compose config.
### Task 2: Live-test DSN safety
   - Tests: `test_live_postgres_suite_requires_explicit_test_dsn` and
     `test_live_postgres_availability_checks_only_explicit_test_dsn`.
   - Remove fixed IP/default credentials and require `TEST_DATABASE_URL`.
   - Verify focused test modules skip safely with the variable unset.
### Task 3: Migration documentation and provenance
   - Correct the actual old/new host values; document volume migration,
     verification, source-volume retention, and rollback. Restore the prior
     audit report's original metadata and claims, then append a dated note.
   - Verify Markdown diff and search active docs/config for stale references.
### Task 4: Final verification
   - Run the repository's focused PostgreSQL unit and integration checks,
     Compose validation, local PostgreSQL status, `git diff --check`, and a
     final source/config/docs search. Full `pytest tests` was started through
     the isolated test database but interrupted after 2m36s without progress;
     full mypy reports the existing unrelated assignment error in
     `src/zcoder/infrastructure/stores/postgres.py:57`. Focused checks and
     Ruff/Black/Compose validation passed.

## Completion record

- Task 1: complete; volume-copy integration was exercised with temporary
  Docker volumes, and the live ZCoder PostgreSQL service is healthy.
- Task 2: complete; focused live PostgreSQL integration and E2E suites passed
  through `scripts/local_postgres.py run`.
- Task 3: complete; active migration docs corrected and historical report
  provenance retained with an appended correction.
- Task 4: complete with the broader full-suite and mypy limits recorded above.

## Interfaces

- `make postgres-setup` invokes `scripts/local_postgres.py setup`.
- `docker-compose.yml` owns the `zpostgresql` service and named data volume;
  its network is external so other local projects can share it.
- Live PostgreSQL tests obtain credentials only from `TEST_DATABASE_URL`.

## Review focus

- Existing old/new volumes both present or new destination partially created.
- Legacy database container is running during migration.
- Fresh install has neither the external network nor the PostgreSQL container.
- Live tests are collected with no test DSN and with a valid explicit DSN.
