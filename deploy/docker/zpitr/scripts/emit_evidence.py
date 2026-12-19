#!/usr/bin/env python3
"""Generate canonical PITR qualification evidence record for ZCoder Release Gate."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

SCHEMA_VERSION = 1
EVIDENCE_DIR = Path("/app/evidence")


def main():
    parser = argparse.ArgumentParser(description="Emit PITR Evidence JSON")
    parser.add_argument("--sha", required=True, help="Release Candidate Git SHA")
    parser.add_argument("--drill-id", required=True, help="Unique Rehearsal Reference")
    parser.add_argument("--tested-at", required=True, help="UTC ISO Timestamp")
    parser.add_argument("--target-time", required=True, help="Target recovery time UTC ISO Timestamp")
    parser.add_argument(
        "--wal-segment-count", type=int, required=True, help="Number of completed WAL segments"
    )
    parser.add_argument("--database-count", type=int, required=True, help="Number of restored databases")
    parser.add_argument("--evidence-hash", required=True, help="SHA256 of backup/drill proof")
    parser.add_argument("--restore-verified", action="store_true", help="Restore verification flag")
    parser.add_argument("--wal-archive-verified", action="store_true", help="WAL archive verification flag")
    args = parser.parse_args()

    # ตรวจสอบรูปแบบข้อมูลตามข้อกำหนดของ release_gate.py
    assert re.fullmatch(r"[A-Za-z0-9._:/#-]{1,240}", args.drill_id), "Invalid drill-id"
    assert re.fullmatch(r"[a-f0-9]{64}", args.evidence_hash), "Invalid sha256 hash"
    assert args.tested_at.endswith("Z"), "Timestamp must be UTC ending in Z"
    assert args.target_time.endswith("Z"), "Target time must be UTC ending in Z"

    if not args.restore_verified or not args.wal_archive_verified:
        print("ERROR: Restore and WAL archive must be verified", file=sys.stderr)
        sys.exit(2)

    record = {
        "schema": SCHEMA_VERSION,
        "sha": args.sha,
        "environment": "local",
        "qualified_for_production": False,
        "wal_archive_verified": args.wal_archive_verified,
        "restore_drill_passed": args.restore_verified,
        "tested_at": args.tested_at,
        "evidence_ref": f"ZPITR-REHEARSAL/{args.drill_id}",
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
    out_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
    out_file.chmod(0o600)

    # Apply ownership if environment variables are set
    uid = os.environ.get("PITR_EVIDENCE_UID")
    gid = os.environ.get("PITR_EVIDENCE_GID")
    if uid and gid:
        try:
            os.chown(out_file, int(uid), int(gid))
        except Exception:
            pass  # Ignore permission errors in test environments

    print(f"[zPITR-EMITTER] Successfully written evidence to: {out_file}")


if __name__ == "__main__":
    main()
