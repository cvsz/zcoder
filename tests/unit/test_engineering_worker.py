import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from zcoder.domain.models.engineering import EngineeringTask, TaskStatus
from zcoder.infrastructure.stores.sqlite_engineering import SQLiteEngineeringStore
from zcoder.services.engineering_worker import EngineeringWorker


class FakeStore:
    """In-memory stand-in mirroring SQLiteEngineeringStore claim semantics."""

    def __init__(self):
        self.tasks: dict[str, EngineeringTask] = {}
        self.attempts = []
        self.checkpoints = []
        self.now = 1000.0
        self.lease_kwargs_seen = []

    def seed(self, task_id, status=TaskStatus.CREATED, lease_expires_at=None):
        task = EngineeringTask(id=task_id, task_description=f"desc-{task_id}")
        task.status = status
        self.tasks[task.id] = task
        if lease_expires_at is not None:
            # Simulate persisted lease metadata via a side channel.
            self._leases = getattr(self, "_leases", {})
            self._leases[task.id] = lease_expires_at
        return task

    def claim_task(self, task_id=None, claimed_by="default-worker", lease_seconds=60.0):
        self.lease_kwargs_seen.append((claimed_by, lease_seconds))
        now = self.now
        candidates = [
            t
            for t in self.tasks.values()
            if t.status == TaskStatus.CREATED
            or (t.status == TaskStatus.RUNNING and getattr(self, "_leases", {}).get(t.id, 0) < now)
        ]
        if task_id is not None:
            candidates = [t for t in candidates if t.id == task_id]
        if not candidates:
            return None
        task = sorted(candidates, key=lambda t: t.created_at)[0]
        task.status = TaskStatus.RUNNING
        return task

    def create_attempt(self, attempt):
        self.attempts.append(attempt)

    def save_checkpoint(self, checkpoint):
        self.checkpoints.append(checkpoint)

    def save_task(self, task):
        self.tasks[task.id] = task


