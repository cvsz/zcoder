from __future__ import annotations

from tests.postgres_test_support import configured_test_database_url, postgres_is_available


def test_live_postgres_suite_requires_explicit_test_dsn():
    assert configured_test_database_url({}) is None
    assert configured_test_database_url({"DATABASE_URL": "postgresql://prod/db"}) is None


def test_live_postgres_availability_checks_only_explicit_test_dsn(monkeypatch):
    calls = []

    def fake_connect(dsn, **kwargs):
        calls.append((dsn, kwargs))
        return type("Connection", (), {"close": lambda self: None})()

    monkeypatch.setattr("tests.postgres_test_support.psycopg2.connect", fake_connect)

    assert postgres_is_available(None) is False
    assert calls == []
    assert postgres_is_available("postgresql://test-db/zcoder_test") is True
    assert calls == [("postgresql://test-db/zcoder_test", {"connect_timeout": 2})]
