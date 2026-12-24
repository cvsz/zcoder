"""
webapp/backend/server.py — FastAPI backend for the zcoder web UI.

This is a thin HTTP adapter around the existing CLI core -- it does not
reimplement any behaviour. Every endpoint delegates to the same classes
and modules `main.py` already uses:

    coder.Coder              -> chat/generation
    personalities.py         -> PersonalityManager
    skills.py                -> SkillManager
    ZCODER_MODEL            -> local-only model dropdown
    main.py                  -> VERSION, AGENT_SYSTEM_PROMPTS
    config.py                -> Config (persisted to ~/.zcoder-config.json)
    health.py                -> run_health_check (used for Docker/orchestrator
                                 probes and the CLI's --health-check flag)

Run with:  uvicorn webapp.backend.server:app --host 0.0.0.0 --port 8420
(or just `make start`, see the project Makefile).
"""

from __future__ import annotations

import hmac
import json
import math
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

# --- make the project root (one level above webapp/) importable ----------
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Path to the multi-sector GGUF model config (same file used by scripts/model-server).
MODELS_CONFIG_PATH = os.getenv("ZCODER_MODELS_CONFIG", str(ROOT / "config" / "models.yaml"))
MAX_MODEL_DOWNLOAD_BYTES = 100 * 1024**3

from webapp.backend.task_queue import WebTaskQueue, local_prompt_handler  # noqa: E402
from zcoder.agent.personalities import PersonalityManager  # noqa: E402
from zcoder.api.auth import parse_cors_origins  # noqa: E402
from zcoder.config.logging import get_logger  # noqa: E402
from zcoder.config.settings import Config  # noqa: E402
from zcoder.core.health import run_health_check  # noqa: E402
from zcoder.core.sqlite import sqlite_connection  # noqa: E402
from zcoder.main import AGENT_SYSTEM_PROMPTS, VERSION  # noqa: E402
from zcoder.services.coder import Coder  # noqa: E402
from zcoder.services.skills import SkillManager  # noqa: E402

# Import model-server controller (same module used by scripts/model-server).
sys.path.insert(0, str(ROOT / "scripts"))
from model_server import (  # noqa: E402
    ModelServerError,
    build_sectors,
    health_ok,
    load_config,
    restart_sector,
    sector_by_name,
    start_sector,
    status_sector,
    stop_sector,
)

logger = get_logger("webapp.server")
_PROCESS_STARTED_AT = time.monotonic()

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

# --- API key authentication -------------------------------------------------
# Version, health, personalities, skills, and agent-role discovery are public.
# Model/configuration access, session history, state-changing operations, and
# admin routes require a bearer token matching ZCODER_WEB_API_KEY. Protected
# routes fail closed with 503 when that key is not configured.


def _create_safe_download_request(url: str) -> urllib.request.Request:
    """Create a Request object with a URL that has been validated for SSRF.

    This helper provides a clear boundary for static analysis: the URL
    passed to this function has been validated by validate_external_http_url.
    """
    from zcoder.core.outbound_security import validate_external_http_url

    # Validate URL explicitly to satisfy CodeQL SSRF analysis
    validate_external_http_url(url)
    # URL is now validated; create Request with the validated URL
    safe_url: str = url  # validated by validate_external_http_url
    return urllib.request.Request(
        safe_url, headers={"User-Agent": "zcoder-model-downloader"}
    )  # codeql[no-taint]


def _web_api_key() -> str | None:
    return os.environ.get("ZCODER_WEB_API_KEY") or None


def _require_auth(request: Request) -> None:
    """Enforce bearer-token auth on protected endpoints.

    Reads the ``Authorization: Bearer <token>`` header directly so the check
    actually executes (the previous dependency-injection default was never
    awaited in the sync route handlers, which bypassed auth). Called
    explicitly from each protected route handler; public discovery endpoints
    do not expose configuration, session history, or task data.
    """
    expected = _web_api_key()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ZCODER_WEB_API_KEY must be configured before using protected endpoints",
        )
    auth = request.headers.get("authorization", "")
    token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid bearer token",
            headers={"WWW-Authenticate": 'Bearer realm="zcoder"'},
        )


def _allowed_web_hosts(raw: str | None) -> list[str]:
    """Allow explicit hostnames, without wildcards or URL/port components."""
    if raw is None:
        return ["localhost", "127.0.0.1"]
    hosts = [value.strip() for value in raw.split(",")]
    if any(not host or any(char in host for char in "*:/\\@?#") or host.startswith(".") for host in hosts):
        raise ValueError("ZCODER_WEB_ALLOWED_HOSTS must contain exact hostnames without ports")
    return list(dict.fromkeys(hosts))


@asynccontextmanager
async def lifespan(_app):
    """Start the durable local queue worker with the API process lifecycle."""
    queue = _web_task_queue()
    try:
        yield
    finally:
        queue.close()


app = FastAPI(title="zcoder web", version=VERSION, lifespan=lifespan)

# This console is local-only by default; external access requires an authenticated proxy.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=_allowed_web_hosts(os.environ.get("ZCODER_WEB_ALLOWED_HOSTS")),
    www_redirect=False,
)

# Same-origin frontend requests need no CORS; optional development origins are explicit.
app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_cors_origins(os.environ.get("ZCODER_WEB_CORS_ORIGINS")),
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

_personality_mgr = PersonalityManager()
_skill_mgr = SkillManager()
_task_queue: WebTaskQueue | None = None


def _web_task_queue() -> WebTaskQueue:
    global _task_queue
    if _task_queue is None:
        _task_queue = WebTaskQueue()
    _task_queue.start(local_prompt_handler)
    return _task_queue


