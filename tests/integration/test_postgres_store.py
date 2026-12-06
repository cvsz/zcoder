import unittest

import pytest

from tests.postgres_test_support import configured_test_database_url, postgres_is_available
from zcoder.domain.models.engineering import EngineeringTask
from zcoder.infrastructure.stores.postgres_engineering import PostgresEngineeringStore


def _pg_available() -> bool:
    return postgres_is_available(configured_test_database_url())


pytestmark = pytest.mark.skipif(not _pg_available(), reason="PostgreSQL instance not reachable")


class TestPostgresEngineeringStore(unittest.TestCase):
    def setUp(self):
        self.dsn = configured_test_database_url()
        if self.dsn is None:
            self.skipTest("TEST_DATABASE_URL is required for PostgreSQL integration tests")
        self.store = PostgresEngineeringStore(dsn=self.dsn)
        self.store.init_schema()

    def test_postgres_crud(self):
        task = EngineeringTask(task_description="Postgres task")
        self.store.save_task(task)
        retrieved = self.store.get_task(task.id)
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.task_description, "Postgres task")


if __name__ == "__main__":
    unittest.main()
