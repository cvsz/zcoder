#!/usr/bin/env python3
"""Test that all enterprise enhancements work correctly."""

import os
import sys

from zcoder.config.settings import CONFIG_VERSION, Config
from zcoder.core.exceptions import SecurityError
from zcoder.core.health import run_health_check
from zcoder.core.security import contains_secret, redact_secret

sys.path.insert(0, "/home/cvsz/zcoder/src")
os.chdir("/home/cvsz/zcoder")

# Test redact_secret
test_input = "sk-ant-test1234567890abcdefghi(jkl)"  # nosec: test data
result = redact_secret(test_input)
print(f"redact_secret: {result}")  # nosec: test output
assert "[REDACTED-API-KEY]" in result, "redact_secret failed to redact API key"

# Test contains_secret
test_input2 = 'my password = "secret1234"'  # nosec: test data
result = contains_secret(test_input2)
# codeql[py/clear-text-logging-sensitive-data] - test data, not actual secret
print(f"contains_secret: {result}")  # nosec: test output
assert result, "contains_secret should return True for password assignment"

# Test exception to_dict
try:
    raise SecurityError("test error with sk-abc123")  # nosec: test data
except SecurityError as e:
    d = e.to_dict()
    # codeql[py/clear-text-logging-sensitive-data] - test data, not actual secret
    print(f"exception to_dict: {d}")  # nosec: test output
    assert "error_code" in d, "to_dict should include error_code"
    assert "message" in d, "to_dict should include message"
    assert "details" in d, "to_dict should include details"

# Test health check
report = run_health_check(deep=False)
print(f"health report healthy: {report.healthy}")
print(f"health checks count: {len(report.checks)}")
assert hasattr(report, "healthy"), "HealthReport should have healthy property"
assert hasattr(report, "to_dict"), "HealthReport should have to_dict method"

# Test config version
print(f"config version: {CONFIG_VERSION}")
assert CONFIG_VERSION == "1.0.0", "Config version should be 1.0.0"

# Test config validate
config = Config()
issues = config.validate()
print(f"config validate issues: {len(issues)}")
assert isinstance(issues, list), "Config.validate should return a list"

print("\nAll enterprise enhancements working correctly!")