class TestEngineeringWorker(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.worker = EngineeringWorker(self.store, "w1", handler=lambda task: {"ok": True})

    def test_success_path_writes_attempt_and_checkpoint(self):
        self.store.seed("t1")
        calls = []

        def handler(task):
            calls.append(task.id)
            return {"ok": True}

        worker = EngineeringWorker(self.store, "w1", handler=handler)
        processed = worker.run(max_tasks=5)

        self.assertEqual(processed, 1)
        self.assertEqual(calls, ["t1"])
        self.assertEqual(len(self.store.attempts), 1)
        self.assertEqual(self.store.attempts[0].status, "SUCCEEDED")
        self.assertEqual(self.store.attempts[0].task_id, "t1")
        self.assertIsNotNone(self.store.attempts[0].completed_at)
        self.assertEqual(len(self.store.checkpoints), 1)
        self.assertEqual(self.store.checkpoints[0].attempt_id, self.store.attempts[0].id)
        self.assertEqual(self.store.tasks["t1"].status, TaskStatus.SUCCEEDED)
        # Lease parameters forwarded to the store claim.
        self.assertIn(("w1", 60.0), self.store.lease_kwargs_seen)

    def test_handler_exception_marks_failed_without_crashing(self):
        self.store.seed("bad")
        self.store.seed("good")

        def handler(task):
            if task.id == "bad":
                raise RuntimeError("boom")
            return {"ok": True}

        worker = EngineeringWorker(self.store, "w1", handler=handler)
        processed = worker.run()

        self.assertEqual(processed, 2)
        failed_attempt = [a for a in self.store.attempts if a.task_id == "bad"][0]
        self.assertEqual(failed_attempt.status, "FAILED")
        good_attempt = [a for a in self.store.attempts if a.task_id == "good"][0]
        self.assertEqual(good_attempt.status, "SUCCEEDED")
        self.assertEqual(self.store.tasks["bad"].status, TaskStatus.FAILED)
        self.assertEqual(self.store.tasks["good"].status, TaskStatus.SUCCEEDED)
        # A failed task produces no checkpoint.
        self.assertTrue(all(c.task_id != "bad" for c in self.store.checkpoints))

    def test_missing_handler_marks_failed_without_completion_checkpoint(self):
        self.store.seed("unconfigured")
        worker = EngineeringWorker(self.store, "w1")

        self.assertEqual(worker.run(), 1)

        self.assertEqual(self.store.tasks["unconfigured"].status, TaskStatus.FAILED)
        self.assertEqual(self.store.attempts[0].status, "FAILED")
        self.assertEqual(self.store.checkpoints, [])

    def test_drain_exit_on_empty_queue(self):
        processed = self.worker.run()
        self.assertEqual(processed, 0)
        self.assertEqual(self.store.attempts, [])

    def test_drain_exit_after_processing_all_work(self):
        for i in range(3):
            self.store.seed(f"t{i}")
        processed = self.worker.run()
        self.assertEqual(processed, 3)
        statuses = {tid: t.status for tid, t in self.store.tasks.items()}
        self.assertEqual(statuses, {f"t{i}": TaskStatus.SUCCEEDED for i in range(3)})

    def test_expired_lease_running_task_is_reclaimable(self):
        # RUNNING task whose lease expired before the worker started.
        self.store.seed("stale", status=TaskStatus.RUNNING, lease_expires_at=self.store.now - 10)
        self.worker.run()
        attempt = self.store.attempts[0]
        self.assertEqual(attempt.task_id, "stale")
        self.assertEqual(attempt.status, "SUCCEEDED")
        self.assertEqual(self.store.tasks["stale"].status, TaskStatus.SUCCEEDED)

    def test_unexpired_lease_running_task_is_not_claimed(self):
        self.store.seed("fresh", status=TaskStatus.RUNNING, lease_expires_at=self.store.now + 999)
        processed = self.worker.run()
        self.assertEqual(processed, 0)


class TestSQLiteEngineeringWorkerLease(unittest.TestCase):
    def test_heartbeat_prevents_second_worker_from_reclaiming_slow_task(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            now = [1000.0]
            store = SQLiteEngineeringStore(Path(tmp_dir) / "engineering.db")
            store.save_task(EngineeringTask(id="slow", task_description="slow task"))
            handler_started = Event()
            finish_handler = Event()
            renewed = Event()

            class ObservedStore:
                def __getattr__(self, name):
                    return getattr(store, name)

                def renew_task_lease(self, task_id, worker_id, lease_seconds, *, claim_generation):
                    result = store.renew_task_lease(
                        task_id, worker_id, lease_seconds, claim_generation=claim_generation
                    )
                    if result and now[0] >= 1000.06:
                        renewed.set()
                    return result

            def slow_handler(_task):
                handler_started.set()
                if not finish_handler.wait(5):
                    raise TimeoutError("test did not release worker")
                return {"ok": True}

            # Advance a store-local logical clock, not real scheduler time.
            # The second worker tries after the initial lease would have expired,
            # but after observing a real successful SQLite renewal.
            with patch(
                "zcoder.infrastructure.stores.sqlite_engineering.time", SimpleNamespace(time=lambda: now[0])
            ):
                first_worker = EngineeringWorker(
                    ObservedStore(), "worker-a", handler=slow_handler, lease_seconds=0.09
                )
                first = Thread(target=first_worker.run_once)
                first.start()
                try:
                    self.assertTrue(handler_started.wait(3))
                    now[0] = 1000.06
                    self.assertTrue(renewed.wait(3))
                    now[0] = 1000.11
                    second_worker = EngineeringWorker(
                        store,
                        "worker-b",
                        handler=lambda _task: self.fail("the second worker must not claim a renewed task"),
                        lease_seconds=0.09,
                    )
                    self.assertFalse(second_worker.run_once())
                finally:
                    finish_handler.set()
                    first.join(timeout=5)

            self.assertFalse(first.is_alive())
            self.assertEqual(store.get_task("slow").status, TaskStatus.SUCCEEDED)

    def test_heartbeat_remains_active_during_fenced_finalization(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = SQLiteEngineeringStore(Path(tmp_dir) / "engineering.db")
            store.save_task(EngineeringTask(id="commit", task_description="commit result"))
            finalizing = Event()
            renewed_during_finalization = Event()

            class ObservedStore:
                def __getattr__(self, name):
                    return getattr(store, name)

                def renew_task_lease(self, task_id, worker_id, lease_seconds, *, claim_generation):
                    result = store.renew_task_lease(
                        task_id, worker_id, lease_seconds, claim_generation=claim_generation
                    )
                    if result and finalizing.is_set():
                        renewed_during_finalization.set()
                    return result

                def finalize_claimed_task(self, task, attempt, worker_id, checkpoint=None):
                    finalizing.set()
                    if not renewed_during_finalization.wait(3):
                        raise TimeoutError("heartbeat stopped before fenced completion")
                    return store.finalize_claimed_task(task, attempt, worker_id, checkpoint)

            with patch(
                "zcoder.infrastructure.stores.sqlite_engineering.time", SimpleNamespace(time=lambda: 1000.0)
            ):
                worker = EngineeringWorker(
                    ObservedStore(), "worker-a", handler=lambda _: {"ok": True}, lease_seconds=0.09
                )
                self.assertTrue(worker.run_once())
            self.assertTrue(renewed_during_finalization.is_set())
            self.assertEqual(store.get_task("commit").status, TaskStatus.SUCCEEDED)

    def test_worker_does_not_persist_result_after_lease_ownership_is_lost(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            backing_store = SQLiteEngineeringStore(Path(tmp_dir) / "engineering.db")
            backing_store.save_task(EngineeringTask(id="lost", task_description="lost claim"))

            renewal_rejected = Event()
            now = [1000.0]

            class LeaseLosingStore:
                def __getattr__(self, name):
                    return getattr(backing_store, name)

                def renew_task_lease(self, _task_id, _worker_id, lease_seconds, *, claim_generation):
                    now[0] = 1001.0
                    if backing_store.claim_task(claimed_by="replacement", lease_seconds=60) is None:
                        raise AssertionError("replacement failed to claim expired task")
                    renewal_rejected.set()
                    return False

            handler_started = Event()
            finish_handler = Event()

            def stale_handler(_task):
                handler_started.set()
                finish_handler.wait(2)
                return {"secret": "result"}

            worker = EngineeringWorker(
                LeaseLosingStore(),
                "worker-lost",
                handler=stale_handler,
                lease_seconds=0.09,
            )
            thread = Thread(target=worker.run_once)
            with patch(
                "zcoder.infrastructure.stores.sqlite_engineering.time", SimpleNamespace(time=lambda: now[0])
            ):
                thread.start()
                try:
                    self.assertTrue(handler_started.wait(3))
                    self.assertTrue(renewal_rejected.wait(3))
                finally:
                    finish_handler.set()
                    thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertEqual(backing_store.get_task("lost").status, TaskStatus.RUNNING)
            with sqlite3.connect(backing_store.db_path) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
