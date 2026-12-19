# zcoder web console

A browser UI for the ZCoder CLI. It does not replace the CLI or
duplicate its logic — `webapp/backend/server.py` imports and calls the
same `Coder` class, `personalities.py`, `skills.py`, `config.py`, and
`health.py` that `main.py` already uses, and just exposes them over HTTP.

```
webapp/
├── backend/
│   └── server.py       # FastAPI app — thin adapter over the CLI core
├── frontend/
│   ├── index.html       # AdminLTE 4.10.4 / Bootstrap 5 console (no build step needed)
│   ├── style.css
│   └── app.js
└── requirements-web.txt # fastapi + uvicorn, additive to ../requirements.txt
```

The frontend uses the AdminLTE 4.10.4 CDN build (Bootstrap 5.3.9) and Bootstrap
Icons 1.13.2. Form inputs use the upstream `form-label`, `form-control`,
`form-select`, `form-range`, validation and helper-text patterns, with the
ZCoder dark/light palette layered on top. The pinned frontend assets are listed
in `webapp/frontend/index.html`. The upstream references are the [AdminLTE
repository](https://github.com/ColorlibHQ/AdminLTE), its [v3 to v4 migration
guide](https://adminlte.io/themes/v4/docs/migration.html), and the [form
elements page](https://adminlte.io/themes/v4/forms/elements.html).

## Quick start

From the project root:

```bash
make build      # create .web-venv/ and install the web extras
# Set ZCODER_WEB_API_KEY from a protected secret source before starting
make start      # launch in the background, http://127.0.0.1:8420 from Windows
make status     # check whether it's up
make logs       # tail logs/web.log
make stop
make restart
make update     # refresh dependencies (and git pull, if this is a git checkout)
make upgrade    # update + restart a running server + health-check
```

The default bind address is `0.0.0.0` so Windows 11 can reach the Web Console
running in Ubuntu on WSL2. Open `http://127.0.0.1:8420` from Windows. Protected
and state-changing operations still require `ZCODER_WEB_API_KEY`; keep that key
configured. The app trusts only `localhost` and `127.0.0.1` by default. If you
connect by WSL guest IP, allow that exact Host name as described below.

Protected and state-changing API operations require `ZCODER_WEB_API_KEY`; when
it is unset, those operations fail closed. Enter the same bearer key in the UI.
Only local Host headers are trusted by default; access from other hosts
requires an authenticated reverse proxy and an explicit
`ZCODER_WEB_ALLOWED_HOSTS` list. Same-origin requests need no CORS permissions.
To use a separately hosted development frontend, set an explicit
`ZCODER_WEB_CORS_ORIGINS` allowlist, such as `http://localhost:5173`. Do not
expose the backend directly to the internet.

## Without the Makefile

```bash
pip install -r requirements.txt -r webapp/requirements-web.txt
uvicorn webapp.backend.server:app --app-dir . --host 0.0.0.0 --port 8420
```

Use `0.0.0.0` when Windows 11 needs to reach the server running in Ubuntu on
WSL2. Keep `ZCODER_WEB_API_KEY` configured and do not expose the backend to a
public network. Use `127.0.0.1` only when the console is intended to be
reachable from Ubuntu itself.

## API surface

| Method & path | Feature |
|---|---|
| `GET /api/version`, `GET /api/health` | Runtime version and health report |
| `GET /api/models`, `GET /api/model-sectors` | Enabled local models and model-server status (Bearer auth required) |
| `POST /api/model-sectors/:name/control` | Start, stop, restart, or health-check a configured model server (Bearer auth required) |
| `POST /api/chat`, `POST /api/chat/stream` | Local model chat, optional SSE streaming, agent/skill/personality configuration |
| `GET /api/agents`, `/api/skills`, `/api/personalities` | Available runtime capabilities |
| `GET/POST /api/config` | Read or update the local model, temperature, and maximum response token configuration (Bearer auth required) |
| `GET /api/sessions`, `GET/DELETE /api/sessions/:id` | List, reopen, and delete chat sessions (Bearer auth required) |
| `POST /api/models/download` | Download a public model artifact up to 100 GiB to the configured models directory (Bearer auth required) |
| `/api/admin/metrics`, `/providers`, `/models/catalog`, `/tasks`, `/hardware` | Administrative runtime reports (Bearer auth required); task/worker counts come from the durable local queue |
| `GET /api/admin/report` | Consolidated detailed operations report — version, health, metrics, providers, model catalog, hardware, sessions, and runtime configuration in one authenticated call |
| `GET /api/v2/admin/report` | Same consolidated report, tagged with `api_version: "v2"` |
| `POST /api/admin/tasks`, `GET /api/admin/tasks/:id` | Queue and inspect a local prompt task |
| `POST /api/admin/tasks/:id/cancel`, `/retry`, `DELETE /api/admin/tasks/:id` | Cancel queued work, retry failed work, or delete terminal history |

Chat sessions are persisted in the SQLite file selected by `ZCODER_SESSION_DB`
(default: `data/sessions.db`) and indexed newest-first, up to the 200 most
recent sessions returned to the console. Session listing and reads are
available only with the configured `ZCODER_WEB_API_KEY`.

The API key entered in the browser is held in JavaScript memory for the current
tab and is attached to requests. It is cleared when the page is reloaded or the
tab is closed. Only the API base URL and theme preference are stored in browser
local storage. `POST /api/config` persists the selected local model, temperature,
and maximum response token limit in the operator's `~/.zcoder-config.json`; it does not accept or
persist provider credentials through this console. `GET /api/config` omits
credentials.

For a separately hosted frontend, configure the exact origin in
`ZCODER_WEB_CORS_ORIGINS`; preflight permits `Content-Type` and `Authorization`
only for those configured origins. CORS does not authenticate users.

## Reports dashboard

The **Reports** page (sidebar → Reports) is the detailed operations dashboard. It
fetches one consolidated endpoint, `GET /api/admin/report`, and renders:

- Key metrics: task count, stored sessions, configured local models, uptime,
  available agent roles, and skills.
- System status: runtime version, API health, database health, and job-queue
  availability.
- Hardware & resources: CPU cores, RAM total/available, and the loopback model
  endpoint (credentials redacted).
- Providers: the configured local Ollama provider with cost class and policy
  mode.
- Model catalog: each configured model with quantization, context length, and
  enabled/disabled lifecycle status.
- Sessions: count and the latest session id/preview.
- Runtime configuration: the persisted model, temperature, and max tokens.

The page refreshes on connect and can be refreshed on demand with the **Refresh
reports** button. It requires the configured `ZCODER_WEB_API_KEY` bearer token,
and the data is computed from live runtime state — no hardcoded placeholder
values.

Queued prompts and the selected model, agent, skill, personality, and system
instructions are stored in `~/.zcoder/web_tasks.db` by default (override with
`ZCODER_WEB_TASK_DB`). The database is owner-only, the queue retains at most
500 records, and terminal history remains until explicitly deleted. A local
worker calls the configured loopback model; it does not execute shell commands
or modify repository files. Cancellation applies only before execution starts.
The console refreshes task state every three seconds. Model downloads are
explicit button actions, reject private-network destinations and redirects to
them, enforce the 100 GiB limit, and remove incomplete files after failure.

Inference requests go only to a validated loopback Ollama endpoint. The model
download endpoint is a separate, explicit operator action and does not enable
hosted inference or fallback.

## WSL2 smoke test

Ubuntu users can run `make build PYTHON=/usr/bin/python3` to use the system
Python instead of a separate activated virtual environment. For Windows 11
access to Ubuntu 26.04 under WSL2, start the console with
`make start HOST=0.0.0.0 PORT=8420`, then open `http://127.0.0.1:8420` in the
Windows browser. Prefer the explicit IPv4 address when `localhost` resolves to
an unreachable IPv6 loopback path. If using the WSL guest IP directly, add that
exact IP to `ZCODER_WEB_ALLOWED_HOSTS`; the default trusted hosts remain
`localhost` and `127.0.0.1`. Verify HTTP connectivity from Ubuntu:

```bash
curl -fsS http://127.0.0.1:8420/api/version
curl -fsS http://127.0.0.1:8420/api/health
```

For a live local-model acceptance test, ensure the configured loopback Ollama
model is available, connect the UI, select that model, enable **Streaming**,
and ask it to reply with `ZCODER_WSL2_OK`. A successful streamed response and
a follow-up answer in the same session confirm local model I/O and persisted
SQLite session history. The HTTP checks alone do not verify live model access.

## Web Console security boundary

This console exposes chat, session history, and local configuration operations.
It provides a single shared bearer key, not user accounts or tenant isolation.
For WSL2, binding to `0.0.0.0` allows the Windows host to reach the WSL guest;
keep the bearer key configured and use only the Windows host/WSL private path.
Never expose the backend directly to the internet or through a public tunnel.
Remote usage requires an independently authenticated TLS reverse proxy (for
example, Cloudflare Access) with strict upstream access control and an explicit
risk review.

Cross-origin browser access is disabled by default. Trusted HTTP Host names
are limited to `localhost` and `127.0.0.1` unless configured explicitly:

```bash
ZCODER_WEB_ALLOWED_HOSTS=localhost,127.0.0.1 \
ZCODER_WEB_CORS_ORIGINS=http://localhost:5173 \
make start HOST=127.0.0.1 PORT=8420
```

`ZCODER_WEB_ALLOWED_HOSTS` accepts exact comma-separated hostnames without
schemes, ports, or wildcards. `ZCODER_WEB_CORS_ORIGINS` accepts explicit HTTP(S)
origins for separate frontend development servers; no wildcard origin is
allowed. **Neither setting provides authentication.**

For direct WSL guest-IP access, resolve the current guest address and allow
that exact value (it may change after WSL restarts). The Web Console already
binds to `0.0.0.0` by default:

```bash
ZCODER_WSL_IP="$(hostname -I | awk '{print $1}')"
export ZCODER_WEB_ALLOWED_HOSTS="localhost,127.0.0.1,${ZCODER_WSL_IP}"
make start PORT=8420
```
