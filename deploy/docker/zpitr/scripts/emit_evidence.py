#!/usr/bin/env python3
"""Generate canonical PITR qualification evidence record for ZCoder Release Gate."""

import argparse
import json
import os
import re
from pathlib import Path

SCHEMA_VERSION = 1
EVIDENCE_DIR = Path(os.environ.get("PITR_EVIDENCE_DIR", "/app/evidence"))


def main():
    parser = argparse.ArgumentParser(description="Emit PITR Evidence JSON")
    parser.add_argument("--sha", required=True, help="Release Candidate Git SHA")
    parser.add_argument("--drill-id", required=True, help="Unique Rehearsal Reference")
    parser.add_argument("--tested-at", required=True, help="UTC ISO Timestamp")
    parser.add_argument("--target-time", required=True, help="UTC recovery target timestamp")
    parser.add_argument("--wal-segment-count", required=True, type=int)
    parser.add_argument("--database-count", required=True, type=int)
    parser.add_argument("--evidence-hash", required=True, help="SHA256 of backup/drill proof")
    parser.add_argument(
        "--restore-verified",
        action="store_true",
        required=True,
        help="Set only after the isolated PostgreSQL recovery reached the requested target",
    )
    parser.add_argument(
        "--wal-archive-verified",
        action="store_true",
        required=True,
        help="Set only after required WAL segments were present and replayed successfully",
    )
    args = parser.parse_args()

    # ตรวจสอบรูปแบบข้อมูลตามข้อกำหนดของ release_gate.py
    assert re.fullmatch(r"[A-Za-z0-9._:/#-]{1,240}", args.drill_id), "Invalid drill-id"
    assert re.fullmatch(r"[a-f0-9]{64}", args.evidence_hash), "Invalid sha256 hash"
    assert args.tested_at.endswith("Z"), "Timestamp must be UTC ending in Z"
    assert args.target_time.endswith("Z"), "Target time must be UTC ending in Z"
    assert args.wal_segment_count > 0, "At least one completed WAL segment is required"
    assert args.database_count > 0, "At least one restored database is required"
    assert re.fullmatch(r"[a-f0-9]{40}", args.sha), "Invalid candidate SHA"

    record = {
        "schema": SCHEMA_VERSION,
        "sha": args.sha,
        "environment": "local",
        "qualified_for_production": False,
        "wal_archive_verified": True,
        "restore_drill_passed": True,
        "tested_at": args.tested_at,
        "evidence_ref": f"ZPITR-LOCAL/{args.drill_id}",
        "evidence_sha256": args.evidence_hash,
        "details": {
            "wal_source": "synthetic-local-test-cluster",
            "restore_target": "isolated-sandbox",
            "method": "pg_receivewal+basebackup",
            "target_time": args.target_time,
            "completed_wal_segments": args.wal_segment_count,
            "restored_database_count": args.database_count,
        },
    }

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    out_file = EVIDENCE_DIR / f"pitr-local-drill-{args.sha[:8]}.json"
    temporary_file = out_file.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
    temporary_file.chmod(0o600)
    evidence_uid = os.environ.get("PITR_EVIDENCE_UID")
    evidence_gid = os.environ.get("PITR_EVIDENCE_GID")
    if evidence_uid is not None or evidence_gid is not None:
        if (
            not evidence_uid
            or not evidence_gid
            or not evidence_uid.isdecimal()
            or not evidence_gid.isdecimal()
        ):
            temporary_file.unlink(missing_ok=True)
            raise ValueError("PITR_EVIDENCE_UID and PITR_EVIDENCE_GID must both be numeric")
        try:
            os.chown(temporary_file, int(evidence_uid), int(evidence_gid))
        except OSError:
            temporary_file.unlink(missing_ok=True)
            raise
    temporary_file.replace(out_file)
    print(f"[zPITR-EMITTER] Successfully written evidence to: {out_file}")


if __name__ == "__main__":
    main()
