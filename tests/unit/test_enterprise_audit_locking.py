"""Verify audit append locking with independent processes."""

import json
import multiprocessing
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from zcoder.enterprise.audit import AuditEventType, AuditLogger


def _write_events(directory, worker, count, start):
    logger = AuditLogger(directory)
    if not start.wait(20):
        raise RuntimeError("Start signal timed out")
    for sequence in range(count):
        logger.log_event(
            AuditEventType.AUTHENTICATION,
            user_id=f"{worker}:{sequence}",
            details={"payload": "x" * 16384},
        )


def _windows_waiting_writer(directory, started, done):
    started.set()
    AuditLogger(directory).log_event(AuditEventType.AUTHENTICATION, user_id="contender")
    done.set()


class TestAuditLocking(unittest.TestCase):
    def test_concurrent_append_preserves_every_event(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = AuditLogger(directory)
            logger.log_event(AuditEventType.AUTHENTICATION, user_id="preexisting")
            context = multiprocessing.get_context("spawn")
            start = context.Event()
            workers = [
                context.Process(target=_write_events, args=(directory, index, 20, start))
                for index in range(4)
            ]
            try:
                for worker in workers:
                    worker.start()
                start.set()
                for worker in workers:
                    worker.join(30)
                    self.assertEqual(worker.exitcode, 0)
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(5)
            lines = Path(directory, "audit.log").read_text(encoding="utf-8").splitlines()
            records = [json.loads(line) for line in lines]
            self.assertEqual(len(records), 81)
            self.assertEqual(records[0]["user_id"], "preexisting")
            self.assertEqual(
                {record["user_id"] for record in records[1:]},
                {f"{index}:{sequence}" for index in range(4) for sequence in range(20)},
            )
            self.assertEqual(len({record["id"] for record in records}), 81)
            self.assertTrue(all(record["details"]["payload"] == "x" * 16384 for record in records[1:]))
            self.assertEqual(len(logger.search_events()), 81)


if sys.platform == "win32":

    class TestWindowsAuditLocking(unittest.TestCase):
        def test_windows_real_contention_and_release(self):
            import msvcrt

            with tempfile.TemporaryDirectory() as directory:
                logger = AuditLogger(directory)
                logger.log_event(AuditEventType.AUTHENTICATION, user_id="preexisting")
                lock_path = Path(directory, "audit.log.lock")
                context = multiprocessing.get_context("spawn")
                started, done = context.Event(), context.Event()
                worker = context.Process(target=_windows_waiting_writer, args=(directory, started, done))
                with lock_path.open("r+b") as lock:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    try:
                        worker.start()
                        self.assertTrue(started.wait(20))
                        self.assertFalse(done.wait(0.5))
                        self.assertEqual(len(logger.search_events()), 1)
                    finally:
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                try:
                    self.assertTrue(done.wait(20))
                    worker.join(20)
                    self.assertEqual(worker.exitcode, 0)
                    self.assertEqual(
                        [event.user_id for event in logger.search_events()], ["preexisting", "contender"]
                    )
                finally:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(5)
                self.assertTrue(lock_path.is_file())
                self.assertEqual(lock_path.stat().st_size, 0)

        def test_windows_lock_failure_does_not_append(self):
            with tempfile.TemporaryDirectory() as directory:
                logger = AuditLogger(directory)
                logger.log_event(AuditEventType.AUTHENTICATION, user_id="preexisting")
                path = Path(directory, "audit.log")
                before = path.read_bytes()
                with patch("msvcrt.locking", side_effect=OSError("lock unavailable")):
                    with self.assertRaises(OSError):
                        logger.log_event(AuditEventType.AUTHENTICATION, user_id="must-not-append")
                self.assertEqual(path.read_bytes(), before)
                logger.log_event(AuditEventType.AUTHENTICATION, user_id="after-release")
                self.assertEqual(len(logger.search_events()), 2)

        def test_windows_rejects_nonregular_sidecar(self):
            with tempfile.TemporaryDirectory() as directory:
                logger = AuditLogger(directory)
                lock_path = Path(directory, "audit.log.lock")
                lock_path.mkdir()
                with self.assertRaises(OSError):
                    logger.log_event(AuditEventType.AUTHENTICATION)
                self.assertFalse(Path(directory, "audit.log").exists())
                self.assertTrue(lock_path.is_dir())

        def test_windows_rejects_hardlinked_sidecar(self):
            with tempfile.TemporaryDirectory() as directory:
                logger = AuditLogger(directory)
                sentinel = Path(directory, "unrelated-file")
                sentinel.write_bytes(b"preserve")
                os.link(sentinel, Path(directory, "audit.log.lock"))
                with self.assertRaises(OSError):
                    logger.log_event(AuditEventType.AUTHENTICATION)
                self.assertEqual(sentinel.read_bytes(), b"preserve")
                self.assertFalse(Path(directory, "audit.log").exists())


if __name__ == "__main__":
    unittest.main()
