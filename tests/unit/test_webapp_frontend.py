"""Contracts between the static Web Console and its FastAPI adapter."""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND = Path(__file__).parents[2] / "webapp" / "frontend"
REPOSITORY_ROOT = FRONTEND.parents[1]


def test_frontend_element_ids_are_unique():
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', html)

    assert len(ids) == len(set(ids))


def test_dashboard_metric_links_point_to_real_sections():
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    links = [
        href
        for tag in re.findall(r"<a\b[^>]*>", html)
        if "small-box-footer" in tag
        for href in re.findall(r'href="(#[^"]+)"', tag)
    ]
    ids = set(re.findall(r'\bid="([^"]+)"', html))

    assert links
    assert all(link[1:] in ids for link in links)


def test_frontend_does_not_persist_bearer_token():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert 'localStorage.setItem("zcoder-web-api-key"' not in javascript
    assert 'localStorage.getItem("zcoder-web-api-key")' not in javascript


def test_same_origin_action_preserves_bearer_key_and_ui_marks_key_required():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    handler = javascript.split('ui.clearApiBtn.addEventListener("click", async () => {', 1)[1].split(
        "});", 1
    )[0]

    assert "state.apiKey =" not in handler
    assert 'placeholder="Required for protected API operations"' in html


def test_queue_action_submits_the_selected_run_configuration():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")
    handler = javascript.split('ui.queueTaskBtn.addEventListener("click", async () => {', 1)[1].split(
        "});", 1
    )[0]

    for field in ("model", "temperature", "max_tokens", "system", "personality", "agent", "skill"):
        assert f"{field}: run.{field}" in handler
    assert "session_id" not in handler


def test_frontend_exposes_and_saves_max_tokens_run_setting():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")

    assert '"maxTokensInput"' in javascript
    assert "max_tokens: Number(ui.maxTokensInput.value)" in javascript
    assert "ui.maxTokensInput.value = config.max_tokens" in javascript
    assert 'id="maxTokensInput"' in html


def test_queue_poll_refreshes_tasks_and_runtime_metrics_only():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")
    poll = javascript.split("async function refreshTaskQueue() {", 1)[1].split("\n}", 1)[0]

    assert 'getJSON("/admin/tasks")' in poll
    assert 'getJSON("/admin/metrics")' in poll
    assert 'getJSON("/admin/providers")' not in poll
    assert 'getJSON("/admin/models/catalog")' not in poll
    assert 'getJSON("/admin/hardware")' not in poll


def test_frontend_uses_single_api_prefix_and_auth_for_streaming():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert 'getJSON("/api/model-sectors")' not in javascript
    assert 'getJSON("/model-sectors")' in javascript
    assert "headers.Authorization" in javascript
    assert "runStreaming" in javascript


def test_frontend_selects_a_local_model_when_saved_default_is_unavailable():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert "find((option) => option.value)" in javascript
    assert "ui.modelSelect.value = availableModel.value" in javascript


def test_frontend_wires_visible_controls():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")

    for control in (
        "saveApiBtn",
        "newSessionBtn",
        "themeToggle",
        "deleteSession",
        "saveConfigBtn",
        "downloadModelBtn",
        "refreshAdminBtn",
        "adminReport",
    ):
        assert control in javascript


def test_frontend_has_no_undeclared_bootstrap_runtime_dependency():
    javascript = (FRONTEND / "app.js").read_text(encoding="utf-8")

    assert "$('#connectionDialog')" not in javascript


def test_web_console_default_bind_supports_windows_host_on_wsl2():
    makefile = (REPOSITORY_ROOT / "Makefile").read_text(encoding="utf-8")

    assert "HOST          ?= 0.0.0.0" in makefile
