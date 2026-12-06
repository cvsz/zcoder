"""Helpers for PostgreSQL tests that require an explicit disposable test DSN."""

from __future__ import annotations

import os
from collections.abc import Mapping

import psycopg2


def configured_test_database_url(environ: Mapping[str, str] | None = None) -> str | None:
    """Return only an explicitly configured TEST_DATABASE_URL."""
    source = os.environ if environ is None else environ
    value = source.get("TEST_DATABASE_URL", "").strip()
    return value or None


def postgres_is_available(dsn: str | None) -> bool:
    """Probe the supplied test DSN without guessing a host or credential."""
    if not dsn:
        return False
    try:
        connection = psycopg2.connect(dsn, connect_timeout=2)
        connection.close()
        return True
    except Exception:
        return False
