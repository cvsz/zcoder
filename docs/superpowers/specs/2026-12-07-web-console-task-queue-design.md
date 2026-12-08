# Web Console Durable Local Task Queue

## Intent

Close the remaining Web Console gap: queued work must be persisted, executed by
a real local runtime, observable in the UI, and reflected by operations
reports. The current `Run task` action is synchronous chat, while the admin
task report is disconnected.

## Goals

- Add an authenticated local task queue using the existing
  `SQLiteEngineeringStore` and `EngineeringWorker`.
- Execute queued prompts with the configured loopback `Coder` runtime. Persist
  successful output and a generic failure message with task state.
- Add submit, list, detail, cancel-queued, retry-failed, and delete-terminal
  operations with bounded request sizes and queue capacity.
- Add a queue control and task list/detail actions to the existing console.
- Report task and worker counts from live store/runtime state.
- Recover queued work after restart and reclaim expired worker leases.

## Non-goals and anti-goals

- Do not execute shell commands, edit repository files, or claim that a model
  response itself completed an engineering change.
- Do not connect the tenant-scoped public job API to this local queue.
- Do not add hosted inference, credentials to task records, tenant identity, or
  public network exposure.
- Do not report worker/task counts that were not measured.
- Do not claim cancellation of a task after local inference has started.

## Approaches

1. **Reuse the engineering store and worker (chosen).** Add a Web Console
   handler backed by `Coder.generate`, persist requests/results in a dedicated
   SQLite engineering database, and expose queue operations through the
   FastAPI adapter. This uses existing durable claim/fencing behavior and
   avoids inventing a second queue format.
2. **Use the legacy `JobStore`.** Rejected because the available runtime
   example is `FakeRuntime`, which would make production results untruthful.
3. **Connect only the read-only task report.** Rejected because it would leave
   the reported queue disconnected and provide no Web Console submission
   path.

## Design

- Store Web Console tasks in `~/.zcoder/web_tasks.db` by default; allow an
  explicit `ZCODER_WEB_TASK_DB` override for isolated deployments and tests.
- Set database files to owner-only mode (`0600`) and reject a symlink at the
  configured database path. Keep terminal task records until an authenticated
  delete request; cap total retained tasks at 500 and reject new submissions
  at capacity rather than deleting history silently.
- Start one polling `EngineeringWorker` per Web Console process with a unique
  worker ID. It claims
  persisted tasks, calls only the validated loopback model runtime, and writes
  the response into task metadata before marking success. Use a lease longer
  than a heartbeat interval and renew it while executing, so normal slow
  inference cannot be reclaimed by another process. If lease renewal fails,
  the stale worker must not persist a result. Expired leases are reclaimed
  after a process crash.
- Persist only the prompt, resolved model/runtime settings, result, and a
  generic failure reason. Never persist bearer keys or provider credentials.
- Cancel only tasks still in `CREATED`; retry only `FAILED`; delete only
  terminal tasks. Return conflict responses for invalid transitions.
- Protect all task operations, administrative reports, private session reads,
  and state-changing operations with the configured Web Console bearer key.
  Protected routes fail closed while the key is unset; trusted-host checks and
  the documented prohibition on public exposure remain required. The Web
  Console binds to `0.0.0.0` for the required Windows 11 to WSL2 access path;
  inference endpoints remain loopback-only. Keep public version and health
  probes unchanged.
- Add a distinct **Queue task** action beside synchronous chat. Render status,
  prompt preview, model, timestamps, and result through text nodes. Refresh
  queue state with the existing operations report polling.
- Report actual queue/database availability and local worker count. Keep
  worker count scoped to the current Web Console process, and keep unrelated
  provider health and unavailable subsystems `unknown`.

## Validation

- Unit/API tests cover persistence, worker success/failure, restart recovery,
  auth, invalid transitions, capacity, result safety, and truthful metrics.
- Frontend contract checks cover queue controls, endpoint use, auth headers,
  and safe task rendering.
- Browser smoke covers enqueue, completion rendering, retry/cancel visibility,
  and report refresh without requiring hosted inference.
- A live loopback local-model smoke checks one queued task and a persisted
  terminal result; it uses an isolated task database.
