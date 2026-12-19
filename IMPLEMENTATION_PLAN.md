# Enterprise Production-Grade Implementation Plan

## Phase 1: GPG Commit Signing & Push

### Current State
- GPG signing key: 88391BC64A359AA11350FDF5C25DCEC4509AB245
- user.name: Zopb Bot
- user.email: zopb@zeaz.dev
- commit.gpgsign: true
- tag.gpgsign: true
- gpg.program: C:/Program Files/GnuPG/bin/gpg.exe

### Enhancements

#### 1. GPG Key Verification
Add pre-commit hook to verify GPG key is available and working:

```bash
#!/bin/bash
# .git/hooks/pre-commit
# Verify GPG signing works before commit

if ! git commit --gpg-sign --dry-run 2>/dev/null; then
    echo "ERROR: GPG commit signing failed. Check your GPG key and pinentry configuration."
    exit 1
fi

echo "GPG sign-off verification passed"
```

#### 2. Commit Message Convention
Enforce conventional commit format with GPG sign-off:

```
git -S -m "type: description"
```

Types:
- feat: New feature
- fix: Bug fix
- docs: Documentation changes
- style: Formatting, missing semi-colons, etc.
- refactor: Code restructuring
- test: Adding missing tests
- chore: Maintenance tasks

#### 3. Push with Signing
Ensure all pushes are signed:

```bash
git config --global push.gpgsign true
```

## Phase 2: Security Enhancements

### 1. Credential Redaction Enhancement
Add comprehensive redaction for all secret types:

```python
import re

SECRET_PATTERNS = [
    (r'(?i)sk-ant-[a-zA-Z0-9]{40,}', 'Anthropic API Key'),
    (r'(?i)sk-[a-zA-Z0-9]{48,}', 'Generic API Key'),
    (r'(?i)token[=:][^\s]+', 'Token value'),
    (r'(?i)api_key[=:][^\s]+', 'API Key value'),
]

def redact_secrets(text: str) -> str:
    for pattern, description in SECRET_PATTERNS:
        text = re.sub(pattern, f'[REDACTED-{description}]', text)
    return text
```

### 2. Branded ID Validation
Ensure all branded IDs validate correctly at runtime:

```python
def validate_branded_id(value: str, brand: str) -> bool:
    """Validate that a branded ID matches the expected domain grammar."""
    if not is_branded(value, brand):
        return False
    # Add domain-specific validation here
    return True
```

### 3. SSRF Protection
Ensure all external URLs go through SSRF-aware validation:

```python
from zcoder.core.providers import safe_external_urlopen

def fetch_url_with_ssrf_protection(url: str, **kwargs) -> dict:
    """Fetch URL with SSRF protection."""
    return safe_external_urlopen(url, **kwargs)
```

## Phase 3: Error Handling & Logging

### 1. Structured Logging
Ensure all logging uses structured format:

```python
import logging
import json
import uuid

logger = logging.getLogger(__name__)

def log_operation(operation: str, **kwargs):
    """Log operation with correlation ID and structured format."""
    correlation_id = kwargs.pop('correlation_id', str(uuid4()))
    extra = {
        'correlation_id': correlation_id,
        'operation': operation,
        **kwargs,
    }
    logger.info(json.dumps(extra), extra=extra)
    return correlation_id
```

### 2. Exception Hierarchy
Ensure all errors use the proper hierarchy with error_code:

```python
from zcoder.core.exceptions import ZCoderError, ConfigError, MissingCredentialError

try:
    # operation that might fail
    pass
except MissingCredentialError as e:
    # Handle credential errors specifically
    raise ConfigError(f"Configuration error: {e.message}") from e
except Exception as e:
    # Wrap unexpected errors
    raise ZCoderError(f"Unexpected error: {e.message}") from e
```

### 3. Retry Logic
Ensure retryable errors are properly identified:

```python
from zcoder.core.resilience import retry, CircuitBreaker

@retry(max_attempts=3, base_delay=1.0, max_delay=30.0)
def operation_with_retry():
    """Operation that automatically retries on transient failures."""
    pass
```

## Phase 4: Configuration Management

### 1. Config Validation
Add comprehensive config validation on startup:

```python
def validate_config(config: dict) -> list:
    """Validate configuration and return list of errors."""
    errors = []
    
    if not config.get('provider'):
        errors.append("Provider must be specified")
    
    if not config.get('model'):
        errors.append("Model must be specified")
    
    if config.get('provider') == 'openai_compatible' and not config.get('base_url'):
        errors.append("base_url required for openai_compatible provider")
    
    # Validate credential requirements
    from zcoder.core.providers import _providers_requiring_credential
    if config.get('provider') in _providers_requiring_credential():
        if not config.get('api_key'):
            errors.append(f"API key required for provider {config['provider']}")
    
    return errors
```

### 2. Defaults Management
Ensure all config fields have proper defaults:

```python
from typing import TypedDict, NotRequired

class ConfigFields(TypedDict, total=False):
    provider: str  # default: "zcoder-flash"
    model: str  # default: from env ZCODER_MODEL
    base_url: str  # default: from env ZCODER_BASE_URL
    api_key: str  # default: from env provider-specific
    temperature: float  # default: 0.3
    # ... other fields with defaults
```

## Phase 5: Cross-Platform Build & Release

### 1. Platform Detection
Add platform detection for build scripts:

```python
import sys
import platform

def get_platform() -> str:
    """Return normalized platform name."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    
    if system == 'windows':
        return 'windows'
    elif system == 'darwin':
        return 'macos'
    elif system == 'linux':
        if 'arm' in machine:
            return 'linux_arm'
        return 'linux'
    return 'unknown'

def is_windows() -> bool:
    return get_platform() == 'windows'

def is_macos() -> bool:
    return get_platform() == 'macos'

def is_linux() -> bool:
    return get_platform().startswith('linux')
```

### 2. Cross-Path Handling
Use pathlib for all path operations:

```python
from pathlib import Path
import os

def get_project_root() -> Path:
    """Return project root path."""
    return Path(__file__).parent.parent.parent.parent

def ensure_dir(path: Path) -> Path:
    """Ensure directory exists, create if not."""
    path.mkdir(parents=True, exist_ok=True)
    return path
```

### 3. Build Artifacts
Create platform-specific build artifacts:

```bash
# build.sh - Cross-platform build script
#!/bin/bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.. && pwd)"
BUILD_DIR="${PROJECT_ROOT}/dist"
PLATFORM=$(uname -s | tr '[:upper:]' '[:lower]')

mkdir -p "${BUILD_DIR}"

# Build wheel
pip wheel . --no-deps -w "${BUILD_DIR}/wheelhouse/" 2>&1 | tail -5

# Build sdist
python setup.py sdist --dist-dir "${BUILD_DIR}/sdist/" 2>&1 | tail -5

# Create checksums
cd "${BUILD_DIR}"
sha256sum wheelhouse/* sdist/* > CHECKSUMS.txt

echo "Build complete for ${PLATFORM}"
echo "Artifacts located in ${BUILD_DIR}"
```

### 4. Release Workflow
Add GitHub Actions for automated releases:

```yaml
# .github/workflows/release.yml
name: Create Release

on:
  push:
    tags:
      - 'v*'

jobs:
  build-and-publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      
      - name: Set up Python
        uses: actions/setup-python@v3
        with:
          python-version: '3.12'
      
      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install build
      
      - name: Build distribution
        run: |
          python -m build --wheel --sdist
      
      - name: Upload artifacts
        uses: actions/upload-artifact@v3
        with:
          name: zcoder-dist
          path: dist/