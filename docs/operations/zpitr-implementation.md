# สถาปัตยกรรมและการติดตั้งระบบ zPITR (Point-in-Time Recovery Enterprise Implementation)

**เอกสาร:** แผนและคู่มือการออกแบบ ติดตั้ง และตรวจสอบระบบ zPITR สำหรับ ZCoder / zWorkforce  
**วันที่ประเมิน:** 4 พฤศจิกายน 2026  
**สถานะ:** Implementation Specification & Operational Runbook  
**เป้าหมาย:** Enterprise Production Grade (RPO < 5 นาที, RTO < 30 นาที, Evidence-backed Release Gate PASS)

---

## 1. บทนำและวัตถุประสงค์ (Executive Summary & Mission)

ระบบ **zPITR** ถูกออกแบบขึ้นเพื่อแก้ปัญหาช่องว่างด้านความพร้อมใช้งานและการกู้คืนข้อมูลของฐานข้อมูล PostgreSQL 16 (ทั้งบน Docker `zpostgressql` และ Remote Environment `zwslcore`) เพื่อให้บรรลุเป้าหมายสำคัญ 2 ประการ:

1. **Enterprise Operational Durability**:
   - การสำรองข้อมูลระดับฐานข้อมูลอย่างต่อเนื่อง (Continuous WAL Streaming & Archiving) ควบคู่กับ Periodical Base Backups
   - ความสามารถในการกู้คืนย้อนเวลาไปยังเสี้ยววินาทีก่อนเกิดข้อผิดพลาด (Point-in-Time Recovery) ด้วยเป้าหมาย RPO (Recovery Point Objective) ใกล้ศูนย์ และ RTO (Recovery Time Objective) ต่ำกว่า 30 นาที
2. **Release Governance & Audit Compliance**:
   - ตอบสนองข้อกำหนดของ **Production Release Gate** ใน `src/zcoder/services/release_gate.py` ซึ่งต้องการหลักฐานการทำ Restore Drill และ WAL Archive Verification ผูกกับ Candidate Git SHA ล่าสุด (`f7de74125291232d4dce137b22c3629f9fac108c`) เพื่อยกระดับสถานะจาก `UNKNOWN (E0)` เป็น `PASS (E4)`

---

## 2. ภาพรวมสถาปัตยกรรม (System Architecture)

ระบบ `zPITR` ทำงานเป็นอิสระในรูปแบบ Containerized Sidecar / Dedicated Service โดยไม่กระทบต่อประสิทธิภาพการประมวลผลหลักของแอปพลิเคชัน

```mermaid
flowchart TD
    subgraph PrimaryNetwork ["zpostgressql_network (Docker Network)"]
        direction TB
        subgraph PrimaryDB ["zpostgressql Container (PostgreSQL 16)"]
            PGCore["PostgreSQL 16 Engine"]
            WALEngine["WAL Generator (wal_level=replica)"]
            PGCore --> WALEngine
        end

        subgraph zPITRContainer ["zPITR Service (Dedicated Container)"]
            WALReceiver["pg_receivewal daemon<br/>(Continuous Real-time Streaming)"]
            BaseBackupRunner["BaseBackup Cron/Daemon<br/>(pg_basebackup / pg_dump)"]
            DrillOrchestrator["Restore Drill Orchestrator<br/>(Non-destructive Verification)"]
            EvidenceEmitter["Release Evidence Emitter<br/>(docs/evidence/*.json)"]
            
            BaseBackupRunner --> DrillOrchestrator
            WALReceiver --> DrillOrchestrator
            DrillOrchestrator --> EvidenceEmitter
        end

        subgraph TestEnvironment ["Isolated Test Sandbox"]
            IsolatedPG["zpostgressql-drill Container<br/>(Target for Replay & Verify)"]
        end
    end

    subgraph StorageVolumes ["Durable Storage Volumes"]
        WALVol[("Volume: zpitr_wal_archive")]
        BaseVol[("Volume: zpitr_base_backups")]
    end

    WALEngine -- "Streaming Replication Connection" --> WALReceiver
    PGCore -- "Base Snapshot Extraction" --> BaseBackupRunner
    
    WALReceiver --> WALVol
    BaseBackupRunner --> BaseVol
    
    DrillOrchestrator -- "1. Deploy Snapshot & WAL" --> IsolatedPG
    DrillOrchestrator -- "2. Trigger Replay & Check Sentinels" --> IsolatedPG
    EvidenceEmitter -- "Export Verified Evidence" --> Gate["Production Release Gate<br/>scripts/release_gate.py"]
```

