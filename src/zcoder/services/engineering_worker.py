"""engineering_worker.py — Executes claimed engineering tasks.

Bounded drain loop: claim -> execute via injected handler -> record
attempt/checkpoint -> complete. Fail-closed: handler exceptions mark the task
FAILED and the loop continues. Exits cleanly when no claimable task remains
(drain-complete) or when ``max_tasks`` is reached.
"""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Callable
from threading import Event, Thread
from typing import Any, Protocol, cast

from zcoder.core.exceptions import ConfigError
from zcoder.domain.interfaces.engineering_store import EngineeringStore
from zcoder.domain.models.engineering import Attempt, Checkpoint, EngineeringTask, TaskStatus

logger = logging.getLogger(__name__)

Handler = Callable[[EngineeringTask], Any]


class LeaseClaimingEngineeringStore(Protocol):
    def claim_task(
        self,
        task_id: str | None = None,
        claimed_by: str = "default-worker",
        lease_seconds: float = 60.0,
    ) -> EngineeringTask | None:
        pass


class LeaseRenewingEngineeringStore(Protocol):
    def renew_task_lease(
        self, task_id: str, claimed_by: str, lease_seconds: float, *, claim_generation: int
    ) -> bool:
        pass


class FencedFinalizingEngineeringStore(Protocol):
    def finalize_claimed_task(
        self,
        task: EngineeringTask,
        attempt: Attempt,
        claimed_by: str,
        checkpoint: Checkpoint | None = None,
    ) -> bool:
        pass


def _default_handler(task: EngineeringTask) -> dict[str, Any]:
    """Reject execution until the caller supplies a runtime handler."""
    raise ConfigError("No engineering task handler configured")


class EngineeringWorker:
    def __init__(
        self,
        store: EngineeringStore,
        worker_id: str,
        handler: Handler | None = None,
        lease_seconds: float = 60.0,
    ):
        self.store = store
        self.worker_id = worker_id
        self.handler = handler or _default_handler
        self.lease_seconds = lease_seconds
        # PostgreSQL stores expose atomic claims; SQLite additionally supports
        # worker identity and lease arguments.
        params = inspect.signature(self.store.claim_task).parameters
        self._store_supports_lease_claim = "claimed_by" in params
        self._store_supports_lease_renewal = callable(getattr(self.store, "renew_task_lease", None))
        self._store_supports_fenced_finalization = callable(
            getattr(self.store, "finalize_claimed_task", None)
        )

    def _claim(self, task_id: str | None = None) -> EngineeringTask | None:
        if self._store_supports_lease_claim:
            lease_store = cast(LeaseClaimingEngineeringStore, self.store)
            return lease_store.claim_task(
                task_id=task_id, claimed_by=self.worker_id, lease_seconds=self.lease_seconds
            )
        return self.store.claim_task()

    def run_once(self) -> bool:
        """Claim and process a single task. Returns False when nothing is claimable."""
        task = self._claim()
        if task is None:
            return False
        logger.info("Worker %s claimed task %s", self.worker_id, task.id)
        attempt = Attempt(task_id=task.id, generation=max(1, task.claim_generation))
        heartbeat_stop = Event()
        ownership_lost = Event()
        heartbeat: Thread | None = None
        if self._store_supports_lease_renewal and self._store_supports_lease_claim:
            heartbeat = Thread(
                target=self._renew_lease,
                args=(task.id, task.claim_generation, heartbeat_stop, ownership_lost),
                name=f"lease-heartbeat-{task.id}",
                daemon=True,
            )
            heartbeat.start()
        try:
            try:
                result = self.handler(task)
            except Exception as exc:
                if ownership_lost.is_set():
                    logger.warning(
                        "Worker %s lost lease for task %s; ignoring stale failure", self.worker_id, task.id
                    )
                    return True
                # Fail-closed: record the failure, never crash the drain loop.
                logger.exception("Handler failed for task %s: %s", task.id, exc)
                attempt.status = "FAILED"
                attempt.completed_at = time.time()
                task.status = TaskStatus.FAILED
                task.metadata["error"] = "Task execution failed"
                if self._store_supports_fenced_finalization:
                    self._finalize_claimed_task(task, attempt)
                else:
                    self.store.create_attempt(attempt)
                    self.store.save_task(task)
                return True

            if ownership_lost.is_set():
                logger.warning(
                    "Worker %s lost lease for task %s; ignoring stale result", self.worker_id, task.id
                )
                return True

            attempt.status = "SUCCEEDED"
            attempt.completed_at = time.time()
            checkpoint = Checkpoint(
                task_id=task.id,
                attempt_id=attempt.id,
                sequence=1,
                phase="execute",
                state_snapshot={"result": result},
            )
            if isinstance(result, dict):
                task.metadata.update(result)
            else:
                task.metadata["result"] = result
            task.status = TaskStatus.SUCCEEDED
            if self._store_supports_fenced_finalization:
                self._finalize_claimed_task(task, attempt, checkpoint)
            else:
                self.store.create_attempt(attempt)
                self.store.save_checkpoint(checkpoint)
                self.store.save_task(task)
            return True
        finally:
            # Keep renewing while the result and its atomic fenced completion
            # are being persisted; stopping sooner creates a needless lease gap.
            self._stop_heartbeat(heartbeat_stop, heartbeat)

    def _finalize_claimed_task(
        self,
        task: EngineeringTask,
        attempt: Attempt,
        checkpoint: Checkpoint | None = None,
    ) -> bool:
        finalize_store = cast(FencedFinalizingEngineeringStore, self.store)
        finalize = finalize_store.finalize_claimed_task
        persisted = finalize(task, attempt, self.worker_id, checkpoint)
        if not persisted:
            logger.warning(
                "Worker %s lost lease for task %s; ignoring stale completion", self.worker_id, task.id
            )
        return persisted

    def _renew_lease(self, task_id: str, claim_generation: int, stop: Event, ownership_lost: Event) -> None:
        interval = max(0.01, min(30.0, self.lease_seconds / 3.0))
        store = cast(LeaseRenewingEngineeringStore, self.store)
        while not stop.wait(interval):
            try:
                if not store.renew_task_lease(
                    task_id, self.worker_id, self.lease_seconds, claim_generation=claim_generation
                ):
                    ownership_lost.set()
                    return
            except Exception:
                logger.exception("Worker %s could not renew lease for task %s", self.worker_id, task_id)
                ownership_lost.set()
                return

    @staticmethod
    def _stop_heartbeat(stop: Event, heartbeat: Thread | None) -> None:
        stop.set()
        if heartbeat is not None:
            heartbeat.join(timeout=1.0)

    def run(self, max_tasks: int | None = None) -> int:
        """Drain claimable tasks until the queue is empty (or ``max_tasks`` hit).

        Returns the number of tasks processed. A clean drain-complete exit is an
        empty claim result, which also covers expired-lease tasks once they have
        been reclaimed and finished.
        """
        processed = 0
        while max_tasks is None or processed < max_tasks:
            if not self.run_once():
                break
            processed += 1
        logger.info("Worker %s drained %d task(s); exiting.", self.worker_id, processed)
        return processed
