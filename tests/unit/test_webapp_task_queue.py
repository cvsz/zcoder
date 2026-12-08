"""Security and persistence contracts for the Web Console task queue."""

from __future__ import annotations

import os
import stat
import time

import pytest

from webapp.backend.task_queue import WebTaskQueue, local_prompt_handler
from zcoder.domain.models.engineering import TaskStatus
from zcoder.services.engineering_worker import EngineeringWorker


def test_queue_persists_prompt_and_result_across_instances(tmp_path):
    db_path = tmp_path / "tasks.db"
    first = WebTaskQueue(db_path)
    task = first.submit("summarize this", "local-coder", 0.2, 256)
    task.metadata["result"] = "summary"
    task.status = TaskStatus.SUCCEEDED
    first.store.save_task(task)

    reopened = WebTaskQueue(db_path)
    persisted = reopened.get(task.id)
    assert persisted["prompt"] == "summarize this"
    assert persisted["result"] == "summary"
    assert persisted["status"] == "SUCCEEDED"
    assert set(reopened.store.get_task(task.id).metadata) == {
        "model",
        "temperature",
        "max_tokens",
        "system_prompt",
        "personality",
        "agent",
        "skill",
        "result",
    }


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not available")
def test_database_file_is_owner_only(tmp_path):
    db_path = tmp_path / "private.db"
    WebTaskQueue(db_path)

    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600


def test_symlink_database_path_is_rejected(tmp_path):
    real_db = tmp_path / "real.db"
    WebTaskQueue(real_db)
    link_path = tmp_path / "linked.db"
    link_path.symlink_to(real_db)

    with pytest.raises(ValueError, match="must not be a symlink"):
        WebTaskQueue(link_path)


def test_local_model_error_marker_fails_task_without_persisting_response(tmp_path, monkeypatch):
    class ErrorCoder:
        base_url = "http://127.0.0.1:11434/v1"

        def __init__(self, **kwargs):
            self.options = kwargs
            assert kwargs["api_key"] is None

        def generate(self, _prompt, system=None):
            self.options["system"] = system
            return "[ERROR] local model unavailable"

    instances = []

    def create_coder(**kwargs):
        coder = ErrorCoder(**kwargs)
        instances.append(coder)
        return coder

    monkeypatch.setattr("zcoder.services.coder.Coder", create_coder)
    queue = WebTaskQueue(tmp_path / "tasks.db")
    task = queue.submit(
        "try local inference",
        "local-coder",
        0.2,
        128,
        system_prompt="review carefully",
        personality="precise",
    )

    assert EngineeringWorker(queue.store, "test-worker", handler=local_prompt_handler).run_once()
    failed = queue.get(task.id)
    assert failed["status"] == "FAILED"
    assert failed["error"] == "Task execution failed"
    assert failed["result"] is None
    assert instances[0].options["personality_style"] == "precise"
    assert instances[0].options["system"] == "review carefully"


def test_local_handler_rejects_wildcard_bind_address(tmp_path, monkeypatch):
    class WildcardCoder:
        base_url = "http://0.0.0.0:11434/v1"

        def __init__(self, **_kwargs):
            pass

        def generate(self, _prompt):
            pytest.fail("wildcard addresses must be rejected before inference")

    monkeypatch.setattr("zcoder.services.coder.Coder", WildcardCoder)
    queue = WebTaskQueue(tmp_path / "tasks.db")
    task = queue.submit("do local work", "model", 0.3, 128)

    with pytest.raises(RuntimeError, match="loopback host"):
        local_prompt_handler(queue.store.get_task(task.id))


def test_successful_worker_persists_result_with_local_runtime_settings(tmp_path):
    queue = WebTaskQueue(tmp_path / "tasks.db")
    task = queue.submit("return a short answer", "local-coder", 0.3, 128)

    assert EngineeringWorker(
        queue.store, "test-worker", handler=lambda _task: {"result": "answer", "result_truncated": False}
    ).run_once()

    succeeded = queue.get(task.id)
    assert succeeded["status"] == "SUCCEEDED"
    assert succeeded["result"] == "answer"
    assert succeeded["model"] == "local-coder"


def test_worker_lifecycle_can_restart_and_resume_persisted_tasks(tmp_path):
    queue = WebTaskQueue(tmp_path / "tasks.db")
    first_result = []
    first = queue.submit("first", "local-coder", 0.3, 128)
    queue.start(lambda _task: first_result.append("first") or {"result": "one"})
    deadline = time.monotonic() + 3
    while queue.get(first.id)["status"] not in {"SUCCEEDED", "FAILED"} and time.monotonic() < deadline:
        time.sleep(0.01)
    queue.close()
    assert first_result == ["first"]
    assert queue.get(first.id)["status"] == "SUCCEEDED"

    second = queue.submit("second", "local-coder", 0.3, 128)
    queue.start(lambda _task: {"result": "two"})
    deadline = time.monotonic() + 3
    while queue.get(second.id)["status"] not in {"SUCCEEDED", "FAILED"} and time.monotonic() < deadline:
        time.sleep(0.01)
    queue.close()

    assert queue.get(second.id)["status"] == "SUCCEEDED"