---

## 3. องค์ประกอบสำคัญของระบบ (Core Components)

### 3.1 Streaming WAL Receiver (`pg_receivewal`)
- ทำหน้าที่เป็น Streaming Standby Client เชื่อมต่อผ่าน PostgreSQL Replication Protocol ไปยัง primary ที่กำหนดอย่างชัดเจน
- เขียน WAL ที่ได้รับลงใน `zpitr_wal_archive` local volume; service ไม่ส่งข้อมูลไป external storage ด้วยตัวเอง
- ค่า RPO production ขึ้นกับ archive lag และการ monitor จริง จึงยังไม่ยืนยันจาก local test

### 3.2 Base Backup Manager
- สร้าง Full Physical Snapshot เมื่อผู้ดูแลเรียก `run_basebackup.sh` ผ่าน `pg_basebackup`
- ตรวจ SHA-256 ของไฟล์สำรอง
- ปัจจุบันไม่มี scheduler, external object storage, retention policy หรือการส่ง backup ออกจาก Docker volume โดยอัตโนมัติ

### 3.3 Local Restore Drill Orchestrator
- กู้คืน backup ใน temporary directory ที่แยกจาก application traffic
- ตรวจว่า PostgreSQL หยุด replay ณ recovery target และอ่าน database catalog ได้
- local drill นี้ไม่ตรวจ application sentinel records และไม่ยืนยัน production archive, retention, RPO หรือ RTO

### 3.4 Evidence Generation Engine
- `emit_evidence.py` สร้าง local-only record ที่ `docs/evidence/pitr-local-drill-<SHA>.json`
- record ระบุ `environment: local` และ `qualified_for_production: false`; release gate ไม่อ่านไฟล์นี้
- Production PITR ต้องใช้ Operations record schema v2 ใน protected `ZCODER_PITR_EVIDENCE_JSON` ตาม `docs/operations/GITHUB-GOVERNANCE.md`

---

## 4. โครงสร้างไฟล์และโค้ดของระบบ (Detailed File Specifications)

โครงสร้างโฟลเดอร์สำหรับติดตั้งใน repository:

```text
deploy/docker/zpitr/
├── Dockerfile
├── entrypoint.sh
├── scripts/
│   ├── run_basebackup.sh
│   ├── run_restore_drill.sh
│   └── emit_evidence.py
└── config/
    └── postgresql-drill.conf
```

### 4.1 `deploy/docker/zpitr/Dockerfile`

```dockerfile
FROM alpine:3.20

# ติดตั้ง PostgreSQL 16 client, runtime utilities และ Python 3 สำหรับ evidence emitter
RUN apk add --no-cache \
    postgresql16-client \
    bash \
    curl \
    jq \
    coreutils \
    gzip \
    python3 \
    py3-pip

WORKDIR /app

# จัดเตรียมโครงสร้างไดเรกทอรีจัดเก็บ
RUN mkdir -p /var/backups/wal_archive \
             /var/backups/base_backups \
             /app/evidence \
             /app/scripts \
             /app/config

COPY entrypoint.sh /app/entrypoint.sh
COPY scripts/ /app/scripts/
COPY config/ /app/config/

RUN chmod +x /app/entrypoint.sh /app/scripts/*.sh /app/scripts/*.py

VOLUME ["/var/backups/wal_archive", "/var/backups/base_backups", "/app/evidence"]

ENTRYPOINT ["/app/entrypoint.sh"]
```

---

