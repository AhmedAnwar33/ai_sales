# منصة تطبيقات الذكاء الاصطناعي — AI-First Application Platform (`v1.7.0`)

إطار عمل **Python-First** سريع، متعدد المستأجرين (**Multi-Tenant**)، ومصمّم خصيصاً لبناء تطبيقات ووكلاء الذكاء الاصطناعي فوق **FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 `FORCE RLS` + LangGraph + LiteLLM + MCP + HTMX/Tabler RTL**.

A fast, **Python-First**, **Multi-Tenant**, **AI-Native Application Framework** built for **AI-First SaaS products**, **autonomous agent workflows**, and **high-speed AI Sidecar brains connected to Odoo 19** — 100% offline-ready with zero `npm`/SPA build overhead.

---

## القدرات الرئيسية | Key Capabilities (`v1.7.0`)

- **إعدادات وإدارة قواعد البيانات بأسلوب Odoo | Odoo-Style `aifw.conf`, Single-DB Manager & Developer Core:**
  - ملف إعدادات موحّد `[options]` (`aifw.conf` / `aifw.conf.example`) يدعم `admin_passwd` و`db_host = False` و`db_port = False` و`http_port` و`addons_path` متعدد المجلدات وخيار `-d <db_name>`.
  - أوامر CLI متكاملة: `aifw -c aifw.conf db-list | db-create --with-demo | db-drop | db-upgrade | seed-demo | pilot-check | server | shell | bootstrap | new-module` + مدير قواعد بيانات ويب `/web/database/manager`.
  - نواة مطوّر بأسلوب Odoo بلا `eval`: محرك `Domain` الآمن (`framework/runtime/domain.py`)، و`BaseCRUDService` مع hooks الأرشفة والنسخ و`ctx.sudo(reason=...)` المسجّل، وتوليد تلقائي لـ **REST API (`/api/v1/models/*`)** وأدوات **MCP (`/api/v1/ai/mcp/invoke`)** مقيدة بصلاحيات المستخدم.

- **أمان وعزل شركات صفري الثقة | Zero-Trust Multi-Tenancy & Security:**
  - نموذج 3 أدوار في PostgreSQL 16 (`app_owner` / `app_user NOBYPASSRLS` / `app_admin`) مع حارس `FORCE RLS` آلي في الـ CI.
  - كلمات مرور Argon2id، توكنات JWT + Rotating Refresh Cookies، إدارة مفاتيح API من الواجهة (`/app/api-keys`)، خزنة MultiFernet، حماية **Double-Submit CSRF**، حارس **SSRF (`safe_fetch`)** على جميع القفزات، حدّ محاولات الدخول (`LoginRateLimiter` الداعم للـ Reverse Proxy)، وصلاحيات PyCasbin على REST وWeb POST + **`RecordScopePolicy`**.
- **محرك واجهات Python تصريحي 100% بدون CDN | Declarative Python UI (Offline-Ready):**
  - روابط Odoo 18+ نظيفة (`/app/<path>[/<id>|/new]`)، واجهة Tabler RTL/LTR مع **HTMX + Alpine.js + SortableJS مستضافة محلياً (صفر CDN خارجي)**، ودرج تخصيص المظهر.
  - عروض `FormView` (بشروط الحقول `invisible_when/readonly_when/required_when` المفروضة على السيرفر والواجهة) و`ListView` (فرز الأعمدة + تحديد جماعي وتصدير CSV + إخفاء أعمدة + إجماليات) و`KanbanView` (سحب وإفلات)، **15 Widget جاهزة**، ترجمة **Babel `.po`/`.mo` صافية 100%**، شاشات `/app/profile` و`/app/apps` و`/app/settings`، لوحة الأوامر السريعة **`Ctrl+K`**، ودرج **المساعد الذكي الفاهم للسجل المفتوح** (`/api/v1/ai/copilot/ask`).
