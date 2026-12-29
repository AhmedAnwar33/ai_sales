# منصة تطبيقات الذكاء الاصطناعي — AI-First Application Platform (`v1.6.0`)

إطار عمل **Python-First** سريع، متعدد المستأجرين (**Multi-Tenant**)، ومصمّم خصيصاً لبناء تطبيقات ووكلاء الذكاء الاصطناعي فوق **FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 `FORCE RLS` + LangGraph + LiteLLM + MCP + HTMX/Tabler RTL**.

A fast, **Python-First**, **Multi-Tenant**, **AI-Native Application Framework** built for **AI-First SaaS products**, **autonomous agent workflows**, and **high-speed AI Sidecar brains connected to Odoo 19** — 100% offline-ready with zero `npm`/SPA build overhead.

---

## القدرات الرئيسية | Key Capabilities (`v1.6.0`)

- **أمان وعزل شركات صفري الثقة | Zero-Trust Multi-Tenancy & Security:**
  - نموذج 3 أدوار في PostgreSQL 16 (`app_owner` / `app_user NOBYPASSRLS` / `app_admin`) مع حارس `FORCE RLS` آلي في الـ CI.
  - كلمات مرور Argon2id، توكنات JWT + Rotating Refresh Cookies، مفاتيح API، خزنة MultiFernet، حماية **Double-Submit CSRF** للنماذج، وصلاحيات PyCasbin متعددة الشركات + **`RecordScopePolicy`** لعزل سجلات المندوبين.
- **محرك واجهات Python تصريحي 100% بدون CDN | Declarative Python UI (Offline-Ready):**
  - روابط Odoo 18+ نظيفة (`/app/<path>[/<id>|/new]`)، واجهة Tabler RTL/LTR مع **HTMX + Alpine.js + SortableJS مستضافة محلياً (صفر CDN خارجي)**، ودرج تخصيص المظهر.
  - عروض `FormView` و`ListView` و`KanbanView` (سحب وإفلات)، **15 Widget جاهزة**، ترجمة **Babel `.po`/`.mo` صافية 100%** (صفر نصوص مضمّنة داخل القوالب)، شريط بحث (`Filter` + `Group By` + `★ المفضلة`)، وقوائم هرمية (`MenuRegistry`).
- **محرك الذكاء والأتمتة والجدولة | AI Engineering, Automation & Scheduling Core:**
  - **Event Automation Rules:** ربط أي `DomainEvent` بوكلاء LangGraph HITL أو Webhooks أو ملاحظات Chatter مع قياس زمن التنفيذ بالمللي ثانية.
  - **Scheduled Jobs / Cron:** مهام دورية بـ `PostgreSQL FOR UPDATE SKIP LOCKED` لكل شركة — بدون Redis أو Celery.
  - **Unified Chatter + Field Tracking**، **Smart Atomic Sequences** (`CNT/2026/0001`)، **WeasyPrint RTL PDF & Email Generator**، **Hybrid `pgvector` + FTS RAG** بـ Pre-Retrieval ACL، **MCPServer**، ورابط **Odoo 19 (`/json/2` + XML-RPC)**.
- **تطبيق المبيعات الذكية المتكامل (`modules/ai_sales`) | Autonomous B2B AI Sales Module:**
  - **مقصورة قيادة تنفيذية** (`/app/ai-sales-dashboard`) + **استوديو حملات بـ 8 مراحل** (`/app/ai-sales-studio` بوضعَي Kanban وList وقوالب عربية وLookalike واستيراد من الموقع) + **تسلسلات متابعة (اليوم 0/3/7)** + **مركز موافقات موحّد** (`/app/ai-sales-approvals`) + **صندوق وارد ذكي** (`/app/ai-sales-inbox`).
  - **20 محوّلاً قابلاً للتبديل والتعطيل (`AISalesAdapterRegistry`)** تشمل `OSM Overpass`, `MENA RSS`, `Google Places`, `Serper`, `Brave`, `Apify`, `Meta Ads`, `Crawl4AI`, `Firecrawl`, `Apollo/Hunter BYOK`, `Reacher/MX`, `Gemini LLM`, `SMTP/IMAP`, `Odoo 19`, `HubSpot`.
  - **صفر Hardcoding:** جميع المفاتيح مشفّرة في قاعدة البيانات (`tenant_secrets` / `MultiFernet`) مع Wizard للإدخال والفحص الحي، ومكتبة مستندات الشركة مخزّنة بالكامل في `pgvector` مع `Pre-Retrieval ACL` وسجل `PDPL`.

---

## التشغيل السريع | Quick Start

### 1) عبر Docker Compose (بأمر واحد) | Via Docker Compose
```bash
docker compose up --build
```

### 2) للتطوير المحلي | Local Development
```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
.venv/bin/aifw db-upgrade
make check
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090
```

---

## المراجع الرسمية والخرائط | Official Docs & Architecture Maps

- **دليل المستخدم الشامل (AI Sales) | End-to-End User Guide:** [`USER_GUIDE.md`](./USER_GUIDE.md)
- **دليل المطور الرسمي | Official Developer Guide:** [`DEVELOPER_GUIDE.md`](./DEVELOPER_GUIDE.md)
- **دليل التشغيل الموثّق | Verified Runbook:** [`.sdm/RUNBOOK.md`](./.sdm/RUNBOOK.md)
- **تقرير حالة المشروع | Project Status Report:** [`.sdm/STATUS_REPORT.md`](./.sdm/STATUS_REPORT.md)
- **خرائط Archify التفاعلية | Archify Diagrams:** [`.sdm/DIAGRAMS.md`](./.sdm/DIAGRAMS.md)
- **النشر السحابي الاقتصادي (\$10/mo GCP):** [`docs/GCP_LEAN_DEPLOY_RUNBOOK.md`](./docs/GCP_LEAN_DEPLOY_RUNBOOK.md)
- **المساهمة والأمان والترخيص | Contributing, Security & License:** [`CONTRIBUTING.md`](./CONTRIBUTING.md) · [`SECURITY.md`](./SECURITY.md) · [`LICENSE`](./LICENSE)
