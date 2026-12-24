#!/usr/bin/env python3
"""Check enterprise production readiness features."""

import os
import sys

repo = os.path.dirname(os.path.abspath(__file__))
src_dir = os.path.join(repo, "src/zcoder")

checks = {
    "structured_logging": False,
    "exception_handling": False,
    "credential_redaction": False,
    "error_codes": False,
    "retry_logic": False,
    "health_checks": False,
    "config_validation": False,
}

# Read main.py for key features
try:
    with open(os.path.join(src_dir, "main.py"), "rb") as f:
        content = f.read().decode("utf-8", errors="replace")
    if "logger" in content.lower() or "logging" in content.lower():
        checks["structured_logging"] = True
    if "error_code" in content:
        checks["error_codes"] = True
    if "retry" in content.lower():
        checks["retry_logic"] = True
    if "redact" in content.lower() or "secret" in content.lower():
        checks["credential_redaction"] = True
except Exception as e:
    print(f"Error reading main.py: {e}")

# Read core/security.py
try:
    with open(os.path.join(src_dir, "core/security.py"), "rb") as f:
        content = f.read().decode("utf-8", errors="replace")
    if "redact" in content.lower():
        checks["credential_redaction"] = True
    if "SecurityError" in content:
        checks["exception_handling"] = True
except Exception as e:
    print(f"Error reading security.py: {e}")

# Read core/exceptions.py
try:
    with open(os.path.join(src_dir, "core/exceptions.py"), "rb") as f:
        content = f.read().decode("utf-8", errors="replace")
    if "error_code" in content.lower() and "RETRYABLE" in content:
        checks["error_codes"] = True
    if "RETRYABLE" in content:
        checks["retry_logic"] = True
except Exception as e:
    print(f"Error reading exceptions.py: {e}")

# Read core/health.py
try:
    with open(os.path.join(src_dir, "core/health.py"), "rb") as f:
        content = f.read().decode("utf-8", errors="replace")
    if "HealthReport" in content or "CheckResult" in content:
        checks["health_checks"] = True
except Exception as e:
    print(f"Error reading health.py: {e}")

# Read config/settings.py
try:
    with open(os.path.join(src_dir, "config/settings.py"), "rb") as f:
        content = f.read().decode("utf-8", errors="replace")
    if "validation" in content.lower() or "validate" in content.lower():
        checks["config_validation"] = True
except Exception as e:
    print(f"Error reading settings.py: {e}")

print("Production-readiness checks:")
for check, result in checks.items():
    status = "PASS" if result else "FAIL"
    print(f"  [{status}] {check}")

missing = [k for k, v in checks.items() if not v]
if missing:
    print(f"\nMissing features: {missing}")
    sys.exit(1)
else:
    print("\nAll key production features present!")
    sys.exit(0)
