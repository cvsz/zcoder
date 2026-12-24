# รายงานตรวจสอบ ZCoder และงานก่อนปล่อยรุ่น

ตรวจสอบวันที่ 25 ธันวาคม 2026 (เวลาไทย) จาก `main` commit `ad1d836b9d8d7b0787622c7d93540ccebfe8891a` (PR #284 merge แล้ว) เวอร์ชันซอร์ส 1.60.9 ยังไม่ใช่การรับรอง production.

## หลักฐานที่ตรวจสอบ

- GitHub Actions บน PR #284 ผ่าน 8 workflows; หลัง merge push workflows บน SHA ใหม่ผ่านครบ 7 workflows แล้ว (CI, Security, CodeQL, Helm, SDK, Reproducibility, Release Gate report).
- local clean checkout: `uv lock --check` / locked dependencies; `ruff check .` ผ่าน; build wheel และ sdist สำเร็จ; CLI จาก wheel แสดง 1.60.9; base wheel ไม่ติดตั้ง Pillow.
- พบ base wheel เรียก `zcoder --rag-list --rag-tenant ci-smoke` ไม่สำเร็จเพราะ NumPy ไม่ได้ประกาศเป็น runtime dependency โดยตรง. มี patch แยกสำหรับแก้ manifest, lockfile และ isolated-wheel regression check; ต้องตรวจ PR และ hosted CI ก่อนรวม.
- `python scripts/release_gate.py --check` exit 1: `VERSION_INTEGRITY`, `TEST_ACCOUNTING`, `PITR`, `SECURITY`, `FINAL` ยัง UNKNOWN. Release Gate ที่ทำงาน report mode ไม่ใช่ production qualification.

## งานก่อน release (เรียงลำดับ)

1. ยืนยัน CI ของ main และ PR ที่เหลือบน exact candidate; ห้ามลดมาตรฐาน checks. #283 มี 7 merge conflicts และรวมโค้ดเก่าเกินขอบเขตรายงาน จึงเสนอรายงานฉบับนี้จาก main โดยไม่ย้อนทับ source. #280/#281 ต้องให้ Dependabot ปรับฐาน/ตรวจ CI และผู้ตรวจอิสระอนุมัติก่อน merge.
2. รวมเฉพาะ patch ที่ผ่าน review, signed commit และ required checks; ยืนยัน wheel CLI, RAG และ software supply-chain evidence อีกครั้งบน candidate สุดท้าย.
3. Operations ต้องทดสอบ production WAL continuity, isolated recovery, application data validation และจัดทำหลักฐาน schema v2 สำหรับ SHA สุดท้ายผ่าน `ZCODER_PITR_EVIDENCE_JSON` ตาม [GitHub Governance](docs/operations/GITHUB-GOVERNANCE.md) และ [DR rehearsal](docs/operations/dr-rehearsal.md). ห้ามใช้ local drill เป็น production evidence หรือ commit evidence ใน SHA ที่กำลังรับรอง.
4. หลัง hosted checks ครบ ให้ใช้ `scripts/import_release_evidence.py --await` และ `scripts/release_gate.py --check` ผ่านตามจริงก่อน tag/release. การสร้าง bundle ในเครื่องไม่ใช่การ publish.
5. ตรวจสอบ PyPI Trusted Publisher: repository `cvsz/zcoder`, workflow `zcoder-pypi.yml`, environment `pypi`; ห้าม publish เพื่อทดลอง. ตรวจ optional PPTX security advisory ก่อนเปิดใช้งาน และทวน external integration ที่ใช้งานจริงโดยไม่เปิดเผย credential.

ผลนี้จำกัดเฉพาะหลักฐานข้างต้น ไม่ได้ยืนยันว่า production backup, external integrations หรือ final release ผ่านแล้ว.

## ข้อมูลเพิ่มเติมวันที่ 25 ธันวาคม 2026

รายงานด้านบนเป็นหลักฐานของ baseline เดิม ต่อมา main รวม #289 (แก้ชื่อไฟล์ที่ Windows checkout ไม่ได้), #288 (ระบบตรวจ PR แบบอ่านเท่านั้น), #290 (แก้จังหวะ SQLite lease และตรวจ claim generation ทั้งการต่ออายุและปิดงาน) และ #285 (เพิ่ม NumPy เป็น runtime dependency และทดสอบ RAG จาก base wheel แบบแยก environment) ถึง commit 2a3c12129342556914f77cf2f23384a731819058 แล้ว ปัญหาเริ่มต้น RAG เดิมได้รับการแก้ไข โดยทดสอบ wheel ของ candidate บน Python 3.13 แบบแยก environment แล้ว ทั้งคำสั่ง version และ RAG-list ทำงานได้ โดย Pillow ยังเป็น optional dependency ระบบ worker ปฏิเสธ lease generation เก่าแม้ใช้ worker ID ซ้ำ และยืนยันการ checkout บน Windows จริงของ candidate #289 แล้ว ผลเหล่านี้ไม่ใช่การรับรอง production: ยังต้องยืนยัน hosted checks บน exact final candidate, independent review, production PITR evidence และ release gates ตามรายการด้านบน งาน installer ต้องแยกจาก PR เอกสารฉบับนี้
