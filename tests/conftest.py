"""tests/conftest.py — shared fixtures"""

import os
import sys
from multiprocessing.managers import SyncManager
from pathlib import Path

import pytest
from dotenv import load_dotenv

# Load .env file for test environment variables (e.g., TEST_DATABASE_URL)
load_dotenv()

#: ทดสอบกลุ่มนี้เชื่อมต่อผู้ให้บริการโมเดล hosted/ระบบคลาวด์ (Anthropic ฯลฯ)
#: ซึ่ง AGENTS.md ห้ามเรียกในสภาพแวดล้อม local-inference-only และ
#: ZCODER_LOCAL_MODE จงใจปิดกั้นไว้ ใน CI (ไม่มีไฟล์ .env) โหมดนี้จะปิดอยู่
#: จึงทดสอบตามปกติ การข้ามใน local mode ไม่ได้ลดขอบเขตการทดสอบของ
#: สภาพแวดล้อมที่รองรับ hosted API.
_HOSTED_API_TEST_FILES = {
    "test_claude_agents_sdk.py",
    "test_claude_code_exec.py",
    "test_claude_compliance_api.py",
    "test_claude_search.py",
    "test_claude_thinking.py",
    "test_claude_tools.py",
    "test_claude_wif.py",
    "test_router_provider_parity.py",
}


def _local_mode_enabled() -> bool:
    """จริงเมื่อ ZCODER_LOCAL_MODE เปิด = inference ท้องถิ่นเพียงอย่างเดียว."""
    return str(os.environ.get("ZCODER_LOCAL_MODE", "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def pytest_collection_modifyitems(config, items):
    """ข้ามทดสอบ hosted/remote provider integration เมื่ออยู่ในโหมด local-only."""
    if not _local_mode_enabled():
        return
    skip_mark = pytest.mark.skip(
        reason="ZCODER_LOCAL_MODE=enabled: hosted/remote provider integration disabled in local-only mode"
    )
    for item in items:
        if item.path.name in _HOSTED_API_TEST_FILES:
            item.add_marker(skip_mark)


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
# Keep repository-only helpers importable, but prefer the installed/src import
# surface so tests catch packaging mistakes rather than accidentally importing
# deleted flat implementation modules.
for path in (ROOT, SRC):
    value = str(path)
    if value in sys.path:
        sys.path.remove(value)
    sys.path.insert(0, value)


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Every test gets its own config file path so tests never read/write
    a real ~/.zcoder-config.json on the machine running the suite."""
    fake_config = tmp_path / ".zcoder-config.json"
    monkeypatch.setattr("zcoder.config.settings.CONFIG_PATH", str(fake_config))
    yield fake_config


@pytest.fixture(autouse=True)
def no_real_api_key(monkeypatch):
    """Prevent tests from accidentally hitting the real API because a
    developer happens to have ANTHROPIC_API_KEY set in their shell."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    yield


@pytest.fixture
def fake_logger_setup():
    from zcoder.config.logging import setup_logging

    setup_logging(level="DEBUG", fmt="text")


@pytest.fixture
def worker_manager():
    """แชร์ผลระหว่าง worker ผ่าน loopback สำหรับ runner ที่ไม่มี Unix socket"""
    with SyncManager(address=("127.0.0.1", 0)) as manager:
        yield manager
