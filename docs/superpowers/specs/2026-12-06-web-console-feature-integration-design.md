# แบบออกแบบการเชื่อมฟีเจอร์ Web Console

## เป้าหมาย

ทำให้ฟีเจอร์ที่มีอยู่ของ ZCoder Web Console เชื่อมกับ backend ได้จริง ได้แก่ เชื่อมต่อ API, โหลดโมเดลและความสามารถ, ตรวจ/ควบคุม model server, สนทนาแบบ streaming และ non-streaming, บันทึกค่าเริ่มต้นของงาน, ดาวน์โหลด model artifact เมื่อผู้ใช้สั่ง, ดูรายงาน runtime และสร้าง/เปิด/ลบ session โดยคง FastAPI adapter ที่ใช้ CLI core และคง inference แบบ local-only

## สิ่งที่ต้องทำ

- แก้การประกอบ URL ของ API และรองรับ preflight ที่มี Bearer token เฉพาะ origin ที่อนุญาต
- ทำปุ่ม connection, theme, session, chat และ model server ให้ใช้งานได้
- เชื่อมหน้าจอกับ endpoint สำหรับ config, model download และ admin reports แบบอ่านอย่างเดียว
- รายงาน metrics, provider และ hardware ตามข้อมูลจริง หรือแสดง `unknown` เมื่อวัดไม่ได้
- เก็บ API key ในหน่วยความจำของหน้าเว็บเท่านั้น และเก็บเฉพาะ URL กับค่าหน้าจอที่ไม่ใช่ความลับใน local storage
- คง SQLite session store และข้อกำหนด auth สำหรับการเปลี่ยนแปลงข้อมูล
- ปรับเอกสาร Web Console ให้ตรงกับ implementation

## ขอบเขตที่ไม่ทำ

- ไม่เปลี่ยนเป็น React/Vue, ไม่แทนที่ CLI core, ไม่เพิ่มระบบยืนยันตัวตนหรือ tenant ใหม่, ไม่เปิดบริการสู่สาธารณะ และไม่เพิ่ม hosted inference
- ไม่สร้างหน้าเว็บใหม่ให้ทุก subsystem ของ CLI/API ที่ไม่เกี่ยวกับ Web Console ปัจจุบัน

## ข้อจำกัด

- ทำงานเฉพาะ `/home/cvsz/zcoder` และรักษา dirty work ที่มีอยู่
- inference ใช้ loopback เท่านั้น
- CORS ใช้ exact-origin allowlist และใช้ Bearer auth ตามค่าที่ตั้งไว้
- tests ต้องไม่เรียก model จริง และให้ใช้ dependencies ที่ควบคุมได้

## แนวทาง

1. **ซ่อมเส้นทางฟีเจอร์เดิม (เลือกใช้):** คง vanilla JavaScript กับ FastAPI แล้วแก้ route, handler และ security contract ที่เสีย วิธีนี้เสี่ยงย้ายระบบต่ำและแก้ปัญหาที่มีใน UI โดยตรง
2. **เปลี่ยน frontend framework:** เพิ่ม dependency และภาระ build โดยไม่ได้แก้สัญญา API ที่ผิดอยู่
3. **เปิด enterprise API ทั้งหมดใน console:** ขยายขอบเขตเกิน UI ปัจจุบัน และต้องออกแบบ auth, tenant และ workflow เพิ่ม

## แบบที่เลือก

ตัวช่วยเรียก API จะจัด path ให้อยู่ใต้ `/api`, แนบ Bearer key ที่เก็บในหน่วยความจำทั้ง JSON และ streaming requests, แปล error อย่างสม่ำเสมอ และไม่บันทึก key ลง storage ส่วน CORS จะอนุญาต `Authorization` เฉพาะ origin ที่กำหนดไว้ UI จะใช้ native dialog โดยไม่พึ่ง jQuery/Bootstrap runtime ที่ไม่ได้โหลด, ใช้ element ID ไม่ซ้ำ, และเชื่อมปุ่มบันทึก/ล้าง connection, theme, session, model-sector, config, download และ reports ให้ครบ Model/session IDs จะ encode ก่อนใส่ใน path และข้อมูลจาก server จะแสดงเป็น text ที่ปลอดภัย SQLite และ local model routing เดิมยังเป็นแหล่งข้อมูลหลัก รายงาน admin จะไม่อ้างว่ามี worker, task, provider health หรือ hardware capacity หากไม่มีหลักฐาน runtime

## เกณฑ์รับงาน

- Endpoint เดิมยังตรวจ auth และ loopback inference
- Preflight ที่มี `Content-Type` กับ `Authorization` ผ่านเฉพาะ origin ที่อนุญาต
- UI เรียก `/api/...` โดยไม่ซ้ำ prefix และทุกปุ่มที่แสดงมี handler
- การเปลี่ยน session และ model server แนบ Bearer token โดยไม่บันทึก token
- backend tests, frontend contract/static checks และ browser smoke ผ่าน พร้อมเอกสารตรงกับ feature และ security boundary
