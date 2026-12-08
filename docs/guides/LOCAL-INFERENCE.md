# Local Inference Configuration

ZCoder's default prompt client sends chat-completion requests to a local
Ollama server (http://127.0.0.1:11434). The client requires a loopback HTTP endpoint and rejects
redirects.

## Run Ollama on the host

Models are stored in `/zdata/models/`. Ollama serves them on loopback:

```bash
ollama serve
```

Available models read from `/zdata/models/`:
- `zcoder-flash` (`zcoder-flash.gguf`)
- `zcoder-pro` (`zcoder-pro.gguf`)
- `zcoder-max` (`zcoder-max.gguf`)
- `zcoder-promax` (`zcoder-promax.gguf`)

For host-based ZCoder use, copy `.env.example` to `.env`, set
`ZCODER_CTX_SIZE` to a value supported by the machine, and run
`make ollama-setup`. This creates a ZCoder-specific Ollama alias with that
context size and updates `ZCODER_MODEL`; the source model remains unchanged.
The target also saves the base model as `ZCODER_DOCKER_MODEL`, so Docker keeps
using the unmodified model name in its separate Ollama store. The configured
source model must already exist in the host Ollama store.

## Run with Docker Compose

Docker Compose starts a dedicated `ollama` service and runs ZCoder
against it. Copy `.env.example` to `.env`, then confirm the configured
models exist in `/zdata/models/`:

```bash
cp -n .env.example .env
ls -lh /zdata/models/
docker compose config
docker compose run --build --rm zcoder -p "Reply with exactly LOCAL_OK"
docker compose logs -f ollama
```

If `.env` already exists, keep it and update only the required model settings.

The default settings are:

- `ZCODER_MODELS_DIR=/zdata/models`
- `ZCODER_MODEL=zcoder-pro`
- `ZCODER_BASE_URL=http://127.0.0.1:11434/v1`
- `OLLAMA_BASE_URL=http://127.0.0.1:11434`
- `ZCODER_PROVIDER=ollama`
- `ZCODER_CTX_SIZE=32768`

## Configure ZCoder when running from source

```bash
make run ARGS='-p "Review the supplied source code"'
```

Local `make run`, `make start`, `make api`, and `make start-api` load settings
from `.env` without evaluating it as shell code. The Web Console binds to
`0.0.0.0` by default for Windows 11 access to Ubuntu under WSL2. The API server
can use `127.0.0.1` for local-only access, for example:

```bash
make HOST=127.0.0.1 PORT=8420 start
make API_HOST=127.0.0.1 API_PORT=8088 start-api
```

Keep `ZCODER_WEB_API_KEY` set; when opening by WSL guest IP, allow that exact
IP through `ZCODER_WEB_ALLOWED_HOSTS`.

The model identifier is a local request label. The weights come from the GGUF
loaded by the server. `ZCODER_BASE_URL` may omit `/v1`; the CLI adds it for
the chat-completions path.

## Verification

```bash
# ตรวจสอบ Ollama (port 11434)
curl --fail http://127.0.0.1:11434/api/version
# รัน ZCoder test prompt
zcoder -p "Reply with exactly LOCAL_OK"
```

For Docker, run the CLI smoke test above; the inference endpoint is intentionally
not exposed on the host, so a host-side `curl` to port 11434 from outside the container
is not expected to work unless port-mapped.

Do not bind the model server to a public interface unless a separately
reviewed authentication and network policy protects it. Local inference uses
the machine's compute, memory, and storage resources.

## Routing scope

The default `-p`, `-f`, interactive, and route flows use the local model
gateway. Some specialized legacy operations are still being migrated; they
must be converted or disabled before describing every ZCoder feature as
local-only.