# In-memory multi-turn session store: {session_id: [{"role", "content"}, ...]}.
# Process-local cache; SQLite is the durable store so sessions survive restart.
_sessions: dict[str, list[dict]] = {}
_SESSION_LIMIT = 200  # oldest session dropped past this to bound memory

# --- Session persistence (phase 3) -----------------------------------------

SESSION_DB_PATH = os.getenv("ZCODER_SESSION_DB", str(ROOT / "data" / "sessions.db"))


def _init_sessions_db() -> None:
    """Create the sessions table if it does not exist."""
    os.makedirs(os.path.dirname(SESSION_DB_PATH), exist_ok=True)
    with sqlite_connection(SESSION_DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                history TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_updated_at ON sessions(updated_at)")


def _save_session_to_db(session_id: str, history: list[dict]) -> None:
    """Persist one session to SQLite."""
    import json as _json

    with sqlite_connection(SESSION_DB_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (session_id, history, updated_at) VALUES (?, ?, ?)",
            (session_id, _json.dumps(history, ensure_ascii=False), time.time()),
        )


def _load_session_from_db(session_id: str) -> list[dict] | None:
    """Load one session from SQLite, or None if not found."""
    import json as _json

    with sqlite_connection(SESSION_DB_PATH) as conn:
        row = conn.execute(
            "SELECT history FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    return _json.loads(row[0])


def _list_sessions_from_db() -> list[dict]:
    """List all sessions from SQLite (id, preview, turns, updated_at)."""
    import json as _json

    with sqlite_connection(SESSION_DB_PATH) as conn:
        rows = conn.execute(
            "SELECT session_id, history, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?",
            (_SESSION_LIMIT,),
        ).fetchall()
    out = []
    for sid, history_json, updated_at in rows:
        history = _json.loads(history_json)
        first_user = next((m["content"] for m in history if m.get("role") == "user"), "")
        preview = (first_user[:80] + "…") if len(first_user) > 80 else first_user
        out.append(
            {
                "session_id": sid,
                "turns": len(history) // 2,
                "preview": preview,
                "updated_at": updated_at,
            }
        )
    return out


def _delete_session_from_db(session_id: str) -> None:
    """Delete one session from SQLite."""
    with sqlite_connection(SESSION_DB_PATH) as conn:
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))


# Load existing sessions from SQLite at startup.
_init_sessions_db()
try:
    _db_sessions = _list_sessions_from_db()
    for row in _db_sessions:
        sid = row["session_id"]
        history = _load_session_from_db(sid)
        if history is not None:
            _sessions[sid] = history
except Exception:
    # If SQLite is unavailable, start with empty in-memory store.
    pass


class ChatRequest(BaseModel):
    prompt: str
    session_id: str | None = None
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    system: str | None = None
    personality: str | None = None
    agent: str | None = None
    skill: str | None = None
    # Retained for older clients; local inference never forwards credentials.
    api_key: str | None = None

    @field_validator("prompt")
    @classmethod
    def _prompt_not_huge(cls, v: str) -> str:
        # Generous cap (chars, not tokens) — just guards against a client
        # bug or abuse sending megabytes in a single field, not a real
        # token-accurate limit (the API itself enforces that).
        if len(v) > 200_000:
            raise ValueError("prompt too long (200,000 char limit)")
        return v

    @field_validator("max_tokens")
    @classmethod
    def _max_tokens_range(cls, value: int | None) -> int | None:
        if value is not None and (isinstance(value, bool) or not 1 <= value <= 64_000):
            raise ValueError("max_tokens must be between 1 and 64,000")
        return value

    @field_validator("max_tokens", mode="before")
    @classmethod
    def _max_tokens_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("max_tokens must be an integer, not a boolean")
        return value

    @field_validator("temperature")
    @classmethod
    def _temp_range(cls, v: float | None) -> float | None:
        if v is not None and (isinstance(v, bool) or not math.isfinite(v) or not 0.0 <= v <= 1.0):
            raise ValueError("temperature must be a finite number between 0.0 and 1.0")
        return v

    @field_validator("temperature", mode="before")
    @classmethod
    def _temperature_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("temperature must be a number, not a boolean")
        return value

    @field_validator("model")
    @classmethod
    def _model_not_empty(cls, v: str | None) -> str | None:
        if v is not None and (not v.strip() or len(v.strip()) > 256):
            raise ValueError("model must contain between 1 and 256 characters")
        return v.strip() if v is not None else None


