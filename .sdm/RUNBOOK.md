# دليل التشغيل والاستخدام الموثّق — Verified Operations Runbook (`v1.6.0`)

> للدليل التفصيلي الشامل للمستخدم النهائي (شرح كل شاشة وزر وميزة خطوة بخطوة): راجع [`USER_GUIDE.md`](../USER_GUIDE.md).

## 1) المتطلبات الأساسية | Prerequisites
- **Python:** `3.12+`
- **PostgreSQL:** `16+` مع إضافة `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector;`)
- **مكتبات النظام لـ WeasyPrint PDF:** `libpango-1.0-0`, `libpangocairo-1.0-0`, `libcairo2`

## 2) التشغيل الفوري عبر Docker Compose | One-Command Docker Compose `[STATICALLY_VERIFIED @ 60a59fa]`
```bash
docker compose up --build
```
يقوم `docker-compose.yml` تلقائياً بتشغيل `pgvector/pgvector:pg16` وتنفيذ [`infra/postgres/init-roles.sql`](../infra/postgres/init-roles.sql) لإنشاء الأدوار الثلاثة (`app_owner`, `app_user NOBYPASSRLS`, `app_admin`) ثم تشغيل `aifw db-upgrade` وخادم FastAPI على المنفذ `8090`.

## 3) التثبيت المحلي وتجهيز البيئة `[VERIFIED @ 60a59fa]`
```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
```
متغيرات البيئة الأساسية (راجع `.env.example` — لا تحفظ أسراراً حقيقية داخل Git):
- `DATABASE_OWNER_URL`: دور المالك لترقيات Alembic DDL
- `DATABASE_URL`: دور التشغيل (`NOSUPERUSER NOBYPASSRLS`)
- `DATABASE_ADMIN_URL`: دور لوحة `/admin` المعزولة
- `JWT_SECRET` (32+ حرفاً في الإنتاج) و`FERNET_MASTER_KEY`

## 4) ترقية قواعد البيانات وتأسيس أول شركة وتعبئة بيانات التجربة `[VERIFIED @ 1.6.0a1]`
```bash
.venv/bin/aifw db-upgrade

# تأسيس أول شركة ومدير من الطرفية مباشرة:
.venv/bin/aifw bootstrap --org-slug demo --org-name "Demo Corp" --admin-email admin@demo.local --admin-name "Admin" --admin-password "ChangeMe#2026"

# تفعيل بيانات المبيعات الذكية الجاهزة (Idempotent — يتطلب وجود org_slug=demo وadmin@demo.local أولاً)
set -a && source .env && set +a
.venv/bin/python scripts/seed_ai_sales_demo.py
# أو داخل Docker Compose:
# docker compose exec app python scripts/seed_ai_sales_demo.py
```

## 5) تجميع ملفات الترجمة وتشغيل بوابة الجودة `[VERIFIED @ 1.6.0a1 — 2026-12-31]`
```bash
# لإعداد قاعدة بيانات الاختبار المعزولة محلياً (ملف .env.test مستبعد من Git):
# TEST_DATABASE_OWNER_URL=postgresql+psycopg://<owner>:<password>@127.0.0.1:5432/ai_first_platform_test
# TEST_DATABASE_URL=postgresql+psycopg://ai_first_app_user:ai_first_test_pw@127.0.0.1:5432/ai_first_platform_test

.venv/bin/pybabel compile -d framework/i18n/locales
.venv/bin/pybabel compile -d modules/ai_sales/locales
make check
make test-cov   # لقياس التغطية (الخط الأساسي: 76%)
make lock       # لتحديث requirements.lock بعد تعديل الاعتماديات
```
ينفّذ `ruff check` (`0` أخطاء) + `mypy` (`82` ملفاً، `0` أخطاء) + `lint-imports` (`3/3` عقود) + `pytest` (**`47 passed`، تغطية `76%`** — السجل: [`.sdm/evidence/20261231-phase0-hardening-make-check-cov.log`](./evidence/20261231-phase0-hardening-make-check-cov.log)).

## 6) تشغيل السيرفر المحلي وحسابات التجربة والروابط الحية `[VERIFIED @ 60a59fa]`
```bash
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090
```

### حسابات التجربة في قاعدة البيانات المحلية (`ai_first_platform_dev`)
| البريد | كلمة المرور (تطوير فقط) | الصلاحية | الشركات المسموحة |
| :--- | :--- | :--- | :--- |
| `admin@demo.local` | `Admin#2026` | `Superadmin` + `tenant_admin` | `demo` (`tenant_admin`)، `branch-riyadh` (`manager`) |
| `manager@demo.local` | `Manager#2026` | `manager` | `demo` (`manager`)، `branch-riyadh` (`viewer`) |
| `member@demo.local` | `Member#2026` | `member` | `demo` (`member`) |

### الروابط التشغيلية المباشرة
- **فحص الصحة (Health):** `http://127.0.0.1:8090/health`
- **تسجيل الدخول:** `http://127.0.0.1:8090/auth/login`
- **لوحة الإدارة العليا المعزولة (Superadmin):** `http://127.0.0.1:8090/admin`
- **مقصورة قيادة المبيعات الذكية:** `http://127.0.0.1:8090/app/ai-sales-dashboard`
- **استوديو الحملات والورك فلو (8 مراحل + كانبان/قائمة):** `http://127.0.0.1:8090/app/ai-sales-studio`
- **العملاء والصفقات 360° (Kanban & List + Odoo 19 Push + PDF):** `http://127.0.0.1:8090/app/ai-sales?view=kanban`
- **مركز الموافقات الموحّد (HITL):** `http://127.0.0.1:8090/app/ai-sales-approvals`
- **صندوق الوارد الذكي (Inbox):** `http://127.0.0.1:8090/app/ai-sales-inbox`
- **عقل الوكيل، مكتبة المستندات، الميزات، وخزنة المفاتيح:** `http://127.0.0.1:8090/app/ai-sales-settings`
- **إدارة المستخدمين وسجل التدقيق ومفاتيح API:** `/app/users` · `/app/audit-logs` · `/app/api-keys`
- **جهات الاتصال (Demo)، الأتمتة، والمهام المجدولة:** `/app/contacts?view=list&group_by=stage` · `/app/automations` · `/app/jobs`
- **توثيق OpenAPI التفاعلي:** `http://127.0.0.1:8090/docs`

## 7) توليد وحدة أعمال جديدة | Scaffold a New Module
```bash
.venv/bin/aifw new-module my_module --title-ar "وحدتي" --title-en "My Module" --path my-module
.venv/bin/aifw db-upgrade
```
