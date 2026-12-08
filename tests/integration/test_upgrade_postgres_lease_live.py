"""Live PostgreSQL integration coverage for the Upgrade-30 advisory run lease."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import psycopg2
import pytest

from tests.postgres_test_support import configured_test_database_url, postgres_is_available
from zcoder.services.upgrade_postgres_lease import PostgresAdvisoryRunLease, PostgresUpgradeRunLeaseError

PG_URL = configured_test_database_url()


def pg_is_available() -> bool:
    return postgres_is_available(PG_URL)


pytestmark = pytest.mark.skipif(
    not pg_is_available(), reason="TEST_DATABASE_URL PostgreSQL instance not reachable"
)


@contextmanager
def connection_scope():
    if PG_URL is None:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    connection = psycopg2.connect(PG_URL, connect_timeout=2)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def test_live_postgres_advisory_lease_excludes_other_sessions_and_releases():
    namespace = f"zcoder-upgrade-live-{uuid.uuid4().hex}"
    first = PostgresAdvisoryRunLease(connection_scope, namespace)
    second = PostgresAdvisoryRunLease(connection_scope, namespace)

    with first:
        with pytest.raises(PostgresUpgradeRunLeaseError, match="already held"):
            second.acquire()

    with second:
        pass
