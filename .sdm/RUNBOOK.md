# دليل التشغيل والاستخدام الموثّق — Verified Operations Runbook (`v1.5.1`)

## 1) المتطلبات الأساسية | Prerequisites
- **Python:** `3.12+`
- **PostgreSQL:** `16+` مع إضافة `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector;`)
- **مكتبات النظام لـ WeasyPrint PDF:** `libpango-1.0-0`, `libpangocairo-1.0-0`, `libcairo2`

## 2) التشغيل الفوري عبر Docker Compose | One-Command Docker Compose
```bash
docker compose up --build
```
يقوم `docker-compose.yml` تلقائياً بتشغيل `pgvector/pgvector:pg16` وتنفيذ [`infra/postgres/init-roles.sql`](../infra/postgres/init-roles.sql) لإنشاء الأدوار الثلاثة (`app_owner`, `app_user NOBYPASSRLS`, `app_admin`) ثم تشغيل `aifw db-upgrade` وخادم FastAPI على المنفذ `8090`.

## 3) التثبيت المحلي وتجهيز البيئة `[VERIFIED @ 80dcc1a]`
```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
```
متغيرات البيئة الأساسية (راجع `.env.example`):
- `DATABASE_OWNER_URL`: دور المالك لترقيات Alembic DDL
- `DATABASE_URL`: دور التشغيل (`NOSUPERUSER NOBYPASSRLS`)
- `DATABASE_ADMIN_URL`: دور لوحة `/admin` المعزولة
- `JWT_SECRET` (32+ حرفاً في الإنتاج) و`FERNET_MASTER_KEY`

## 4) ترقية قواعد البيانات (النواة + كل الوحدات) `[VERIFIED @ 80dcc1a]`
```bash
.venv/bin/aifw db-upgrade
```

## 5) تجميع ملفات الترجمة وتشغيل بوابة الجودة `[VERIFIED @ v1.6.0]`
```bash
.venv/bin/pybabel compile -d framework/i18n/locales
.venv/bin/pybabel compile -d modules/ai_sales/locales
make check
```
ينفّذ `ruff check` + `mypy` + `lint-imports` + `pytest -v` (**45 passed**: الوحدة + التكامل + حارس `FORCE RLS` + CSRF + i18n + WeasyPrint PDF + `modules/ai_sales` Studio/Vault/RAG ACL).

## 6) تشغيل السيرفر المحلي والروابط الحية `[VERIFIED @ v1.6.0]`
```bash
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090
```
- **فحص الصحة (Health):** `http://127.0.0.1:8090/health`
- **مقصورة قيادة المبيعات الذكية:** `http://127.0.0.1:8090/app/ai-sales-dashboard`
- **استوديو الحملات والورك فلو (8 مراحل + كانبان/قائمة):** `http://127.0.0.1:8090/app/ai-sales-studio`
- **العملاء والصفقات 360° (Kanban & List + Odoo 19 Push):** `http://127.0.0.1:8090/app/ai-sales?view=kanban`
- **مركز الموافقات الموحّد (HITL):** `http://127.0.0.1:8090/app/ai-sales-approvals`
- **صندوق الوارد الذكي (Inbox):** `http://127.0.0.1:8090/app/ai-sales-inbox`
- **عقل الوكيل، مكتبة المستندات، الميزات، وخزنة المفاتيح:** `http://127.0.0.1:8090/app/ai-sales-settings`
- **تعبئة بيانات الديمو لـ AI Sales:** `.venv/bin/python scripts/seed_ai_sales_demo.py`
- **جهات الاتصال (Demo):** `http://127.0.0.1:8090/app/contacts?view=list&group_by=stage`
- **قواعد الأتمتة والمهام المجدولة:** `http://127.0.0.1:8090/app/automations` · `http://127.0.0.1:8090/app/jobs`
- **لوحة الإدارة المعزولة (Superadmin):** `http://127.0.0.1:8090/admin`
- **توثيق OpenAPI التفاعلي:** `http://127.0.0.1:8090/docs`

## 7) توليد وحدة أعمال جديدة | Scaffold a New Module
```bash
.venv/bin/aifw new-module my_module --title-ar "وحدتي" --title-en "My Module" --path my-module
.venv/bin/aifw db-upgrade
```
