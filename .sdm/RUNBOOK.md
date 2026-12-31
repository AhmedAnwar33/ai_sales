# دليل التشغيل والاستخدام الموثّق — Verified Operations Runbook (`v1.7.0`)

> للدليل التفصيلي الشامل للمستخدم النهائي (شرح كل شاشة وزر وميزة خطوة بخطوة): راجع [`USER_GUIDE.md`](../USER_GUIDE.md) أو النسخة التفاعلية [`USER_GUIDE.html`](../USER_GUIDE.html).

## 1) المتطلبات الأساسية | Prerequisites
- **Python:** `3.12+`
- **PostgreSQL:** `16+` مع إضافة `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector;`)
- **مكتبات النظام لـ WeasyPrint PDF:** `libpango-1.0-0`, `libpangocairo-1.0-0`, `libgdk-pixbuf-2.0-0`, `libcairo2`, `libharfbuzz-subset0`

## 2) التشغيل المحلي الموحّد بأسلوب Odoo (`aifw.conf`) `[VERIFIED @ v1.7.0]`
```bash
cd /home/ahmed/projects/ai_first_platform
cp aifw.conf.example aifw.conf
chmod 600 aifw.conf
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
```
ملف `aifw.conf` مستثنى من Git ويدعم صيغة Odoo `[options]` بالكامل:
- `admin_passwd`, `http_interface`, `http_port`, `default_locale`, `demo_data`
- `addons_path = modules` (أو مسارات متعددة مفصولة بفاصلة `,`)
- `db_host = False` (`127.0.0.1`)، `db_port = False` (`5432`)، `db_name`
- `db_user` / `db_password` (دور `NOBYPASSRLS` للتشغيل اليومي) + `db_owner_user` / `db_admin_user` الاختياريين

## 3) ترقية قواعد البيانات، تعبئة الديمو، وفحص الجاهزية `[VERIFIED @ v1.7.0]`
```bash
# 1) ترقية جميع فروع Alembic (core + كل الوحدات في addons_path)
.venv/bin/aifw -c aifw.conf db-upgrade

# 2) تعبئة بيانات التجربة الكاملة (Idempotent: 2 شركات + 4 حسابات + حملات + فرص + RAG + عمال خلفية + HITL + API Key)
.venv/bin/aifw -c aifw.conf seed-demo

# 3) فحص الجاهزية الحية (PG16 + pgvector + NOBYPASSRLS + 25 جدول FORCE RLS + Alembic heads)
.venv/bin/aifw -c aifw.conf pilot-check

# (للإنتاج بدون ديمو — تأسيس أول شركة ومدير من الطرفية)
# .venv/bin/aifw -c aifw.conf bootstrap --org-slug acme --org-name "Acme" --admin-email admin@acme.com --admin-name "Admin" --admin-password "ChangeMe#2026"
```

## 4) تشغيل السيرفر المحلي وحسابات التجربة والروابط الحية `[VERIFIED @ v1.7.0]`
```bash
.venv/bin/aifw -c aifw.conf server
# أو عبر Makefile:
make server
```

### حسابات التجربة في قاعدة البيانات المحلية (`ai_first_platform_dev`)
| البريد | كلمة المرور (تطوير فقط) | الصلاحية | الشركات المسموحة |
| :--- | :--- | :--- | :--- |
| `admin@demo.local` | `Admin#2026` | `Superadmin` + `tenant_admin` | `demo` (`tenant_admin`)، `branch-riyadh` (`manager`) |
| `manager@demo.local` | `Manager#2026` | `manager` | `demo` (`manager`)، `branch-riyadh` (`viewer`) |
| `member@demo.local` | `Member#2026` | `member` | `demo` (`member`) |
| `viewer@demo.local` | `Viewer#2026` | `viewer` (قراءة فقط — `403` على التعديلات) | `demo` (`viewer`) |

### الروابط التشغيلية المباشرة (مُتحقّق منها حيّاً عبر HTTP + Chrome Beta)
- **فحص الصحة (Health):** `http://127.0.0.1:8090/health`
- **تسجيل الدخول:** `http://127.0.0.1:8090/auth/login`
- **لوحة الإدارة العليا المعزولة (Superadmin):** `http://127.0.0.1:8090/admin`
- **مقصورة قيادة المبيعات الذكية:** `http://127.0.0.1:8090/app/ai-sales-dashboard`
- **استوديو الحملات والورك فلو (8 مراحل + كانبان/قائمة):** `http://127.0.0.1:8090/app/ai-sales-studio`
- **العملاء والصفقات 360° (Kanban & List + Odoo 19 / HubSpot Push + PDF):** `http://127.0.0.1:8090/app/ai-sales?view=kanban`
- **مركز الموافقات الموحّد (AI Sales HITL):** `http://127.0.0.1:8090/app/ai-sales-approvals`
- **موافقات الوكلاء المركزية (LangGraph HITL — اعتماد/رفض مباشر):** `http://127.0.0.1:8090/app/approvals`
- **صندوق الوارد الذكي (Inbox):** `http://127.0.0.1:8090/app/ai-sales-inbox`
- **عقل الوكيل، مكتبة RAG، الميزات، وخزنة المفاتيح:** `http://127.0.0.1:8090/app/ai-sales-settings`
- **إدارة المستخدمين، سجل التدقيق، ومفاتيح API (إنشاء/إلغاء مباشر):** `/app/users` · `/app/audit-logs` · `/app/api-keys`
- **جهات الاتصال، الأتمتة، والمهام المجدولة (`SKIP LOCKED`):** `/app/contacts?view=list&group_by=stage` · `/app/automations` · `/app/jobs`
- **قياس استهلاك المستأجر واستيراد CSV:** `GET /api/v1/ai-sales/usage` · `POST /api/v1/ai-sales/leads/import-csv`
- **توثيق OpenAPI التفاعلي:** `http://127.0.0.1:8090/docs`

## 5) التشغيل عبر Docker Compose `[STATICALLY_VERIFIED — بانتظار صلاحية docker group للتشغيل الحي]`
```bash
docker compose up --build
```
يتضمّن `infra/docker/Dockerfile` مكتبات WeasyPrint الكاملة وتجميع ترجمات Babel تلقائياً.

## 6) تجميع ملفات الترجمة وتشغيل بوابة الجودة `[VERIFIED @ v1.7.0]`
```bash
.venv/bin/pybabel compile -d framework/i18n/locales
.venv/bin/pybabel compile -d modules/ai_sales/locales
make check
make test-cov
make lock
```

## 7) توليد وحدة أعمال جديدة | Scaffold a New Module
```bash
.venv/bin/aifw new-module my_module --title-ar "وحدتي" --title-en "My Module" --path my-module
.venv/bin/aifw -c aifw.conf db-upgrade
```
