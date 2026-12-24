"""Liveness/readiness checks for the local model client and CLI runtime."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from zcoder.config.settings import CONFIG_PATH


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


@dataclass
class HealthReport:
    checks: list = field(default_factory=list)
    started_at: float = field(default_factory=time.time)

    @property
    def healthy(self) -> bool:
        return all(c.ok for c in self.checks)

    def to_dict(self) -> dict:
        return {
            "status": "healthy" if self.healthy else "unhealthy",
            "checks": [c.to_dict() for c in self.checks],
        }


def _check_model_config() -> CheckResult:
    base_url = (
        os.getenv("OLLAMA_BASE_URL") or os.getenv("ZCODER_BASE_URL") or "http://127.0.0.1:11434/v1"
    ).strip()
    model = (os.getenv("ZCODER_MODEL") or "zcoder-flash").strip()
    parsed = urllib.parse.urlsplit(base_url)
    valid_url = (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}  # nosec B104
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
    )
    if not valid_url:
        return CheckResult("local_model_configured", False, "ZCODER_BASE_URL must use loopback HTTP")
    if not model:
        return CheckResult("local_model_configured", False, "ZCODER_MODEL must not be empty")
    return CheckResult("local_model_configured", True)


def _check_config_writable() -> CheckResult:
    try:
        directory = Path(CONFIG_PATH).expanduser().absolute().parent
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, prefix=".zcoder_health_probe-"
        ) as probe:
            probe.write("ok")
            probe.flush()
        return CheckResult("config_dir_writable", True)
    except Exception as e:
        return CheckResult("config_dir_writable", False, str(e))


def _check_python_version() -> CheckResult:
    ok = sys.version_info >= (3, 12)
    return CheckResult(
        "python_version", ok, f"{sys.version.split()[0]} ({'ok' if ok else 'requires >= 3.12'})"
    )


def _check_disk_space() -> CheckResult:
    """Check that there's sufficient disk space for operations."""
    try:
        directory = Path(CONFIG_PATH).expanduser().absolute().parent
        # Readiness concerns the volume where config writes will occur. If the
        # directory has not been created yet, inspect its nearest existing parent.
        while not directory.exists() and directory != directory.parent:
            directory = directory.parent
        free = shutil.disk_usage(directory).free
        gibibyte = 1024**3
        min_free = gibibyte
        ok = free >= min_free
        detail = f"Free: {free / gibibyte:.2f} GiB"
        if not ok:
            detail += " (minimum 1 GiB required)"
        return CheckResult("disk_space", ok, detail)
    except Exception as e:
        return CheckResult("disk_space", False, str(e))


def _check_memory_availability() -> CheckResult:
    """Check available memory for model operations."""
    try:
        # Read /proc/meminfo on Linux
        with open("/proc/meminfo") as f:
            meminfo = f.read()
        mem_total_kb = None
        mem_available_kb = None
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                mem_total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_available_kb = int(line.split()[1])

        if mem_total_kb is None or mem_available_kb is None:
            return CheckResult("memory_availability", False, "Could not read memory info")

        available_gb = mem_available_kb / (1024**2)
        min_gb = 4.0  # minimum 4GB available for model ops
        ok = available_gb >= min_gb
        detail = (
            f"Available: {available_gb:.2f} GB (minimum {min_gb} GB required)"
            if ok
            else f"Available: {available_gb:.2f} GB (minimum {min_gb} GB required)"
        )
        return CheckResult("memory_availability", ok, detail)
    except FileNotFoundError:
        # Not Linux, skip detailed check
        return CheckResult("memory_availability", True, "Non-Linux system (check skipped)")
    except Exception as e:
        return CheckResult("memory_availability", False, str(e))


def _check_live_model(model: str = "zcoder-flash") -> CheckResult:
    """Deep check — make one minimal request to the configured local model."""
    try:
        from zcoder.services.coder import Coder

        c = Coder(model=model, max_tokens=8)
        result = c.generate("Reply with the single word: ok")
        ok = not str(result).startswith("[ERROR]") and not str(result).startswith("[API ERROR")
        return CheckResult("local_model_call", ok, str(result)[:200])
    except Exception as e:
        return CheckResult("local_model_call", False, str(e))


def run_health_check(deep: bool = False) -> HealthReport:
    report = HealthReport()
    report.checks.append(_check_python_version())
    report.checks.append(_check_config_writable())
    model_check = _check_model_config()
    report.checks.append(model_check)
    report.checks.append(_check_disk_space())
    report.checks.append(_check_memory_availability())

    if deep and model_check.ok:
        model = os.getenv("ZCODER_MODEL", "zcoder-flash")
        report.checks.append(_check_live_model(model))

    return report
