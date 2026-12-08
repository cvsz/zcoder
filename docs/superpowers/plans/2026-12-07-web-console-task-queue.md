# Web Console Durable Local Task Queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect a durable local prompt-task queue to the Web Console, execute tasks through the loopback model runtime, and expose truthful task state/actions in the UI.

**Architecture:** Reuse `SQLiteEngineeringStore` and `EngineeringWorker`, adding atomic task transitions and lease renewal. A Web Console queue module owns database safety, worker lifecycle, and task actions; FastAPI routes adapt it; vanilla JavaScript renders and controls it.

**Tech Stack:** Python 3.12+, FastAPI, SQLite, Pydantic, vanilla JavaScript, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-web-console-task-queue-design.md`

## Global Constraints

- Use local inference through the validated loopback `Coder` runtime only.
- Keep the tenant-scoped public `/api/v1/jobs` fail-closed and unchanged.
- Never report success for a `Coder.generate()` error marker.
- Store the queue database at `~/.zcoder/web_tasks.db` by default with mode `0600`; reject a symlink at the configured file path.
- Retain at most 500 task records; do not silently delete history. Delete only terminal tasks.
- Require the configured bearer key for protected operations; fail closed if it is unset.
- Preserve existing dirty work. The user explicitly requested a GPG-signed commit and push after implementation, review, and repository gates pass.

## Review Focus

- Two workers claiming at the lease boundary: test owner-matched renewal and stale worker non-persistence in Task 1.
- Cancellation racing with claim: test only `CREATED` tasks can atomically transition to `CANCELLED` in Task 1.
- Concurrent submissions at the 500-record cap: test capacity checks under `BEGIN IMMEDIATE` in Task 1.
- Symlink or permissive database path: test rejection and owner-only database file mode in Task 2.
- Missing, malformed, or error-shaped local model output: test generic failed task state and no success result in Task 3.

---

### Task 1: Atomic SQLite task transitions and worker lease heartbeat

**Files:**
- Modify: `src/zcoder/infrastructure/stores/sqlite_engineering.py`
- Modify: `src/zcoder/services/engineering_worker.py`
- Test: `tests/integration/test_sqlite_engineering_store.py`
- Test: `tests/unit/test_engineering_worker.py`

**Interfaces:**
- Add SQLite-only store operations `create_task_with_limit(task, max_tasks) -> bool`, `renew_task_lease(task_id, claimed_by, lease_seconds) -> bool`, `cancel_queued_task(task_id) -> bool`, `retry_failed_task(task_id) -> bool`, and `delete_terminal_task(task_id) -> bool`.
- `EngineeringWorker` renews a claimed task lease while its handler is running when the store supplies `renew_task_lease`; if ownership is lost, it records neither attempt completion nor task result.

- [x] Add real SQLite tests for capacity, lease owner matching, cancellation/retry state rules, and terminal-only deletion including attempts/checkpoints.
- [x] Run those tests and confirm they fail because the operations are absent.
- [x] Add the store operations with short `BEGIN IMMEDIATE` transactions; capacity is checked in the same transaction as insert.
- [x] Add worker heartbeat coverage with a handler that outlives the original short lease and a competing worker that must not claim the task.
- [x] Implement optional lease heartbeat and atomic generation-fenced task finalization in `EngineeringWorker`, stopping writes if renewal reports lost ownership.
- [x] Run `python3 -m pytest -q tests/integration/test_sqlite_engineering_store.py tests/unit/test_engineering_worker.py`.

### Task 2: Secure Web Console queue module

**Files:**
- Create: `webapp/backend/task_queue.py`
- Test: `tests/unit/test_webapp_task_queue.py`

**Interfaces:**
- `WebTaskQueue(db_path: Path | str | None)` selects `ZCODER_WEB_TASK_DB` or `~/.zcoder/web_tasks.db` when no path is provided.
- Public methods: `start(handler)`, `close()`, `submit(prompt, model, temperature, max_tokens)`, `list()`, `get(task_id)`, `cancel(task_id)`, `retry(task_id)`, `delete(task_id)`, and `counts()`.

- [x] Add tests that prove real SQLite persistence across queue re-instantiation, worker completion/failure, capacity rejection, status transitions, and no credentials in task metadata.
- [x] Add path tests for symlink rejection and mode `0600`.
- [x] Implement worker lifecycle with a unique worker ID and the Task 1 lease heartbeat; startup recovery uses FastAPI lifespan.
- [x] Store only prompt text and safe runtime fields; expose results/errors as distinct metadata keys and retain terminal records until explicit delete.
- [x] Run `python3 -m pytest -q tests/unit/test_webapp_task_queue.py`.

### Task 3: Authenticated task routes and truthful reports

**Files:**
- Modify: `webapp/backend/server.py`
- Modify: `tests/unit/test_webapp_features.py`
- Modify: `tests/e2e/test_webapp_server.py`

**Interfaces:**
- Add `POST /api/admin/tasks` (202), `GET /api/admin/tasks`, `GET /api/admin/tasks/{task_id}`, `POST /api/admin/tasks/{task_id}/cancel`, `POST /api/admin/tasks/{task_id}/retry`, and `DELETE /api/admin/tasks/{task_id}`.
- Add a lazy queue factory using `ZCODER_WEB_TASK_DB` or `~/.zcoder/web_tasks.db`; protect task routes with `_require_auth`.
- The task handler uses only `Coder(api_key=None, ...)` and validated loopback configuration. Failure markers produce `FAILED` with a generic stored reason; they never produce `SUCCEEDED`.
- `/api/admin/tasks`, `/api/v2/admin/tasks`, and task-related `/api/admin/metrics` fields are read from this queue.

- [x] Add endpoint tests for auth, 202 enqueue, bounded listing/detail, cancel/retry/delete transitions, queue-full response, and invalid max_tokens.
- [x] Add a test proving local `Coder.generate()` error markers persist `FAILED` and never return a success-shaped task.
- [x] Add validated request models, runtime creation, route handlers, and store-backed admin metrics.
- [x] Run endpoint tests and the focused chat validation regression test.

### Task 4: Queue controls, rendering, docs, and end-to-end verification

**Files:**
- Modify: `webapp/frontend/index.html`
- Modify: `webapp/frontend/app.js`
- Modify: `webapp/frontend/style.css`
- Modify: `tests/unit/test_webapp_frontend.py`
- Modify: `webapp/README.md`
- Modify: `README.md`

**Interfaces:**
- Add **Queue task** beside synchronous **Run task**. Render task status, prompt preview, model, result, and available actions (cancel queued, retry failed, delete terminal) from authenticated `/api/tasks` routes.
- Render all server-provided task text with `textContent`; keep API keys in memory and use current bearer header helper. Routes use `/api/admin/tasks`.

- [x] Add frontend contract tests for unique element IDs, queue button/handlers, route paths, bearer headers, action visibility, and safe text rendering.
- [x] Implement enqueue, refresh, detail rendering, and valid state actions without changing synchronous chat semantics.
- [x] Document queue database location, auth behavior, retention, restart/lease recovery, and that tasks return local model responses without executing commands or editing files.
- [x] Run focused tests, Ruff, Black, JavaScript syntax, and `git diff --check`.
- [x] Run Chromium DOM smoke and isolated loopback model task; verify successful completion and persisted terminal result after process restart.
- [x] Inspect the final diff and confirm no credentials or task prompt data were added to repository fixtures.
