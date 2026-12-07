"""Durable local task queue for the Web Console."""

from __future__ import annotations

import os
import stat
import threading
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from zcoder.domain.models.engineering import EngineeringTask, TaskStatus
from zcoder.infrastructure.stores.sqlite_engineering import SQLiteEngineeringStore
from zcoder.services.engineering_worker import EngineeringWorker

MAX_RETAINED_TASKS = 500
MAX_PROMPT_CHARS = 200_000
MAX_RESULT_CHARS = 200_000


class WebTaskQueue:
    """SQLite-backed prompt queue executed by a single local worker thread."""

    def __init__(self, db_path: Path | str | None = None):
        configured = db_path or os.getenv("ZCODER_WEB_TASK_DB") or Path.home() / ".zcoder" / "web_tasks.db"
        self.db_path = Path(configured).expanduser()
        if self.db_path.is_symlink():
            raise ValueError("Web task database path must not be a symlink")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.store = SQLiteEngineeringStore(self.db_path)
        os.chmod(self.db_path, stat.S_IRUSR | stat.S_IWUSR)
        self.worker_id = f"web-{os.getpid()}-{uuid.uuid4().hex}"
        self._worker: EngineeringWorker | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, handler) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._wake.clear()
        self._worker = EngineeringWorker(self.store, self.worker_id, handler=handler, lease_seconds=60)
        self._thread = threading.Thread(target=self._run, name="zcoder-web-task-worker", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                worker = self._worker
                processed = worker.run_once() if worker is not None else False
            except Exception:
                # Keep the service alive; an expired SQLite lease is recoverable.
                processed = False
            if not processed:
                self._wake.wait(1.0)
                self._wake.clear()

    def submit(
        self,
        prompt: str,
        model: str,
        temperature: float,
        max_tokens: int,
        *,
        system_prompt: str | None = None,
        personality: str | None = None,
        agent: str | None = None,
        skill: str | None = None,
    ) -> EngineeringTask:
        if not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError("prompt must contain 1 to 200,000 characters")
        task = EngineeringTask(
            task_description=prompt,
            metadata={
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "system_prompt": system_prompt,
                "personality": personality,
                "agent": agent,
                "skill": skill,
            },
        )
        if not self.store.create_task_with_limit(task, MAX_RETAINED_TASKS):
            raise OverflowError("Task history is full; delete terminal tasks before submitting more")
        self._wake.set()
        return task

    def list(self) -> list[dict[str, Any]]:
        return [self.serialize(task, detail=False) for task in self.store.list_tasks()]

    def get(self, task_id: str) -> dict[str, Any] | None:
        task = self.store.get_task(task_id)
        return self.serialize(task) if task else None

    @staticmethod
    def serialize(task: EngineeringTask, detail: bool = True) -> dict[str, Any]:
        metadata = task.metadata or {}
        prompt = task.task_description
        result = metadata.get("result")
        prompt_limit = MAX_PROMPT_CHARS if detail else 500
        result_limit = MAX_RESULT_CHARS if detail else 500
        return {
            "id": task.id,
            "status": task.status.value if isinstance(task.status, TaskStatus) else str(task.status),
            "prompt": prompt[:prompt_limit],
            "prompt_truncated": len(prompt) > prompt_limit,
            "model": metadata.get("model"),
            "temperature": metadata.get("temperature"),
            "max_tokens": metadata.get("max_tokens"),
            "personality": metadata.get("personality"),
            "agent": metadata.get("agent"),
            "skill": metadata.get("skill"),
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "result": result[:result_limit] if isinstance(result, str) else result,
            "result_truncated": bool(metadata.get("result_truncated"))
            or (isinstance(result, str) and len(result) > result_limit),
            "result_storage_truncated": bool(metadata.get("result_truncated")),
            "error": metadata.get("error"),
        }

    def cancel(self, task_id: str) -> bool:
        return self.store.cancel_queued_task(task_id)

    def retry(self, task_id: str) -> bool:
        changed = self.store.retry_failed_task(task_id)
        if changed:
            self._wake.set()
        return changed

    def delete(self, task_id: str) -> bool:
        return self.store.delete_terminal_task(task_id)

    def counts(self) -> dict[str, int]:
        tasks = self.store.list_tasks()
        return {
            "total_tasks": len(tasks),
            "queued_jobs": sum(task.status == TaskStatus.CREATED for task in tasks),
            "running_tasks": sum(task.status == TaskStatus.RUNNING for task in tasks),
            "completed_tasks": sum(task.status == TaskStatus.SUCCEEDED for task in tasks),
            "failed_tasks": sum(task.status == TaskStatus.FAILED for task in tasks),
            "cancelled_tasks": sum(task.status == TaskStatus.CANCELLED for task in tasks),
            "active_workers": int(bool(self._thread and self._thread.is_alive())),
        }

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2)


def local_prompt_handler(task: EngineeringTask) -> dict[str, Any]:
    """Run a queued prompt through the configured loopback Coder runtime."""
    from zcoder.services.coder import Coder

    metadata = task.metadata
    coder = Coder(
        api_key=None,
        model=metadata["model"],
        temperature=metadata["temperature"],
        max_tokens=metadata["max_tokens"],
        personality_style=metadata.get("personality"),
    )
    endpoint = urllib.parse.urlsplit(coder.base_url)
    if endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("Local model endpoint must use a loopback host")
    response = coder.generate(task.task_description, system=metadata.get("system_prompt"))
    if response.startswith(("[ERROR]", "[API ERROR ")):
        raise RuntimeError("Local model request failed")
    return {"result": response[:MAX_RESULT_CHARS], "result_truncated": len(response) > MAX_RESULT_CHARS}