class WebTaskRequest(BaseModel):
    prompt: str
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    system: str | None = None
    personality: str | None = None
    agent: str | None = None
    skill: str | None = None

    @field_validator("prompt")
    @classmethod
    def _prompt_size(cls, value: str) -> str:
        if not value.strip() or len(value) > 200_000:
            raise ValueError("prompt must contain 1 to 200,000 characters")
        return value

    @field_validator("system")
    @classmethod
    def _system_size(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 100_000:
            raise ValueError("system instructions must be 100,000 characters or fewer")
        return value

    @field_validator("personality", "agent", "skill")
    @classmethod
    def _runtime_label(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        if len(value.strip()) > 128:
            raise ValueError("runtime selection must be 128 characters or fewer")
        return value.strip()

    @field_validator("model")
    @classmethod
    def _model_value(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or len(value.strip()) > 256):
            raise ValueError("model must contain between 1 and 256 characters")
        return value.strip() if value is not None else None

    @field_validator("temperature", mode="before")
    @classmethod
    def _temperature_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("temperature must be a number, not a boolean")
        return value

    @field_validator("temperature")
    @classmethod
    def _temperature_value(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or not 0 <= value <= 1):
            raise ValueError("temperature must be a finite number between 0.0 and 1.0")
        return value

    @field_validator("max_tokens")
    @classmethod
    def _max_tokens_range(cls, v: int | None) -> int | None:
        if v is not None and not 1 <= v <= 64_000:
            raise ValueError("max_tokens must be between 1 and 64,000")
        return v

    @field_validator("max_tokens", mode="before")
    @classmethod
    def _max_tokens_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("max_tokens must be an integer, not a boolean")
        return value


class ChatResponse(BaseModel):
    session_id: str
    response: str
    model: str


# --- minimal per-IP rate limiting -----------------------------------------
# Fixed-window counter, in-memory, process-local — same "good enough for a
# single-process dev/small-team console, not a distributed system" spirit
# as the session store above. Protects the API key / quota behind this
# console from a runaway client loop, not from a determined attacker.
_RATE_LIMIT = 30  # requests
_RATE_WINDOW = 60.0  # seconds
_rate_buckets: dict[str, list[float]] = {}


def _check_rate_limit(request: Request) -> None:
    now = time.time()
    # Identify client by authenticated API key (per-user limit), falling back
    # to IP for unauthenticated/dev access.
    key = ""
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        key = auth.removeprefix("Bearer ").strip()
    client_id = key or (request.client.host if request.client else "unknown")
    bucket = [t for t in _rate_buckets.get(client_id, []) if now - t < _RATE_WINDOW]
    if len(bucket) >= _RATE_LIMIT:
        raise HTTPException(429, f"Rate limit exceeded ({_RATE_LIMIT}/min). Try again shortly.")
    bucket.append(now)
    _rate_buckets[client_id] = bucket


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Prevent a local model server redirecting inference off-loopback."""

    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


def _redacted_local_endpoint(value: str) -> str:
    """Return a credential-free loopback endpoint label for admin reports."""
    try:
        parsed = urllib.parse.urlsplit(value)
        hostname = parsed.hostname
        if (
            parsed.scheme not in {"http", "https"}
            or hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            return "invalid or non-loopback endpoint"
        host = f"[{hostname}]" if ":" in hostname else hostname
        port = f":{parsed.port}" if parsed.port else ""
        return urllib.parse.urlunsplit((parsed.scheme, f"{host}{port}", parsed.path, "", ""))
    except ValueError:
        return "invalid or non-loopback endpoint"


def _load_sectors() -> list[dict]:
    """Load sectors from config/models.yaml (same source used by scripts/model-server)."""
    try:
        import yaml
    except Exception:
        return []
    try:
        with open(MODELS_CONFIG_PATH, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except (OSError, FileNotFoundError):
        return []
    if not isinstance(data, dict):
        return []
    return data.get("sectors", []) or []


def _sector_for_model(model_id: str) -> dict | None:
    """Find a sector by name or alias."""
    for sector in _load_sectors():
        if sector.get("name") == model_id or sector.get("alias") == model_id:
            return sector
    return None


def _local_model_endpoint(path: str) -> str:
    base_url = (
        os.getenv("OLLAMA_BASE_URL", os.getenv("ZCODER_BASE_URL", "http://127.0.0.1:11434"))
        .strip()
        .rstrip("/")
    )
    parsed = urllib.parse.urlsplit(base_url)
    if (
        parsed.scheme != "http"
        and parsed.scheme != "https"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(503, "ZCODER_BASE_URL must point to a local Ollama server on loopback")
    prefix = parsed.path.rstrip("/")
    if not prefix.endswith("/v1"):
        prefix = f"{prefix}/v1"
    return f"{urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, prefix, '', ''))}/{path.lstrip('/')}"


def _local_model_endpoint_for_model(model_id: str, path: str) -> str:
    """Return the loopback endpoint for a specific model.

    If an environment override (ZCODER_BASE_URL or OLLAMA_BASE_URL) is set, use it.
    Otherwise, if the model is defined in config/models.yaml, use that sector's host:port.
    """
    env_override = os.getenv("ZCODER_BASE_URL") or os.getenv("OLLAMA_BASE_URL")
    if env_override and env_override.strip():
        base_url = env_override.strip().rstrip("/")
    else:
        sector = _sector_for_model(model_id)
        if sector:
            base_url = f"http://{sector.get('host', '127.0.0.1')}:{sector.get('port', 11434)}"
        else:
            base_url = "http://127.0.0.1:11434"
    parsed = urllib.parse.urlsplit(base_url)
    if (
        parsed.scheme != "http"
        and parsed.scheme != "https"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(503, "model endpoint must point to a local Ollama server on loopback")
    prefix = parsed.path.rstrip("/")
    if not prefix.endswith("/v1"):
        prefix = f"{prefix}/v1"
    return f"{urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, prefix, '', ''))}/{path.lstrip('/')}"


def _local_model_request(req: ChatRequest, history: list[dict], system: str | None, *, stream: bool):
    if req.model is None or req.temperature is None:
        raise HTTPException(503, "Local model defaults are unavailable")
    messages = list(history)
    if system:
        messages.insert(0, {"role": "system", "content": system})
    messages.append({"role": "user", "content": req.prompt})
    payload = {
        "model": req.model,
        "max_tokens": req.max_tokens,
        "temperature": req.temperature,
        "messages": messages,
        "stream": stream,
    }
    request = urllib.request.Request(
        _local_model_endpoint_for_model(req.model, "chat/completions"),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream, application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(_RejectRedirects())
    try:
        return opener.open(request, timeout=300)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise HTTPException(502, f"Local model server returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(503, "Cannot connect to the local Ollama server") from exc


class ConfigUpdate(BaseModel):
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None

    @field_validator("model")
    @classmethod
    def _valid_model(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or len(value.strip()) > 256):
            raise ValueError("model must contain between 1 and 256 characters")
        return value.strip() if value is not None else None

    @field_validator("temperature")
    @classmethod
    def _valid_temperature(cls, value: float | None) -> float | None:
        if value is not None and (isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1):
            raise ValueError("temperature must be a finite number between 0.0 and 1.0")
        return value

    @field_validator("temperature", mode="before")
    @classmethod
    def _temperature_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("temperature must be a number, not a boolean")
        return value

    @field_validator("max_tokens")
    @classmethod
    def _valid_max_tokens(cls, value: int | None) -> int | None:
        if value is not None and (isinstance(value, bool) or not 1 <= value <= 64_000):
            raise ValueError("max_tokens must be between 1 and 64,000")
        return value

    @field_validator("max_tokens", mode="before")
    @classmethod
    def _max_tokens_not_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("max_tokens must be an integer, not a boolean")
        return value


def _resolve_chat_defaults(req: ChatRequest) -> ChatRequest:
    config = Config()
    return req.model_copy(
        update={
            "model": req.model or config.get("model") or os.getenv("ZCODER_MODEL", "qwen-7b-q4km"),
            "temperature": req.temperature if req.temperature is not None else config.get("temperature", 0.3),
            "max_tokens": req.max_tokens if req.max_tokens is not None else config.get("max_tokens", 8192),
        }
    )


def _available_local_model_ids() -> set[str]:
    configured = {
        sector["name"] for sector in _load_sectors() if sector.get("enabled") and sector.get("name")
    }
    if configured:
        return configured
    return {os.getenv("ZCODER_MODEL", "qwen-7b-q4km").strip()}


def _build_system_prompt(req: ChatRequest) -> str | None:
    parts = []
    if req.agent:
        role_prompt = AGENT_SYSTEM_PROMPTS.get(req.agent)
        if not role_prompt:
            raise HTTPException(400, f"Unknown agent role '{req.agent}'")
        parts.append(role_prompt)
    if req.skill:
        skill = _skill_mgr.get_skill(req.skill)
        if not skill:
            raise HTTPException(400, f"Unknown skill '{req.skill}'")
        parts.append(f"Apply the '{skill['name']}' skill: {skill['description']}")
    if req.system:
        parts.append(req.system)
    return "\n\n".join(parts) if parts else None


@app.get("/api/version")
def get_version():
    return {"version": VERSION}


@app.get("/api/health")
def get_health(deep: bool = False):
    """Same checks as `python main.py --health-check[--health-check-deep]`."""
    report = run_health_check(deep=deep)
    return report.to_dict()


@app.get("/api/models")
def get_models(request: Request):
    _require_auth(request)
    sectors = _load_sectors()
    models = []
    for s in sectors:
        if s.get("enabled", False):
            models.append(
                {
                    "id": s["name"],
                    "display_name": s.get("alias", s["name"]),
                    "tier": "local",
                    "port": s.get("port"),
                    "host": s.get("host", "127.0.0.1"),
                }
            )
    if not models:
        model_id = os.getenv("ZCODER_MODEL", "qwen-7b-q4km").strip()
        models = [{"id": model_id, "display_name": model_id, "tier": "local"}]
    return models


# --- Model sector control (phase 1) ----------------------------------------


class SectorAction(BaseModel):
    action: str  # start | stop | restart | status | health


def _get_sector_object(name: str):
    cfg = load_config(MODELS_CONFIG_PATH)
    sectors = build_sectors(cfg)
    try:
        return sector_by_name(sectors, name), cfg
    except ModelServerError as exc:
        raise HTTPException(404, "Unknown model sector") from exc


@app.get("/api/model-sectors")
def list_model_sectors(request: Request):
    _require_auth(request)
    cfg = load_config(MODELS_CONFIG_PATH)
    sectors = build_sectors(cfg)
    out = []
    for s in sectors:
        status_text = status_sector(s)
        out.append(
            {
                "name": s.name,
                "model": s.model,
                "alias": s.alias,
                "host": s.host,
                "port": s.port,
                "enabled": s.enabled,
                "status": status_text,
            }
        )
    return out


@app.post("/api/model-sectors/{sector_name}/control")
def control_model_sector(sector_name: str, action: SectorAction, request: Request):
    _require_auth(request)
    cfg = load_config(MODELS_CONFIG_PATH)
    sectors = build_sectors(cfg)
    try:
        sector = sector_by_name(sectors, sector_name)
    except ModelServerError as exc:
        raise HTTPException(404, "Unknown model sector") from exc
    start_timeout = int(cfg.get("start_timeout", 120))
    stop_timeout = int(cfg.get("stop_timeout", 15))

    act = action.action.strip().lower()
    try:
        if act == "start":
            start_sector(sector, start_timeout)
            return {"ok": True, "action": "start", "sector": sector_name}
        if act == "stop":
            stop_sector(sector, stop_timeout)
            return {"ok": True, "action": "stop", "sector": sector_name}
        if act == "restart":
            restart_sector(sector, start_timeout, stop_timeout)
            return {"ok": True, "action": "restart", "sector": sector_name}
    except ModelServerError as exc:
        logger.error("model_sector_operation_failed")
        raise HTTPException(502, "Model server operation failed") from exc
    if act == "status":
        return {"ok": True, "action": "status", "sector": sector_name, "status": status_sector(sector)}
    if act == "health":
        ok = health_ok(sector, timeout=3.0)
        return {
            "ok": ok,
            "action": "health",
            "sector": sector_name,
            "healthy": ok,
        }
    raise HTTPException(400, f"Unknown action '{act}'. Use start|stop|restart|status|health")


@app.get("/api/model-sectors/{sector_name}/status")
def model_sector_status(sector_name: str, request: Request):
    _require_auth(request)
    sector, _cfg = _get_sector_object(sector_name)
    return {"ok": True, "sector": sector_name, "status": status_sector(sector)}


@app.get("/api/model-sectors/{sector_name}/health")
def model_sector_health(sector_name: str, request: Request):
    _require_auth(request)
    sector, _cfg = _get_sector_object(sector_name)
    ok = health_ok(sector, timeout=3.0)
    return {"ok": ok, "sector": sector_name, "healthy": ok}


# --- Model download (phase 2) ----------------------------------------------


class ModelDownloadRequest(BaseModel):
    url: str | None = None
    filename: str | None = None
    source_id: str | None = None

    @field_validator("url")
    @classmethod
    def _valid_download_url(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value or len(value) > 4096:
                raise ValueError("url must contain between 1 and 4096 characters")
        return value

    @field_validator("filename")
    @classmethod
    def _valid_download_filename(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or len(value.strip()) > 255):
            raise ValueError("filename must contain between 1 and 255 characters")
        return value.strip() if value is not None else None

    @field_validator("source_id")
    @classmethod
    def _valid_source_id(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value or len(value) > 255:
                raise ValueError("source_id must contain between 1 and 255 characters")
        return value


@app.post("/api/models/download")
def download_model(req: ModelDownloadRequest, request: Request):
    """Download a GGUF model file from a URL into models_dir."""
    _require_auth(request)
    from zcoder.core.outbound_security import safe_external_urlopen

    # Use provided URL; source_id is reserved for future config-based lookup
    if not req.url:
        raise HTTPException(400, "Field 'url' is required")
    url = req.url

    # Determine target filename
    filename = req.filename or urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    if not filename:
        raise HTTPException(400, "Cannot determine filename from URL")
    # Basic safety: no path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(400, "Invalid filename")

    # source_id is accepted but not used for lookup yet; reserved for future config-based download

    cfg = load_config(MODELS_CONFIG_PATH)
    models_dir = Path(cfg.get("models_dir", "/zdata/models")).expanduser()
    target = models_dir / filename

    # Check for symlink security: reject if target is or resolves through a symlink
    if target.is_symlink() or (target.exists() and target.resolve() != target):
        raise HTTPException(409, f"Model file '{filename}' already exists or is a symlink")

    if target.exists():
        raise HTTPException(409, f"Model file '{filename}' already exists")

    partial_path: str | None = None
    created_target = False
    try:
        try:
            download_req = _create_safe_download_request(url)
            with safe_external_urlopen(download_req, timeout=300) as resp:
                content_length = resp.headers.get("Content-Length")
                if content_length is not None:
                    try:
                        declared_size = int(content_length)
                    except ValueError as exc:
                        raise ValueError("Invalid content length") from exc
                    if declared_size < 0 or declared_size > MAX_MODEL_DOWNLOAD_BYTES:
                        raise HTTPException(413, "Model download exceeds the configured size limit")

                models_dir.mkdir(parents=True, exist_ok=True)
                fd, partial_path = tempfile.mkstemp(prefix=".zcoder-model-", suffix=".part", dir=models_dir)
                total = 0
                with os.fdopen(fd, "wb") as out_fh:
                    while True:
                        chunk = resp.read(1024 * 1024)  # 1 MiB chunks
                        if not chunk:
                            break
                        if total + len(chunk) > MAX_MODEL_DOWNLOAD_BYTES:
                            raise HTTPException(413, "Model download exceeds the configured size limit")
                        out_fh.write(chunk)
                        total += len(chunk)
                if content_length is not None and total != declared_size:
                    raise ValueError("Downloaded size did not match the response content length")

                try:
                    os.link(partial_path, target)
                except FileExistsError as exc:
                    raise HTTPException(409, f"Model file '{filename}' already exists") from exc
                created_target = True
                os.unlink(partial_path)
        except ValueError as exc:
            # SSRF validation failed (invalid URL, private IP, etc.)
            raise HTTPException(
                400, "Download URL must resolve only to a public HTTP(S) destination"
            ) from exc
    except Exception as exc:
        cleanup_failed = False
        if partial_path:
            try:
                os.unlink(partial_path)
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_failed = True
        if created_target:
            try:
                target.unlink()
            except OSError:
                cleanup_failed = True
        if isinstance(exc, HTTPException):
            raise
        if cleanup_failed:
            raise HTTPException(
                502, "Model download failed; partial-file cleanup needs operator attention"
            ) from None
        raise HTTPException(502, "Model download failed; any partial file was removed") from exc

    return {
        "ok": True,
        "filename": filename,
        "bytes": total,
    }


@app.get("/api/personalities")
def get_personalities():
    return _personality_mgr.list_personalities()


@app.get("/api/skills")
def get_skills():
    return _skill_mgr.list_skills()


@app.get("/api/agents")
def get_agents():
    return [{"name": k, "description": v} for k, v in AGENT_SYSTEM_PROMPTS.items()]


@app.get("/api/config")
def get_config(request: Request):
    _require_auth(request)
    cfg = Config().all()
    return {
        "model": cfg.get("model"),
        "temperature": cfg.get("temperature"),
        "max_tokens": cfg.get("max_tokens", 8192),
    }


@app.post("/api/config")
def set_config(
    update: ConfigUpdate,
    request: Request,
):
    _require_auth(request)
    cfg = Config()
    if update.model:
        cfg.set("model", update.model)
    if update.temperature is not None:
        cfg.set("temperature", update.temperature)
    if update.max_tokens is not None:
        cfg.set("max_tokens", update.max_tokens)
    return {"ok": True}


@app.get("/api/sessions")
def list_sessions(request: Request):
    """Lightweight index for a sessions sidebar — id, turn count, and a
    preview of the first user message, not full transcripts (use
    GET /api/sessions/{id} for that)."""
    _require_auth(request)
    return _list_sessions_from_db()


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, request: Request):
    _require_auth(request)
    history = _load_session_from_db(session_id)
    if history is None:
        raise HTTPException(404, "Unknown session_id")
    # Also populate in-memory cache for faster subsequent access.
    _sessions[session_id] = history
    return {"session_id": session_id, "history": history}


@app.delete("/api/sessions/{session_id}")
def delete_session(
    session_id: str,
    request: Request,
):
    _require_auth(request)
    _sessions.pop(session_id, None)
    _delete_session_from_db(session_id)
    return {"ok": True}


@app.post("/api/chat", response_model=ChatResponse)
def chat(
    req: ChatRequest,
    request: Request,
):
    _require_auth(request)
    req = _resolve_chat_defaults(req)
    if req.model is None or req.temperature is None or req.max_tokens is None:
        raise HTTPException(503, "Local model defaults are unavailable")
    if not req.prompt or not req.prompt.strip():
        raise HTTPException(400, "prompt must not be empty")
    _check_rate_limit(request)

    session_id = req.session_id or str(uuid.uuid4())
    history = _sessions.get(session_id, [])

    system = _build_system_prompt(req)

    coder = Coder(
        # Legacy API-key fields are accepted by the request model for client
        # compatibility, but local inference never consumes credentials.
        api_key=None,
        model=req.model,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
        personality_style=req.personality,
    )
    reply = coder.generate(req.prompt, system=system, history=history)
    if reply.startswith(("[ERROR]", "[API ERROR ")):
        logger.error("local_chat_failed")
        raise HTTPException(502, "Local model request failed")

    history = history + [
        {"role": "user", "content": req.prompt},
        {"role": "assistant", "content": reply},
    ]
    _sessions[session_id] = history
    _save_session_to_db(session_id, history)
    if len(_sessions) > _SESSION_LIMIT:
        _sessions.pop(next(iter(_sessions)), None)

    return ChatResponse(session_id=session_id, response=reply, model=req.model)


@app.post("/api/chat/stream")
def chat_stream(
    req: ChatRequest,
    request: Request,
):
    """Server-Sent Events variant of /api/chat. Same request body and same
    session-history semantics; the difference is purely transport — tokens
    arrive as they're generated instead of after the full response. Reuses
    agent_stream.py's event-handling shape (content_block_delta/text_delta)
    rather than reimplementing SSE parsing.

    Each SSE `data:` line is a small JSON object:
      {"type": "token", "text": "..."}          — one delta, may repeat
      {"type": "done", "session_id": "...", "model": "..."}   — terminal
      {"type": "error", "message": "..."}                     — terminal
    A client that ignores "type" and just concatenates every "token" text
    field reconstructs the full response, same as /api/chat's `response`.
    """
    _require_auth(request)
    req = _resolve_chat_defaults(req)
    if req.model is None or req.temperature is None or req.max_tokens is None:
        raise HTTPException(503, "Local model defaults are unavailable")
    if not req.prompt or not req.prompt.strip():
        raise HTTPException(400, "prompt must not be empty")
    _check_rate_limit(request)

    session_id = req.session_id or str(uuid.uuid4())
    history = _sessions.get(session_id, [])
    system = _build_system_prompt(req)

    def event_stream():
        full_text = ""
        tool_call_names: list[str] = []
        try:
            with _local_model_request(req, history, system, stream=True) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = event.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    # Report tool calls instead of silently dropping them.
                    tc = delta.get("tool_calls") or []
                    for call in tc:
                        name = call.get("function", {}).get("name", "unknown")
                        if name and name not in tool_call_names:
                            tool_call_names.append(name)
                    content = delta.get("content", "")
                    if isinstance(content, str) and content:
                        full_text += content
                        yield f"data: {json.dumps({'type': 'token', 'text': content})}\n\n"
        except HTTPException as exc:
            public_message = (
                str(exc.detail) if "loopback" in str(exc.detail) else "Local model request failed"
            )
            yield f"data: {json.dumps({'type': 'error', 'message': public_message})}\n\n"
            return
        except Exception:
            logger.exception("stream_chat_failed")
            yield f"data: {json.dumps({'type': 'error', 'message': 'Upstream provider request failed'})}\n\n"
            return

        # If the model only asked for tool calls (no text), tell the user.
        if tool_call_names and not full_text:
            names = ", ".join(tool_call_names)
            yield f"data: {json.dumps({'type': 'token', 'text': f'[โมเดลต้องการเรียกเครื่องมือ: {names} แต่เว็บอินเทอร์เฟซยังไม่รองรับการเรียกเครื่องมือ กรุณาลองใหม่ด้วยคำสั่งทั่วไป]'})}\n\n"
            full_text = f"[โมเดลต้องการเรียกเครื่องมือ: {names} แต่เว็บอินเทอร์เฟซยังไม่รองรับการเรียกเครื่องมือ กรุณาลองใหม่ด้วยคำสั่งทั่วไป]"

        new_history = history + [
            {"role": "user", "content": req.prompt},
            {"role": "assistant", "content": full_text},
        ]
        _sessions[session_id] = new_history
        _save_session_to_db(session_id, new_history)
        if len(_sessions) > _SESSION_LIMIT:
            _sessions.pop(next(iter(_sessions)), None)
        yield f"data: {json.dumps({'type': 'done', 'session_id': session_id, 'model': req.model})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# --- Enterprise Control Plane Admin Endpoints (zcoder-theme.md) -------------


@app.get("/api/admin/metrics")
def admin_metrics(request: Request):
    _require_auth(request)
    return _admin_metrics()


def _admin_metrics() -> dict:
    """Executive dashboard KPIs and telemetry — computed from runtime state,
    not hardcoded placeholder values."""
    sectors = _load_sectors()
    enabled_models = [s for s in sectors if s.get("enabled")]
    model_id = os.getenv("ZCODER_MODEL", "qwen-7b-q4km").strip()
    try:
        with sqlite_connection(SESSION_DB_PATH) as conn:
            conn.execute("SELECT 1").fetchone()
        database_health = "healthy"
    except Exception:
        database_health = "unavailable"
    try:
        task_counts: dict[str, int | None] = {key: value for key, value in _web_task_queue().counts().items()}
        task_database_health = "healthy"
    except Exception:
        task_counts = {
            "total_tasks": None,
            "queued_jobs": None,
            "running_tasks": None,
            "completed_tasks": None,
            "failed_tasks": None,
            "cancelled_tasks": None,
            "active_workers": None,
        }
        task_database_health = "unavailable"
    return {
        **task_counts,
        "active_agents": None,
        "available_agent_roles": len(AGENT_SYSTEM_PROMPTS),
        "running_sessions": None,
        "stored_sessions": len(_sessions),
        "pending_approvals": None,
        "local_models_available": None,
        "configured_local_models": len(enabled_models),
        "job_queue_availability": task_database_health,
        "task_database_health": task_database_health,
        "configured_model": model_id,
        "provider_availability": "unknown",
        "api_health": "operational",
        "database_health": database_health,
        "uptime_seconds": max(0, time.monotonic() - _PROCESS_STARTED_AT),
    }


@app.get("/api/admin/providers")
def admin_providers(request: Request):
    _require_auth(request)
    return _admin_providers()


def _admin_providers() -> list[dict]:
    """Report the supported local provider without inventing live health."""
    endpoint = os.getenv("OLLAMA_BASE_URL", os.getenv("ZCODER_BASE_URL", "http://127.0.0.1:11434/v1"))
    safe_endpoint = _redacted_local_endpoint(endpoint)
    return [
        {
            "id": "local",
            "name": "Local Ollama (Loopback)",
            "endpoint": safe_endpoint,
            "cost_class": "FREE_LOCAL",
            "policy_mode": "ZERO_COST_ONLY",
            "availability": "unknown",
            "latency_ms": None,
            "circuit_breaker": "unknown",
        },
    ]


@app.get("/api/admin/models/catalog")
def admin_models_catalog(request: Request):
    _require_auth(request)
    return _admin_models_catalog()


def _admin_models_catalog() -> list[dict]:
    """Model catalog with lifecycle states."""
    sectors = _load_sectors()
    catalog = []
    for s in sectors:
        model_file = s.get("model", "")
        quantization = model_file.split("-")[-1].replace(".gguf", "") if "-" in model_file else "unknown"
        catalog.append(
            {
                "id": s["name"],
                "family": "ZCoder GGUF",
                "provider": "local",
                "quantization": quantization,
                "context_length": s.get("ctx_size", 4096),
                "status": "ENABLED" if s.get("enabled") else "DISABLED",
                "lifecycle": "CATALOG → DISCOVERED → DOWNLOADED → VERIFIED → LOADABLE → LOADED",
                "port": s.get("port"),
                "host": s.get("host", "127.0.0.1"),
                "enabled": s.get("enabled", False),
            }
        )
    if not catalog:
        model_id = os.getenv("ZCODER_MODEL", "qwen-7b-q4km").strip()
        catalog = [
            {
                "id": model_id,
                "family": "Qwen 2.5 Coder",
                "provider": "local",
                "quantization": "Q4_K_M",
                "context_length": 4096,
                "status": "LOADED",
                "lifecycle": "CATALOG → DISCOVERED → DOWNLOADED → VERIFIED → LOADABLE → LOADED",
            }
        ]
    return catalog


@app.get("/api/admin/tasks")
def admin_tasks(request: Request):
    _require_auth(request)
    return _web_task_queue().list()


@app.post("/api/admin/tasks", status_code=202)
def create_admin_task(req: WebTaskRequest, request: Request):
    _require_auth(request)
    resolved = _resolve_chat_defaults(
        ChatRequest(
            prompt=req.prompt,
            model=req.model,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            system=req.system,
            personality=req.personality,
            agent=req.agent,
            skill=req.skill,
        )
    )
    if resolved.model is None or resolved.temperature is None or resolved.max_tokens is None:
        raise HTTPException(503, "Local model defaults are unavailable")
    if resolved.model not in _available_local_model_ids():
        raise HTTPException(400, "Unknown or disabled local model")
    system_prompt = _build_system_prompt(resolved)
    known_personalities = {item["name"] for item in _personality_mgr.list_personalities()}
    if resolved.personality and resolved.personality not in known_personalities:
        raise HTTPException(400, f"Unknown personality '{resolved.personality}'")
    try:
        return _web_task_queue().serialize(
            _web_task_queue().submit(
                resolved.prompt,
                resolved.model,
                resolved.temperature,
                resolved.max_tokens,
                system_prompt=system_prompt,
                personality=resolved.personality,
                agent=resolved.agent,
                skill=resolved.skill,
            )
        )
    except OverflowError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/admin/tasks/{task_id}")
def get_admin_task(task_id: str, request: Request):
    _require_auth(request)
    task = _web_task_queue().get(task_id)
    if task is None:
        raise HTTPException(404, "Task not found")
    return task


@app.post("/api/admin/tasks/{task_id}/cancel")
def cancel_admin_task(task_id: str, request: Request):
    _require_auth(request)
    if not _web_task_queue().cancel(task_id):
        raise HTTPException(409, "Only queued tasks can be cancelled")
    return _web_task_queue().get(task_id)


@app.post("/api/admin/tasks/{task_id}/retry")
def retry_admin_task(task_id: str, request: Request):
    _require_auth(request)
    if not _web_task_queue().retry(task_id):
        raise HTTPException(409, "Only failed tasks can be retried")
    return _web_task_queue().get(task_id)


@app.delete("/api/admin/tasks/{task_id}")
def delete_admin_task(task_id: str, request: Request):
    _require_auth(request)
    if not _web_task_queue().delete(task_id):
        raise HTTPException(409, "Only terminal tasks can be deleted")
    return {"ok": True}


@app.get("/api/admin/hardware")
def admin_hardware(request: Request):
    _require_auth(request)
    return _admin_hardware()


def _admin_hardware() -> dict:
    """Hardware profile and runtime resources."""
    import platform

    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        total_pages = os.sysconf("SC_PHYS_PAGES")
        available_pages = os.sysconf("SC_AVPHYS_PAGES")
        ram_total = page_size * total_pages
        ram_available = page_size * available_pages
    except (AttributeError, OSError, ValueError):
        ram_total = None
        ram_available = None
    endpoint = os.getenv("OLLAMA_BASE_URL", os.getenv("ZCODER_BASE_URL", "http://127.0.0.1:11434/v1"))
    safe_endpoint = _redacted_local_endpoint(endpoint)
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_bytes": ram_total,
        "ram_available_bytes": ram_available,
        "ram_status": "measured" if ram_total is not None else "unknown",
        "local_endpoint": safe_endpoint,
    }


# --- Consolidated detailed operations report -------------------------------


@app.get("/api/admin/report")
def admin_report(request: Request):
    """Consolidated detailed runtime report for the operations dashboard.

    Returns every reporting section in a single authenticated call so the
    frontend can render a full-feature dashboard without one request per card.
    """
    _require_auth(request)
    return _admin_report()


def _admin_report() -> dict:
    """Aggregate all detailed reporting sections into one snapshot."""
    return {
        "api_version": "v1",
        "generated_at": time.time(),
        "version": {"version": VERSION},
        "health": run_health_check(deep=False).to_dict(),
        "metrics": _admin_metrics(),
        "providers": _admin_providers(),
        "models": {
            "catalog": _admin_models_catalog(),
            "sectors": [
                {
                    "name": s.get("name"),
                    "alias": s.get("alias"),
                    "host": s.get("host", "127.0.0.1"),
                    "port": s.get("port"),
                    "enabled": bool(s.get("enabled")),
                }
                for s in _load_sectors()
            ],
        },
        "hardware": _admin_hardware(),
        "sessions": _list_sessions_from_db(),
        "config": {
            "model": Config().get("model"),
            "temperature": Config().get("temperature"),
            "max_tokens": Config().get("max_tokens", 8192),
        },
    }


# --- API v2 Endpoints ------------------------------------------------------


@app.get("/api/v2/version")
def get_version_v2():
    return {"version": VERSION, "api_version": "v2"}


@app.get("/api/v2/health")
def get_health_v2(deep: bool = False):
    report = run_health_check(deep=deep)
    res = report.to_dict()
    res["api_version"] = "v2"
    return res


@app.get("/api/v2/models")
def get_models_v2(request: Request):
    _require_auth(request)
    sectors = _load_sectors()
    models = []
    for s in sectors:
        if s.get("enabled", False):
            models.append(
                {
                    "id": s["name"],
                    "display_name": s.get("alias", s["name"]),
                    "tier": "local",
                    "context_window": s.get("ctx_size", 4096),
                }
            )
    if not models:
        model_id = os.getenv("ZCODER_MODEL", "qwen-7b-q4km").strip()
        models = [
            {
                "id": model_id,
                "display_name": "Qwen 2.5 Coder 7B Q4_K_M",
                "tier": "local",
                "context_window": 4096,
            }
        ]
    return {"api_version": "v2", "models": models}


@app.get("/api/v2/admin/metrics")
def admin_metrics_v2(request: Request):
    _require_auth(request)
    res = _admin_metrics()
    res["api_version"] = "v2"
    return res


@app.get("/api/v2/admin/providers")
def admin_providers_v2(request: Request):
    _require_auth(request)
    return {"api_version": "v2", "providers": _admin_providers()}


@app.get("/api/v2/admin/models/catalog")
def admin_models_catalog_v2(request: Request):
    _require_auth(request)
    return {"api_version": "v2", "catalog": _admin_models_catalog()}


@app.get("/api/v2/admin/tasks")
def admin_tasks_v2(request: Request):
    _require_auth(request)
    return {"api_version": "v2", "tasks": _web_task_queue().list()}


@app.get("/api/v2/admin/hardware")
def admin_hardware_v2(request: Request):
    _require_auth(request)
    res = _admin_hardware()
    res["api_version"] = "v2"
    return res


@app.get("/api/v2/admin/report")
def admin_report_v2(request: Request):
    _require_auth(request)
    res = _admin_report()
    res["api_version"] = "v2"
    return res


# --- static frontend -------------------------------------------------------
# Mounted last (and at "/") so every /api/* route above still takes
# precedence; StaticFiles only handles paths FastAPI hasn't already matched.
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
