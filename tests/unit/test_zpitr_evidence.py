"""Release evidence must only be emitted after a successful recovery drill."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

EMITTER_PATH = (
    Path(__file__).resolve().parents[2] / "deploy" / "docker" / "zpitr" / "scripts" / "emit_evidence.py"
)
COMPOSE_PATH = Path(__file__).resolve().parents[2] / "docker-compose.zpitr.yml"


def _load_emitter():
    spec = importlib.util.spec_from_file_location("zpitr_emit_evidence", EMITTER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_evidence_emitter_rejects_missing_restore_verification(tmp_path, monkeypatch):
    emitter = _load_emitter()
    monkeypatch.setattr(emitter, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(EMITTER_PATH),
            "--sha",
            "390709919041699da98cfa13d2b9c86f2d0815f0",
            "--drill-id",
            "test-drill",
            "--tested-at",
            "2026-12-06T00:00:00Z",
            "--target-time",
            "2026-12-06T00:00:00Z",
            "--wal-segment-count",
            "3",
            "--database-count",
            "4",
            "--evidence-hash",
            "a" * 64,
        ],
    )

    with pytest.raises(SystemExit):
        emitter.main()

    assert list(tmp_path.iterdir()) == []


def test_evidence_emitter_records_verified_recovery(tmp_path, monkeypatch):
    emitter = _load_emitter()
    monkeypatch.setattr(emitter, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(EMITTER_PATH),
            "--sha",
            "390709919041699da98cfa13d2b9c86f2d0815f0",
            "--drill-id",
            "test-drill",
            "--tested-at",
            "2026-12-06T00:00:00Z",
            "--target-time",
            "2026-12-06T00:00:00Z",
            "--wal-segment-count",
            "3",
            "--database-count",
            "4",
            "--evidence-hash",
            "a" * 64,
            "--restore-verified",
            "--wal-archive-verified",
        ],
    )

    emitter.main()

    evidence = tmp_path / "pitr-local-drill-39070991.json"
    assert evidence.exists()
    assert evidence.stat().st_mode & 0o077 == 0
    record = json.loads(evidence.read_text(encoding="utf-8"))
    assert record["schema"] == 1
    assert record["environment"] == "local"
    assert record["qualified_for_production"] is False
    assert record["details"]["wal_source"] == "synthetic-local-test-cluster"
    assert record["details"]["target_time"] == "2026-12-06T00:00:00Z"
    assert record["details"]["completed_wal_segments"] == 3
    assert record["details"]["restored_database_count"] == 4


def test_evidence_emitter_assigns_file_to_configured_host_owner(tmp_path, monkeypatch):
    emitter = _load_emitter()
    calls = []
    monkeypatch.setattr(emitter, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(emitter.os, "chown", lambda path, uid, gid: calls.append((uid, gid)))
    monkeypatch.setenv("PITR_EVIDENCE_UID", "1234")
    monkeypatch.setenv("PITR_EVIDENCE_GID", "2345")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(EMITTER_PATH),
            "--sha",
            "390709919041699da98cfa13d2b9c86f2d0815f0",
            "--drill-id",
            "test-drill",
            "--tested-at",
            "2026-12-06T00:00:00Z",
            "--target-time",
            "2026-12-06T00:00:00Z",
            "--wal-segment-count",
            "3",
            "--database-count",
            "4",
            "--evidence-hash",
            "a" * 64,
            "--restore-verified",
            "--wal-archive-verified",
        ],
    )

    emitter.main()

    assert calls == [(1234, 2345)]


def test_zpitr_compose_requires_an_explicit_dedicated_primary():
    compose = COMPOSE_PATH.read_text(encoding="utf-8")

    assert "${ZCODER_PITR_PGHOST:?" in compose
    assert "${ZCODER_PITR_NETWORK:?" in compose
    assert "${ZCODER_PITR_SECRET_SOURCE:?" in compose
    assert "${PITR_EVIDENCE_UID:?" in compose
    assert "${PITR_EVIDENCE_GID:?" in compose
    assert "PGHOST: zpostgressql" not in compose
