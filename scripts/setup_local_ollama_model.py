"""Create a ZCoder-specific Ollama model with the configured context size."""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404  # Ollama is invoked with a fixed argv, never through a shell
import sys
from pathlib import Path

from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]+$")
ZCODER_ALIAS_RE = re.compile(r"-zcoder-\d+k$")


def main() -> int:
    if not ENV_FILE.is_file():
        print("Create .env from .env.example before running `make ollama-setup`.", file=sys.stderr)
        return 1
    if shutil.which("ollama") is None:
        print("Ollama is required; start the local Ollama service first.", file=sys.stderr)
        return 1

    values = dotenv_values(ENV_FILE)
    configured_model = (values.get("ZCODER_MODEL") or "zcoder-pro").strip()
    base_model = ZCODER_ALIAS_RE.sub("", configured_model)
    if not MODEL_NAME_RE.fullmatch(base_model):
        print("ZCODER_MODEL contains an unsupported Ollama model name.", file=sys.stderr)
        return 1

    raw_context = (values.get("ZCODER_CTX_SIZE") or "32768").strip()
    try:
        context_size = int(raw_context)
    except ValueError:
        print("ZCODER_CTX_SIZE must be an integer token count.", file=sys.stderr)
        return 1
    if not 2048 <= context_size <= 131072 or context_size % 1024:
        print("ZCODER_CTX_SIZE must be a multiple of 1024 between 2048 and 131072.", file=sys.stderr)
        return 1

    result = subprocess.run(
        ["ollama", "show", base_model, "--parameters"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        print(f"Configured Ollama model {base_model!r} is unavailable locally.", file=sys.stderr)
        return 1

    alias = f"{base_model}-zcoder-{context_size // 1024}k"
    config_dir = Path.home() / ".config" / "zcoder"
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_dir.chmod(0o700)
    modelfile = config_dir / f"Modelfile.{alias.replace('/', '_').replace(':', '_')}"
    modelfile.write_text(f"FROM {base_model}\nPARAMETER num_ctx {context_size}\n", encoding="utf-8")
    modelfile.chmod(0o600)

    subprocess.run(["ollama", "create", alias, "-f", str(modelfile)], check=True)
    set_key(str(ENV_FILE), "ZCODER_MODEL", alias)
    set_key(str(ENV_FILE), "ZCODER_DOCKER_MODEL", base_model)
    ENV_FILE.chmod(0o600)
    print(f"Configured local ZCoder model: {alias} (context {context_size})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
