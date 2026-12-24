"""Backend contracts for the features exposed by the Web Console."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi import HTTPException
from fastapi.testclient import TestClient

import webapp.backend.server as server
import zcoder.core.outbound_security as outbound_security


@pytest.fixture
def client(monkeypatch, request):
    from webapp.backend.task_queue import WebTaskQueue

    queue_dir = tempfile.TemporaryDirectory(prefix="zcoder-web-task-tests-")
    request.addfinalizer(queue_dir.cleanup)
    queue = WebTaskQueue(Path(queue_dir.name) / "web-tasks.db")
    monkeypatch.setattr(queue, "start", lambda _handler: None)
    monkeypatch.setattr(server, "_task_queue", queue)
    monkeypatch.setenv("ZCODER_WEB_API_KEY", "test-web-api-key")
    monkeypatch.setenv("ZCODER_MODEL", "local")
    monkeypatch.setenv("ZCODER_WEB_ALLOWED_HOSTS", "localhost,testserver")
    monkeypatch.setattr(server, "_load_sectors", lambda: [])
    return TestClient(
        server.app,
        base_url="http://localhost",
        headers={"Authorization": "Bearer test-web-api-key"},
    )


@pytest.mark.parametrize("temperature", [4.0, True])
def test_config_rejects_invalid_temperature_before_write(client, monkeypatch, temperature):
    writes = []
    monkeypatch.setattr(server.Config, "set", lambda self, key, value: writes.append((key, value)))

    response = client.post("/api/config", json={"temperature": temperature})

    assert response.status_code == 422
    assert writes == []


def test_config_reads_and_persists_max_tokens(client, monkeypatch):
    writes = []
    monkeypatch.setattr(
        server.Config, "all", lambda self: {"model": "local", "temperature": 0.3, "max_tokens": 8192}
    )
    monkeypatch.setattr(server.Config, "set", lambda self, key, value: writes.append((key, value)))

    assert client.get("/api/config").json()["max_tokens"] == 8192
    response = client.post("/api/config", json={"max_tokens": 12000})

    assert response.status_code == 200
    assert writes == [("max_tokens", 12000)]


def test_chat_defaults_use_saved_max_tokens_when_omitted(monkeypatch):
    values = {"model": "local", "temperature": 0.25, "max_tokens": 12000}
    monkeypatch.setattr(server.Config, "get", lambda self, key, default=None: values.get(key, default))

    resolved = server._resolve_chat_defaults(server.ChatRequest(prompt="hello"))

    assert resolved.max_tokens == 12000


def test_queued_task_uses_saved_max_tokens_when_omitted(client, monkeypatch):
    values = {"model": "local", "temperature": 0.25, "max_tokens": 12000}
    monkeypatch.setattr(server.Config, "get", lambda self, key, default=None: values.get(key, default))

    response = client.post("/api/admin/tasks", json={"prompt": "use saved defaults"})

    assert response.status_code == 202
    task = server._web_task_queue().store.get_task(response.json()["id"])
    assert task.metadata["max_tokens"] == 12000


@pytest.mark.parametrize("max_tokens", [0, 64001, True])
def test_config_rejects_invalid_max_tokens_before_write(client, monkeypatch, max_tokens):
    writes = []
    monkeypatch.setattr(server.Config, "set", lambda self, key, value: writes.append((key, value)))

    response = client.post("/api/config", json={"max_tokens": max_tokens})

    assert response.status_code == 422
    assert writes == []


def test_admin_provider_catalog_does_not_advertise_hosted_inference(client):
    providers = client.get("/api/admin/providers").json()

    assert all(provider["id"] == "local" for provider in providers)


def test_model_sector_routes_return_not_found_for_unknown_sector(client, monkeypatch):
    monkeypatch.setattr(server, "load_config", lambda _path: {})
    monkeypatch.setattr(server, "build_sectors", lambda _config: [])

    status = client.get("/api/model-sectors/missing/status")
    control = client.post("/api/model-sectors/missing/control", json={"action": "start"})

    assert status.status_code == 404
    assert control.status_code == 404


def test_model_sector_operation_error_returns_safe_gateway_error(client, monkeypatch):
    class Sector:
        pass

    monkeypatch.setattr(server, "load_config", lambda _path: {})
    monkeypatch.setattr(server, "build_sectors", lambda _config: [Sector()])
    monkeypatch.setattr(server, "sector_by_name", lambda _sectors, _name: Sector())
    monkeypatch.setattr(
        server, "start_sector", lambda *_args: (_ for _ in ()).throw(server.ModelServerError("private path"))
    )

    response = client.post("/api/model-sectors/flash/control", json={"action": "start"})

    assert response.status_code == 502
    assert response.json()["detail"] == "Model server operation failed"
    assert "private path" not in response.text


def test_model_sector_failure_does_not_log_untrusted_sector_name(client, monkeypatch, caplog):
    class Sector:
        pass

    monkeypatch.setattr(server, "load_config", lambda _path: {})
    monkeypatch.setattr(server, "build_sectors", lambda _config: [Sector()])
    monkeypatch.setattr(server, "sector_by_name", lambda _sectors, _name: Sector())
    monkeypatch.setattr(
        server, "start_sector", lambda *_args: (_ for _ in ()).throw(server.ModelServerError("failed"))
    )

    response = client.post("/api/model-sectors/flash%0Aforged/control", json={"action": "start"})

    assert response.status_code == 502
    assert not any(getattr(record, "sector", None) == "flash\nforged" for record in caplog.records)


def test_admin_metrics_reports_measured_task_and_worker_counts(client):
    metrics = client.get("/api/admin/metrics").json()

    assert metrics["active_workers"] == 0
    assert metrics["total_tasks"] == 0
    assert metrics["queued_jobs"] == 0
    assert metrics["job_queue_availability"] == "healthy"


def test_local_task_api_supports_queue_cancel_and_terminal_delete(client):
    queued = client.post(
        "/api/admin/tasks", json={"prompt": "answer briefly", "model": "local", "temperature": 0.2}
    )
    assert queued.status_code == 202
    task_id = queued.json()["id"]
    assert queued.json()["status"] == "CREATED"
    assert client.get("/api/admin/tasks").json()[0]["prompt"] == "answer briefly"

    cancelled = client.post(f"/api/admin/tasks/{task_id}/cancel", json={})
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert client.post(f"/api/admin/tasks/{task_id}/cancel", json={}).status_code == 409
    deleted = client.delete(f"/api/admin/tasks/{task_id}")
    assert deleted.json() == {"ok": True}
    assert client.get(f"/api/admin/tasks/{task_id}").status_code == 404


def test_queued_task_uses_selected_agent_skill_personality_and_system_prompt(client):
    response = client.post(
        "/api/admin/tasks",
        json={
            "prompt": "review this implementation",
            "model": "local",
            "agent": "code_reviewer",
            "skill": "security",
            "personality": "precise",
            "system": "Focus on authentication boundaries.",
        },
    )

    assert response.status_code == 202
    assert response.json()["agent"] == "code_reviewer"
    assert response.json()["skill"] == "security"
    assert response.json()["personality"] == "precise"
    metadata = server._web_task_queue().store.get_task(response.json()["id"]).metadata
    assert "code review agent" in metadata["system_prompt"]
    assert "Apply the 'security' skill" in metadata["system_prompt"]
    assert "Focus on authentication boundaries." in metadata["system_prompt"]


def test_queued_task_rejects_unknown_runtime_selections(client):
    response = client.post("/api/admin/tasks", json={"prompt": "review", "agent": "unknown-role"})
    assert response.status_code == 400


def test_queued_task_rejects_unknown_local_model(client):
    response = client.post("/api/admin/tasks", json={"prompt": "review", "model": "unknown-model"})
    assert response.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {"prompt": "bad model", "model": " "},
        {"prompt": "bad temp", "temperature": True},
        {"prompt": "bad token count", "max_tokens": True},
    ],
)
def test_local_task_api_rejects_invalid_model_and_temperature(client, payload):
    response = client.post("/api/admin/tasks", json=payload)
    assert response.status_code == 422


def test_local_task_mutations_require_configured_bearer_key(client, monkeypatch):
    monkeypatch.setenv("ZCODER_WEB_API_KEY", "test-local-key")
    wrong_key = {"Authorization": "Bearer wrong-test-key"}
    assert client.get("/api/admin/tasks", headers=wrong_key).status_code == 401
    assert client.post("/api/admin/tasks", json={"prompt": "do work"}, headers=wrong_key).status_code == 401
    headers = {"Authorization": "Bearer test-local-key"}
    assert client.get("/api/admin/tasks", headers=headers).status_code == 200


def test_task_routes_fail_closed_when_bearer_key_is_unconfigured(client, monkeypatch):
    monkeypatch.delenv("ZCODER_WEB_API_KEY")
    no_identity = {"Authorization": ""}

    response = client.get("/api/admin/tasks", headers=no_identity)
    assert response.status_code == 503
    assert "must be configured" in response.json()["detail"]
    assert client.get("/api/sessions", headers=no_identity).status_code == 503


def test_task_inventory_uses_bounded_previews_and_detail_route_returns_full_output(client):
    task = server._web_task_queue().submit("p" * 800, "local", 0.2, 128)
    task.metadata["result"] = "r" * 900
    task.status = "SUCCEEDED"
    server._web_task_queue().store.save_task(task)

    inventory = client.get("/api/admin/tasks").json()
    assert len(inventory[0]["prompt"]) == 500
    assert inventory[0]["prompt_truncated"] is True
    assert len(inventory[0]["result"]) == 500
    assert inventory[0]["result_truncated"] is True

    detail = client.get(f"/api/admin/tasks/{task.id}").json()
    assert len(detail["prompt"]) == 800
    assert len(detail["result"]) == 900


def test_task_submission_returns_conflict_when_retained_capacity_is_full(client, monkeypatch):
    import webapp.backend.task_queue as task_queue

    monkeypatch.setattr(task_queue, "MAX_RETAINED_TASKS", 1)
    queue = server._web_task_queue()
    queue.submit("retained", "local", 0.2, 128)

    response = client.post("/api/admin/tasks", json={"prompt": "overflow", "model": "local"})
    assert response.status_code == 409


def test_admin_hardware_uses_measured_memory_or_marks_it_unknown(client):
    hardware = client.get("/api/admin/hardware").json()

    assert hardware["ram_total_bytes"] is None or hardware["ram_total_bytes"] > 0
    assert hardware["ram_available_bytes"] is None or hardware["ram_available_bytes"] > 0


def test_admin_endpoint_redacts_credentials_and_query(monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setenv("ZCODER_BASE_URL", "http://user:secret@127.0.0.1:11434/v1?token=hidden")

    providers = server._admin_providers()
    hardware = server._admin_hardware()

    assert "secret" not in providers[0]["endpoint"]
    assert "token" not in providers[0]["endpoint"]
    assert "secret" not in hardware["local_endpoint"]
    assert "token" not in hardware["local_endpoint"]


def test_config_api_persists_model_and_temperature(client, monkeypatch):
    writes = []

    class FakeConfig:
        def set(self, key, value):
            writes.append((key, value))

    monkeypatch.setattr(server, "Config", FakeConfig)

    response = client.post("/api/config", json={"model": "local-coder", "temperature": 0.65})

    assert response.status_code == 200
    assert writes == [("model", "local-coder"), ("temperature", 0.65)]


def test_chat_uses_persisted_model_and_temperature_when_omitted(client, monkeypatch):
    values = {"model": "local-configured", "temperature": 0.65}
    captured = {}

    class FakeConfig:
        def get(self, key, default=None):
            return values.get(key, default)

    def fake_generate(self, *args, **kwargs):
        captured["model"] = self.model
        captured["temperature"] = self.temperature
        return "ok"

    monkeypatch.setattr(server, "Config", FakeConfig)
    monkeypatch.setattr(server.Coder, "generate", fake_generate)

    response = client.post("/api/chat", json={"prompt": "hello"})

    assert response.status_code == 200
    assert captured == {"model": "local-configured", "temperature": 0.65}


@pytest.mark.parametrize("reply", ["[ERROR] local endpoint unavailable", "[API ERROR 404] model missing"])
def test_chat_converts_local_provider_error_markers_to_http_failure(client, monkeypatch, reply):
    persisted = []
    monkeypatch.setattr(server.Coder, "generate", lambda self, *args, **kwargs: reply)
    monkeypatch.setattr(server, "_save_session_to_db", lambda session_id, history: persisted.append(history))

    response = client.post("/api/chat", json={"prompt": "hello", "model": "local-model"})

    assert response.status_code == 502
    assert response.json()["detail"] == "Local model request failed"
    assert persisted == []


def test_chat_model_endpoint_rejects_unspecified_bind_address(monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setenv("ZCODER_BASE_URL", "http://0.0.0.0:11434")

    with pytest.raises(HTTPException, match="loopback"):
        server._local_model_endpoint("/models")


def test_model_download_enforces_size_limit_and_cleans_partial_file(client, monkeypatch, tmp_path):
    class FakeResponse:
        headers = {"Content-Length": "8"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size):
            if not hasattr(self, "sent"):
                self.sent = True
                return b"12345678"
            return b""

    monkeypatch.setattr(outbound_security, "validate_external_http_url", lambda _url: None)
    monkeypatch.setattr(outbound_security, "safe_external_urlopen", lambda *_args, **_kwargs: FakeResponse())
    monkeypatch.setattr(server, "load_config", lambda _path: {"models_dir": str(tmp_path)})
    monkeypatch.setattr(server, "MAX_MODEL_DOWNLOAD_BYTES", 4)

    response = client.post("/api/models/download", json={"url": "https://models.example/model.gguf"})

    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_model_download_saves_complete_file_atomically(client, monkeypatch, tmp_path):
    class FakeResponse:
        headers = {"Content-Length": "8"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size):
            if not hasattr(self, "sent"):
                self.sent = True
                return b"12345678"
            return b""

    monkeypatch.setattr(outbound_security, "validate_external_http_url", lambda _url: None)
    monkeypatch.setattr(outbound_security, "safe_external_urlopen", lambda *_args, **_kwargs: FakeResponse())
    monkeypatch.setattr(server, "load_config", lambda _path: {"models_dir": str(tmp_path)})

    response = client.post(
        "/api/models/download", json={"url": "https://models.example/model.gguf?download=1"}
    )

    assert response.status_code == 200
    assert "path" not in response.json()
    assert (tmp_path / "model.gguf").read_bytes() == b"12345678"
    assert [path.name for path in tmp_path.iterdir()] == ["model.gguf"]


def test_model_download_returns_client_error_for_private_destination(client, monkeypatch):
    monkeypatch.setattr(
        outbound_security,
        "validate_external_http_url",
        lambda _url: (_ for _ in ()).throw(ValueError("private destination")),
    )

    response = client.post("/api/models/download", json={"url": "http://127.0.0.1/model.gguf"})

    assert response.status_code == 400
    assert "private destination" not in response.text


@pytest.mark.parametrize(
    "filename", ["../outside.gguf", r"..\outside.gguf", "/etc/passwd", "..%2foutside.gguf"]
)
def test_model_download_rejects_path_traversal_filename(client, monkeypatch, filename):
    opened = []
    monkeypatch.setattr(outbound_security, "validate_external_http_url", lambda _url: None)
    monkeypatch.setattr(
        outbound_security, "safe_external_urlopen", lambda *args, **kwargs: opened.append(args)
    )

    response = client.post(
        "/api/models/download",
        json={"url": "https://models.example/model.gguf", "filename": filename},
    )

    assert response.status_code == 400
    assert opened == []


@pytest.mark.parametrize("path", ["%2e%2e%2foutside.gguf", "%2e%2e%5coutside.gguf"])
def test_model_download_rejects_encoded_path_traversal_from_url(client, monkeypatch, path):
    opened = []
    monkeypatch.setattr(outbound_security, "validate_external_http_url", lambda _url: None)
    monkeypatch.setattr(
        outbound_security, "safe_external_urlopen", lambda *args, **kwargs: opened.append(args)
    )

    response = client.post("/api/models/download", json={"url": f"https://models.example/{path}"})

    assert response.status_code == 400
    assert opened == []


@pytest.mark.parametrize(
    ("authorization", "configured_key", "expected_status"),
    [
        (None, "test-web-api-key", 401),
        ("Bearer wrong-key", "test-web-api-key", 401),
        ("Bearer test-web-api-key", None, 503),
    ],
)
def test_model_download_requires_auth_before_side_effects(
    client, monkeypatch, tmp_path, authorization, configured_key, expected_status
):
    if configured_key is None:
        monkeypatch.delenv("ZCODER_WEB_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ZCODER_WEB_API_KEY", configured_key)
    client.headers.pop("authorization", None)
    if authorization is not None:
        client.headers["Authorization"] = authorization

    calls = []
    models_dir = tmp_path / "models"

    def load_config(_path):
        calls.append("config")
        return {"models_dir": str(models_dir)}

    def validate_url(_url):
        calls.append("validate")

    def open_url(*_args, **_kwargs):
        calls.append("network")
        raise AssertionError("Unauthorized request must not access network")

    monkeypatch.setattr(server, "load_config", load_config)
    monkeypatch.setattr(outbound_security, "validate_external_http_url", validate_url)
    monkeypatch.setattr(outbound_security, "safe_external_urlopen", open_url)

    response = client.post("/api/models/download", json={"url": "https://models.example.test/model.gguf"})

    assert response.status_code == expected_status
    if expected_status == 401:
        assert response.headers["WWW-Authenticate"] == 'Bearer realm="zcoder"'
    assert calls == []
    assert not models_dir.exists()
