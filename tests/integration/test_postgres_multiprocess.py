import multiprocessing
import unittest

import pytest

from tests.postgres_test_support import configured_test_database_url, postgres_is_available
from zcoder.domain.models.engineering import EngineeringTask
from zcoder.infrastructure.stores.postgres_engineering import PostgresEngineeringStore


def _pg_available() -> bool:
    return postgres_is_available(configured_test_database_url())


pytestmark = pytest.mark.skipif(not _pg_available(), reason="PostgreSQL instance not reachable")


def worker(dsn, results):
    store = PostgresEngineeringStore(dsn=dsn)
    claimed = store.claim_task()
    if claimed:
        results.put(claimed.id)


class TestMultiWorkerContention(unittest.TestCase):
    def setUp(self):
        self.dsn = configured_test_database_url()
        if self.dsn is None:
            self.skipTest("TEST_DATABASE_URL is required for PostgreSQL integration tests")
        self.store = PostgresEngineeringStore(dsn=self.dsn)
        self.store.init_schema()
        # Clean tasks
        with self.store._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM engineering_tasks")

        # Create 10 tasks
        for i in range(10):
            task = EngineeringTask(id=f"task_{i}", task_description=f"Task {i}")
            self.store.save_task(task)

    def test_multi_worker_claim(self):
        num_workers = 20  # More workers than tasks
        results = multiprocessing.Queue()
        workers = []

        for _ in range(num_workers):
            p = multiprocessing.Process(target=worker, args=(self.dsn, results))
            workers.append(p)
            p.start()

        for p in workers:
            p.join()

        claimed_ids = []
        while not results.empty():
            claimed_ids.append(results.get())

        # Verify no duplicates
        self.assertEqual(len(claimed_ids), 10, "Should have claimed exactly 10 tasks")
        self.assertEqual(len(set(claimed_ids)), 10, "Should have no duplicate claims")


if __name__ == "__main__":
    unittest.main()
