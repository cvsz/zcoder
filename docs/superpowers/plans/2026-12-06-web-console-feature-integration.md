# แผนเชื่อมฟีเจอร์ Web Console

> **สำหรับผู้ปฏิบัติงาน:** ใช้ skill `executing-plans` และทำเครื่องหมายแต่ละขั้นเมื่อเสร็จ

**เป้าหมาย:** ซ่อมและตรวจฟีเจอร์ที่ Web Console เชื่อมกับ backend ได้แก่ chat, model, session, config, model download และ runtime reports

**สถาปัตยกรรม:** คง vanilla JavaScript และ FastAPI adapter เดิม ใช้ SQLite เป็น session store และใช้ local inference ผ่าน loopback เท่านั้น

**เครื่องมือ:** Python 3.12+, FastAPI, Pydantic, vanilla JavaScript, HTML/CSS, pytest

**แบบออกแบบ:** `docs/superpowers/specs/2026-12-06-web-console-feature-integration-design.md`

## ข้อกำหนดร่วม

- ทำงานเฉพาะ `/home/cvsz/zcoder` และรักษา dirty files ที่มีอยู่
- ห้ามเพิ่ม hosted inference; local inference ต้องใช้ loopback
- CORS ต้องเป็น exact-origin allowlist และเก็บ Bearer credential ใน memory ของหน้า
- คง backend routes, SQLite sessions, CLI core และ auth checks เดิม

## จุดที่ต้องตรวจ

- คำขอ mutation ที่ไม่มีสิทธิ์ต้องถูกปฏิเสธ: ตรวจ auth header ของ chat/session/model control
- Preflight ที่มี Bearer token ต้องผ่านเฉพาะ origin ที่กำหนด: ตรวจ origin ที่อนุญาตและ origin อื่น
- streaming ที่ผิดพลาดต้องคืน error และปลด busy state: ตรวจ request failure
- session ID ที่มีอักขระพิเศษต้องไม่เปลี่ยน route: encode ID ใน URL path
- key และ prompt ห้ามลง local storage หรือ HTML ที่ไม่ escape: ตรวจ storage contract และ rendering

---

### งานที่ 1: สัญญา CORS ของ backend

**ไฟล์:**
- แก้ `webapp/backend/server.py`
- แก้ `tests/unit/test_webapp_local_security.py`

**Interface:** คง `parse_cors_origins` และ bearer auth เดิม พร้อมอนุญาต `Authorization` เฉพาะ origin ที่กำหนด

- [x] เพิ่ม regression check ว่า allowed headers มี Bearer auth และ origin ที่ไม่อนุญาตยังถูกปฏิเสธ
- [x] รัน tests ก่อนแก้และเห็น case `Authorization` ล้มเหลว
- [x] เพิ่ม `Authorization` ในรายการ CORS headers
- [x] รัน focused tests หลังแก้

### งานที่ 2: Frontend และ feature endpoints

**ไฟล์:**
- แก้ `webapp/frontend/app.js`, `webapp/frontend/index.html`, `webapp/frontend/style.css`
- แก้ `webapp/backend/server.py`, `src/zcoder/config/settings.py`, `Makefile`
- เพิ่ม/แก้ `tests/unit/test_webapp_frontend.py`, `tests/unit/test_webapp_features.py`, `tests/unit/test_config.py`, `tests/e2e/test_webapp_server.py`

**Interface:** ใช้ backend routes `/api/...` ปัจจุบัน รักษา JSON response ที่มีผู้ใช้อยู่ และตรวจ input ก่อนเขียน config หรือดาวน์โหลดไฟล์

- [x] เพิ่ม frontend/backend regressions สำหรับ route path, storage, IDs, handlers, config, reports และ download limits
- [x] รัน checks ก่อนแก้และยืนยันว่าปัญหาปรากฏจริง
- [x] แก้ API prefix, bearer key สำหรับ JSON/SSE, native dialog, controls, sessions, model sectors, persisted defaults, model download และ admin reports
- [x] ทำให้ metrics แสดง unknown เมื่อไม่มีข้อมูล และตัดการโฆษณา hosted provider ที่ไม่รองรับใน local console
- [x] จำกัด model download ไว้ 100 GiB, ตรวจ public URL/redirect และลบไฟล์บางส่วนเมื่อผิดพลาด
- [x] ปฏิเสธ `0.0.0.0` เป็น model inference address และ bind Web Console ที่ `0.0.0.0` สำหรับ Windows 11 + WSL2 พร้อม Host allowlist
- [x] อัปเกรด UI เป็น AdminLTE 4.10.4 / Bootstrap 5.3 และรองรับการตั้งค่า `max_tokens` ใน config, chat และ task queue
- [x] encode IDs, render server data ด้วย text nodes และตรวจ JavaScript syntax

### งานที่ 3: เอกสารและตรวจรวม

**ไฟล์:**
- แก้ `webapp/README.md` และ `README.md`
- เพิ่ม design/plan ภาษาไทยใน `docs/superpowers/`

- [x] ปรับเอกสารเรื่อง API, session persistence, key storage, local-only, CORS และ admin data availability
- [x] รัน focused web/auth/config/provider tests, Ruff, Black และ JS syntax
- [x] browser smoke บน local server: Chromium โหลด console และส่ง streaming chat ผ่าน `zcoder-flash` ได้ คำตอบแสดงในหน้า, busy state ถูกปลด และ session อยู่ใน SQLite
- [x] ตรวจ final diff, `git diff --check` และ high-confidence secret patterns ใน changed files
- [ ] release/hosted checks และ signed commit/push รอการตรวจ exact diff, independent review และ repository gates

ข้อจำกัดที่ตรวจพบ: Web Console ยังไม่มี durable task queue; metrics แสดงจำนวน task/worker เป็น unknown ตามจริง ส่วน local non-streaming และ streaming inference ผ่าน Ollama loopback จริงแล้ว
