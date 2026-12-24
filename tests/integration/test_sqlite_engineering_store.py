import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zcoder.domain.models.engineering import Attempt, Checkpoint, EngineeringTask, TaskStatus
from zcoder.infrastructure.stores.sqlite_engineering import SQLiteEngineeringStore


class TestSQLiteEngineeringStore(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test.db"
        self.store = SQLiteEngineeringStore(db_path=self.db_path)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_task_persistence(self):
        task = EngineeringTask(task_description="Test task")
        self.store.save_task(task)

        # Verify persistence by creating a new store instance pointing to same file
        new_store = SQLiteEngineeringStore(db_path=self.db_path)
        retrieved = new_store.get_task(task.id)
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.id, task.id)
        self.assertEqual(retrieved.task_description, "Test task")

    def test_attempt_and_checkpoint_persistence(self):
        task = EngineeringTask(task_description="Test task")
        self.store.save_task(task)

        attempt = Attempt(task_id=task.id)
        self.store.create_attempt(attempt)

        checkpoint = Checkpoint(task_id=task.id, attempt_id=attempt.id, sequence=1, phase="start")
        self.store.save_checkpoint(checkpoint)

        # Verify
        new_store = SQLiteEngineeringStore(db_path=self.db_path)
        latest = new_store.get_latest_checkpoint(attempt.id)
        self.assertIsNotNone(latest)
        self.assertEqual(latest.id, checkpoint.id)
        self.assertEqual(latest.phase, "start")

    def test_create_task_with_limit_is_atomic_and_rejects_capacity_overflow(self):
        accepted = EngineeringTask(id="accepted", task_description="first")
        rejected = EngineeringTask(id="rejected", task_description="second")

        self.assertTrue(self.store.create_task_with_limit(accepted, max_tasks=1))
        self.assertFalse(self.store.create_task_with_limit(rejected, max_tasks=1))
        self.assertIsNone(self.store.get_task("rejected"))

    def test_lease_renewal_requires_current_claim_owner(self):
        task = EngineeringTask(id="leased", task_description="under lease")
        self.store.save_task(task)
        claim = self.store.claim_task(claimed_by="worker-a", lease_seconds=5)
        self.assertIsNotNone(claim)

        self.assertFalse(
            self.store.renew_task_lease(
                "leased", "worker-b", lease_seconds=1, claim_generation=claim.claim_generation
            )
        )
        self.assertTrue(
            self.store.renew_task_lease(
                "leased", "worker-a", lease_seconds=1, claim_generation=claim.claim_generation
            )
        )
        self.assertIsNone(self.store.claim_task(claimed_by="worker-b", lease_seconds=1))

    def test_stale_heartbeat_cannot_renew_reclaimed_task_with_same_worker_id(self):
        self.store.save_task(EngineeringTask(id="reused", task_description="worker ID reuse"))
        now = [1000.0]
        with patch(
            "zcoder.infrastructure.stores.sqlite_engineering.time", SimpleNamespace(time=lambda: now[0])
        ):
            stale = self.store.claim_task(claimed_by="same-id", lease_seconds=1)
            now[0] = 1002.0
            active = self.store.claim_task(claimed_by="same-id", lease_seconds=1)
            self.assertIsNotNone(stale)
            self.assertIsNotNone(active)
            self.assertGreater(active.claim_generation, stale.claim_generation)
            now[0] = 1002.5
            self.assertFalse(
                self.store.renew_task_lease(
                    "reused", "same-id", lease_seconds=10, claim_generation=stale.claim_generation
                )
            )
            self.assertTrue(
                self.store.renew_task_lease(
                    "reused", "same-id", lease_seconds=1, claim_generation=active.claim_generation
                )
            )
            now[0] = 1004.0
            third = self.store.claim_task(claimed_by="next", lease_seconds=1)
            self.assertIsNotNone(third)
            self.assertGreater(third.claim_generation, active.claim_generation)

    def test_late_finalization_and_renewal_cannot_use_prelock_time(self):
        self.store.save_task(EngineeringTask(id="late", task_description="locked operation"))
        now = [1000.0]
        original_connection = self.store._connection

        @contextmanager
        def delayed_connection():
            # Model the database lock becoming available after the lease expired.
            with original_connection() as conn:
                now[0] = 1002.0
                yield conn

        with patch(
            "zcoder.infrastructure.stores.sqlite_engineering.time", SimpleNamespace(time=lambda: now[0])
        ):
            task = self.store.claim_task(claimed_by="owner", lease_seconds=1)
            self.assertIsNotNone(task)
            task.status = TaskStatus.SUCCEEDED
            attempt = Attempt(task_id=task.id, status="SUCCEEDED")
            checkpoint = Checkpoint(task_id=task.id, attempt_id=attempt.id)
            with patch.object(self.store, "_connection", delayed_connection):
                self.assertFalse(self.store.finalize_claimed_task(task, attempt, "owner", checkpoint))
            self.assertEqual(self.store.get_task(task.id).status, TaskStatus.RUNNING)
            self.assertIsNone(self.store.get_latest_checkpoint(attempt.id))
            now[0] = 1000.0
            with patch.object(self.store, "_connection", delayed_connection):
                self.assertFalse(
                    self.store.renew_task_lease(
                        task.id, "owner", lease_seconds=10, claim_generation=task.claim_generation
                    )
                )
            self.assertIsNotNone(self.store.claim_task(claimed_by="replacement", lease_seconds=10))

    def test_only_queued_tasks_can_be_cancelled_and_failed_tasks_retried(self):
        queued = EngineeringTask(id="queued", task_description="queued")
        failed = EngineeringTask(id="failed", task_description="failed", status=TaskStatus.FAILED)
        running = EngineeringTask(id="running", task_description="running", status=TaskStatus.RUNNING)
        self.store.save_task(queued)
        self.store.save_task(failed)
        self.store.save_task(running)

        self.assertTrue(self.store.cancel_queued_task("queued"))
        self.assertEqual(self.store.get_task("queued").status, TaskStatus.CANCELLED)
        self.assertFalse(self.store.cancel_queued_task("queued"))
        self.assertFalse(self.store.cancel_queued_task("running"))
        self.assertTrue(self.store.retry_failed_task("failed"))
        self.assertEqual(self.store.get_task("failed").status, TaskStatus.CREATED)
        self.assertFalse(self.store.retry_failed_task("failed"))

    def test_delete_terminal_task_removes_attempts_and_checkpoints(self):
        task = EngineeringTask(id="terminal", task_description="done", status=TaskStatus.SUCCEEDED)
        self.store.save_task(task)
        attempt = Attempt(task_id=task.id, status="SUCCEEDED")
        checkpoint = Checkpoint(task_id=task.id, attempt_id=attempt.id, sequence=1, phase="execute")
        self.store.create_attempt(attempt)
        self.store.save_checkpoint(checkpoint)

        self.assertFalse(self.store.delete_terminal_task("missing"))
        self.assertTrue(self.store.delete_terminal_task(task.id))
        self.assertIsNone(self.store.get_task(task.id))
        self.assertIsNone(self.store.get_latest_checkpoint(attempt.id))

    def test_fenced_finalization_is_atomic_and_rejects_reclaimed_worker(self):
        task = EngineeringTask(id="fenced", task_description="lease boundary")
        self.store.save_task(task)
        stale = self.store.claim_task(claimed_by="worker-a", lease_seconds=0.01)
        time.sleep(0.03)
        current = self.store.claim_task(claimed_by="worker-b", lease_seconds=5)
        self.assertIsNotNone(stale)
        self.assertIsNotNone(current)

        stale.status = TaskStatus.SUCCEEDED
        stale.metadata["result"] = "stale result"
        stale_attempt = Attempt(task_id=stale.id, status="SUCCEEDED")
        stale_checkpoint = Checkpoint(task_id=stale.id, attempt_id=stale_attempt.id)
        self.assertFalse(self.store.finalize_claimed_task(stale, stale_attempt, "worker-a", stale_checkpoint))
        self.assertEqual(self.store.get_task(task.id).status, TaskStatus.RUNNING)
        self.assertIsNone(self.store.get_latest_checkpoint(stale_attempt.id))

        current.status = TaskStatus.SUCCEEDED
        current.metadata["result"] = "current result"
        current_attempt = Attempt(task_id=current.id, status="SUCCEEDED")
        self.assertTrue(self.store.finalize_claimed_task(current, current_attempt, "worker-b"))
        persisted = self.store.get_task(task.id)
        self.assertEqual(persisted.status, TaskStatus.SUCCEEDED)
        self.assertEqual(persisted.metadata["result"], "current result")


if __name__ == "__main__":
    unittest.main()