- **محرك الذكاء والأتمتة والجدولة | AI Engineering, Automation & Scheduling Core:**
  - **Event Automation Rules & Custom Worker Actions:** ربط أي `DomainEvent` أو مهمة مجدولة بوكلاء LangGraph HITL أو عمّال وحدات مخصصة مع تتبّع `Langfuse` الاختياري.
  - **Scheduled Jobs / Cron:** مهام دورية بـ `PostgreSQL FOR UPDATE SKIP LOCKED` لكل شركة — بدون Redis أو Celery.
  - **Unified Chatter + Field Tracking**، **Smart Atomic Sequences**، **WeasyPrint RTL PDF & Email**، **Hybrid Semantic `pgvector` + FTS RAG** (`Gemini text-embedding-004` + fallback محلي) بـ `Pre-Retrieval ACL`، **MCPServer**، ومزامنة ثنائية الاتجاه مع **Odoo 19 (`/json/2` + XML-RPC)**.
- **تطبيق المبيعات الذكية المتكامل (`modules/ai_sales`) | Autonomous B2B AI Sales Module:**
  - **مسار 1–5 حقيقي بتتبّع صادق:** توليد استعلامات ICP → شلّال البحث الحي → تصفّح ويب بـ SSRF guard (`PoliteWebProfiler`/`Firecrawl`) → إثراء صانعي القرار (`website_published`/`Apollo`/`Hunter`/`Reacher`) → إعادة التقييم الثلاثي، بالإضافة إلى استيراد CSV مجمع (`/api/v1/ai-sales/leads/import-csv`).
  - **إرسال وعمّال خلفية إنتاجية:** إرسال SMTP فعلي مع `email_dry_run` و`daily_email_cap` وساعات العمل وصياغة `LiteLLM + Semantic RAG`، و4 عمّال خلفية (`IMAP Poller` مع كشف الارتداد والإيقاف التلقائي، `Sequence Drip Day 0/3/7` مع الإيقاف عند الرد/PDPL، `Campaign Scheduler Bridge`، وتنبيهات `Telegram/Webhook`).
  - **تكاملات تجارية وقياس استهلاك:** `WhatsApp Business Cloud API v21.0` + Webhook موثّق بـ `HMAC-SHA256` (Fail-Closed + PDPL Opt-In)، مزامنة ثنائية مع Odoo 19 (`ai_sales.odoo_sync`)، زر دفع مباشر إلى `HubSpot CRM`، وقياس حصص واستهلاك المستأجر (`/api/v1/ai-sales/usage`).

---

## التشغيل السريع | Quick Start

### 1) عبر Docker Compose (بأمر واحد) | Via Docker Compose
```bash
docker compose up --build
```

### 2) للتطوير والتشغيل المحلي (بأسلوب Odoo `aifw.conf`) | Local Development
```bash
cp aifw.conf.example aifw.conf
chmod 600 aifw.conf
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
.venv/bin/aifw -c aifw.conf db-upgrade
.venv/bin/aifw -c aifw.conf seed-demo
.venv/bin/aifw -c aifw.conf pilot-check
.venv/bin/aifw -c aifw.conf server
```
لتشغيل بوابة الجودة والتغطية:
```bash
make check
make test-cov
```

---

## المراجع الرسمية والخرائط | Official Docs & Architecture Maps

- **دليل قواعد البيانات والديمو المبسّط (أسلوب Odoo):** [`docs/DATABASE_AND_DEMO_GUIDE.md`](./docs/DATABASE_AND_DEMO_GUIDE.md)
- **دليل المستخدم الشامل (AI Sales) | End-to-End User Guide:** [`USER_GUIDE.md`](./USER_GUIDE.md)
- **دليل المطور الرسمي | Official Developer Guide:** [`DEVELOPER_GUIDE.md`](./DEVELOPER_GUIDE.md)
- **دليل التشغيل الموثّق | Verified Runbook:** [`.sdm/RUNBOOK.md`](./.sdm/RUNBOOK.md)
- **تقرير حالة المشروع | Project Status Report:** [`.sdm/STATUS_REPORT.md`](./.sdm/STATUS_REPORT.md)
- **خرائط Archify التفاعلية | Archify Diagrams:** [`.sdm/DIAGRAMS.md`](./.sdm/DIAGRAMS.md)
- **النشر السحابي الاقتصادي (\$10/mo GCP):** [`docs/GCP_LEAN_DEPLOY_RUNBOOK.md`](./docs/GCP_LEAN_DEPLOY_RUNBOOK.md)
- **المساهمة والأمان والترخيص | Contributing, Security & License:** [`CONTRIBUTING.md`](./CONTRIBUTING.md) · [`SECURITY.md`](./SECURITY.md) · [`LICENSE`](./LICENSE)