### 4.2 `deploy/docker/zpitr/entrypoint.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail

ARCHIVE_DIR="/var/backups/wal_archive"
BASE_DIR="/var/backups/base_backups"
PASSWORD_FILE="${PGPASSWORD_FILE:-/run/secrets/zcoder_postgres_password}"

if [[ -f "$PASSWORD_FILE" ]]; then
    export PGPASSWORD
    PGPASSWORD="$(cat "$PASSWORD_FILE")"
fi

mkdir -p "$ARCHIVE_DIR" "$BASE_DIR"

echo "=========================================================="
echo "[zPITR] Starting zPITR Service for ${PGHOST}:${PGPORT}..."
echo "  Target Database: ${PGDATABASE:-zcoder_db}"
echo "  WAL Destination: ${ARCHIVE_DIR}"
echo "  Base Backup Dir: ${BASE_DIR}"
echo "=========================================================="

# ตรวจสอบการเข้าถึง Primary Database
until pg_isready -h "$PGHOST" -p "$PGPORT" -U "$PGUSER"; do
    echo "[zPITR] Waiting for PostgreSQL at ${PGHOST}:${PGPORT}..."
    sleep 2
done

echo "[zPITR] Primary PostgreSQL is ready."

# ตรวจสอบว่าโหมดคำสั่งเป็นอะไร (Default คือ continuous daemon)
CMD="${1:-daemon}"

if [[ "$CMD" == "drill" ]]; then
    echo "[zPITR] Executing on-demand restore drill..."
    exec /app/scripts/run_restore_drill.sh
elif [[ "$CMD" == "basebackup" ]]; then
    echo "[zPITR] Executing manual base backup..."
    exec /app/scripts/run_basebackup.sh
elif [[ "$CMD" == "daemon" ]]; then
    echo "[zPITR] Starting continuous WAL streaming via pg_receivewal..."
    # pg_receivewal จะเชื่อมต่อค้างไว้เพื่อรับ WAL segments แบบเรียลไทม์
    exec pg_receivewal \
        -h "$PGHOST" \
        -p "$PGPORT" \
        -U "$PGUSER" \
        -D "$ARCHIVE_DIR" \
        --synchronous \
        --verbose
else
    exec "$@"
fi
```

---

### 4.3 `deploy/docker/zpitr/scripts/run_basebackup.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="/var/backups/base_backups"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_DIR="${BASE_DIR}/base_${TIMESTAMP}"

echo "[zPITR] Initiating physical base backup into: ${TARGET_DIR}..."

pg_basebackup \
    -h "$PGHOST" \
    -p "$PGPORT" \
    -U "$PGUSER" \
    -D "$TARGET_DIR" \
    -Ft \
    -z \
    -Xs \
    -P

# คำนวณ SHA-256 สำหรับไฟล์ Base Backup
sha256sum "${TARGET_DIR}/base.tar.gz" > "${TARGET_DIR}/base.tar.gz.sha256"
echo "[zPITR] Base backup completed successfully. Checksum:"
cat "${TARGET_DIR}/base.tar.gz.sha256"
```

---

### 4.4 `deploy/docker/zpitr/scripts/run_restore_drill.sh`

สคริปต์จริงตรวจ backup/WAL ให้ครบ กู้คืนใน temporary data directory แยก
รอจน recovery pause ณ target time แล้วตรวจ catalog ก่อนหยุด PostgreSQL
ผลลัพธ์เป็น local-only record ที่ไม่สามารถปลดล็อก production release gate
ดู implementation ปัจจุบันที่
[`deploy/docker/zpitr/scripts/run_restore_drill.sh`](../../deploy/docker/zpitr/scripts/run_restore_drill.sh)

---

### 4.5 `deploy/docker/zpitr/scripts/emit_evidence.py`

The implementation writes only an unqualified local drill record. It cannot
create the Operations schema v2 record consumed by the production release gate.
See the source file and `docs/operations/GITHUB-GOVERNANCE.md` for the separate
local-record and production-attestation contracts.

---

## 5. การตั้งค่า Docker Compose (`docker-compose.zpitr.yml`)

```yaml
version: '3.8'

services:
  zpitr:
    container_name: zPITR
    build:
      context: ./deploy/docker/zpitr
      dockerfile: Dockerfile
    command: ["daemon"]
    environment:
      PGHOST: zpostgressql
      PGPORT: "5432"
      PGUSER: zcoder
      PGDATABASE: zcoder_db
      PGPASSWORD_FILE: /run/secrets/zcoder_postgres_password
      CANDIDATE_SHA: ${CANDIDATE_SHA:-f7de74125291232d4dce137b22c3629f9fac108c}
    secrets:
      - zcoder_postgres_password
    volumes:
      - zpitr_wal_archive:/var/backups/wal_archive
      - zpitr_base_backups:/var/backups/base_backups
      - ./docs/evidence:/app/evidence
    networks:
      - zpostgressql_network
    restart: unless-stopped

volumes:
  zpitr_wal_archive:
    name: zpitr_wal_archive
  zpitr_base_backups:
    name: zpitr_base_backups

networks:
  zpostgressql_network:
    external: true

secrets:
  zcoder_postgres_password:
    file: ${ZCODER_POSTGRES_SECRET_SOURCE:-${HOME}/.config/zcoder/postgresql.password}
```

---

## 6. ขั้นตอนการปฏิบัติการจริง (Operational Runbook)

### 6.1 การสั่งรัน Service ในโหมด Daemon
```bash
# 1. Build และ Start zPITR service
docker compose -f docker-compose.zpitr.yml up -d --build

# 2. ตรวจสอบสถานะการเชื่อมต่อสตรีม WAL
docker logs -f zPITR
```

### 6.2 การสั่งทำ Base Backup ด้วยตนเอง
```bash
docker exec -it zPITR /app/scripts/run_basebackup.sh
```

### 6.3 การรัน Restore Drill สำหรับ local validation
```bash
# ตั้งค่า CANDIDATE_SHA และ PITR_TARGET_TIME เป็น UTC ให้ครอบคลุมใน backup/WAL
docker compose -p zcoder-pitr -f docker-compose.zpitr.yml exec \
  -e CANDIDATE_SHA -e PITR_TARGET_TIME zpitr /app/scripts/run_restore_drill.sh

# ตรวจสอบ local-only record (ไม่ใช่ release qualification)
ls -la docs/evidence/pitr-local-drill-*.json

# รัน gate; PITR ยังคง UNKNOWN จน Operations ส่ง production record
python scripts/release_gate.py --check
```

---

## 7. เมทริกซ์การตรวจสอบความปลอดภัยและความพร้อมใช้งาน (Verification Matrix)

| หัวข้อตรวจสอบ | เกณฑ์มาตรฐาน Enterprise | ผลลัพธ์ที่รับรองโดย zPITR |
|---|---|---|
| **WAL Streaming** | Receiver connects to an explicitly configured primary | Local synthetic validation only; production target unverified |
| **RPO** | Measured from production archive lag | Not verified |
| **RTO** | Measured on isolated recovery host | Not verified |
| **Isolation of Rehearsal** | Restore sandbox separated from application traffic | Local drill uses a temporary isolated data/socket directory |
| **Credential Safety** | Password passed via secret file | Implemented; production secret handling not verified |
| **Release Gate Integration** | Exact-SHA Operations attestation schema v2 | Local emitter is unqualified; production PITR remains UNKNOWN until Ops proof exists |

---

## 8. สรุปผลและการนำไปใช้ (Conclusion)

เอกสารฉบับนี้อธิบาย implementation และขอบเขตของ **zPITR** ตามที่ตรวจสอบได้ การทดสอบ local พิสูจน์เฉพาะ recovery mechanics ใน environment ทดสอบ ไม่รับรอง production Disaster Recovery หรือ Enterprise Final Release จนกว่า Operations จะยืนยัน archive, policy และ isolated restore ตาม runbook และ release gate
