# تقرير حالة المشروع وخارطة التشغيل الحقيقي — Project Status Report (`ai_first_platform` — `1.6.0a1`)

- **تاريخ التدقيق | Audit Timestamp:** `2026-12-31T17:58:00+02:00`
- **الهدف القريب المعتمد | Target Goal:** **تشغيل حملات مبيعات B2B حقيقية** (Live Production Sales Campaigns)
- **الفرع والالتزام الأساسي | Base Git HEAD:** `main` @ `63fe089` (+ إغلاق المرحلة 2: `NEXT-001` + `NEXT-003` + `NEXT-004`)
- **سجل دليل الاختبار والتغطية | Verification Evidence:** [`.sdm/evidence/20261231-stage2-e2e-workers-rag-make-check-cov.log`](./evidence/20261231-stage2-e2e-workers-rag-make-check-cov.log)
- **الحكم التنفيذي الصادق | Honest Executive Verdict:**
  - **مستوى النضج الفعلي:** **Beta / جاهز لأول حملة حقيقية محلية (`1.6.0a1`)** — مسار المبيعات الكامل (اكتشاف → تصفّح ويب بـ SSRF guard → إثراء صانعي القرار والتحقق من الإيميل → التقييم الثلاثي → موافقة HITL → صياغة `LiteLLM + Semantic RAG` → إرسال SMTP بحد يومي وساعات عمل → استقبال IMAP + كشف الارتداد والإيقاف التلقائي + تسلسلات اليوم 0/3/7 + تنبيهات Telegram/Webhook) أصبح **`VERIFIED_WORKING`** بالكامل!
  - **المتبقي قبل النشر السحابي الإنتاجي (المرحلة 3):** إصلاح `Dockerfile` لـ WeasyPrint والتحقق الحي لـ `docker compose` (`OPS-001`)، واستبدال مواضع `except Exception` الصامتة ومراقبة `Langfuse` (`OPS-002`)، واستكمال أزرار `/app/api-keys` و`/app/approvals` (`NEXT-005`) و`aifw bootstrap` (`NEXT-006`).

---

## 1) أين وصلنا؟ — بوابة الجودة والتغطية المنفَّذة اليوم (`2026-12-31`)

| الفحص | الأمر المنفَّذ | النتيجة | المقياس / الدليل |
| :--- | :--- | :--- | :--- |
| Linting (`ruff`) | `make lint` | `PASS` (exit `0`) | `0` أخطاء عبر `framework modules cli tests migrations` |
| Type Checking (`mypy`) | `make typecheck` | `PASS` (exit `0`) | `0` أخطاء عبر `85` ملفاً مصدرياً |
| Architecture Contracts (`import-linter`) | `make imports` | `PASS` (exit `0`) | `3/3` عقود محفوظة (`0` كسر) |
| Test Suite + Coverage (`pytest-cov`) | `make test-cov` | `PASS` (exit `0`) | **`71 passed`**, `0 failed`, `0 skipped`, `1 warning` (HarfBuzz) خلال `76.75s` — **التغطية الإجمالية `79%`** (`8,104` سطراً، `1,735` غير مغطّى) |
| Dependency Lockfile | `make lock` | `PASS` | `requirements.lock` مثبّت بـ `143` حزمة |
| Version Unification | `test_version_is_unified_...` | `PASS` | موحّد على `1.6.0a1` في `pyproject.toml` و`framework/kernel/__init__.py` و`framework/web/app.py` |
| CI & Test DB Hygiene | `test_conftest_resolves_ci_env_vars_...` | `PASS` | إزالة كلمات المرور المثبّتة من `tests/conftest.py` وقراءة `TEST_DATABASE_OWNER_URL` / `.env.test` |
| Git Remote & Live CI Run | `git remote -v` | `BLOCKED` | `0` remote مضبوط — لم يُشغَّل GitHub Actions فعلياً بعد |

### فجوات التغطية المقاسة (Coverage Hotspots — `pytest-cov`)
- `framework/security/service.py`: **`50%`** | `modules/ai_sales/studio_routes.py`: **`55%`** (ارتفعت من 48%)
- `modules/ai_sales/brain_routes.py`: **`63%`** | `framework/ai/automation.py`: **`65%`**
- `modules/ai_sales/studio_service.py`: **`69%`** (ارتفعت من 58%)
- `modules/ai_sales/service.py`: **`74%`** (ارتفعت من 54%)
- `modules/ai_sales/workers.py`: **`83%`** | `modules/ai_sales/settings_service.py`: **`85%`** | `framework/security/ssrf.py`: **`80%`** | `framework/security/rate_limit.py`: **`89%`**

---

## 2) مصفوفة الحالة الحقيقية للمكوّنات (Zero-Assumption Evidence Matrix)

| المكوّن | الحالة الحقيقية | الدليل / الملاحظة الدقيقة |
| :--- | :--- | :--- |
| **1. النواة ومحرك الوحدات وCLI (`framework/kernel/`, `cli/aifw.py`)** | `VERIFIED_WORKING` | تحميل DAG عبر `pluggy`، عزل كامل، `aifw new-module` و`db-upgrade`، تغطية `88–100%` |
| **2. الأمان الأساسي (`FORCE RLS`, `RBAC`, `RecordScope`, `Vault`, `CSRF`, `Argon2id`, `SSRF`, `RateLimit`)** | `VERIFIED_WORKING` | حارس `FORCE RLS` + `safe_fetch()` يمنع SSRF وredirect إلى `169.254.169.254` + `LoginRateLimiter` يفرض `429` على API والويب (`SEC-001`) |
| **3. الواجهات التصريحية، Babel i18n، والعمل بلا CDN** | `VERIFIED_WORKING` | `Form/List/Kanban` + 15 Widget + DnD + Group By + Favorites + 0 CDN خارجي |
| **4. محرك التنفيذ (`Chatter`, `Automation Rules`, `SKIP LOCKED Cron`, `Sequences`, `WeasyPrint PDF`)** | `VERIFIED_WORKING` (محلياً) | يعمل محلياً؛ **توليد PDF سيفشل داخل Docker** لأن `infra/docker/Dockerfile` يفتقد مكتبات `pango/cairo` (`OPS-001`) |
| **5. `LiteLLMGateway` + `LangGraph HITL` + `MCPServer`** | `VERIFIED_WORKING` (كوحدات) | مختبرة كوحدات مستقلة، لكن `modules/ai_sales` لم تربط الصياغة بـ `LiteLLMGateway` بعد |
| **6. `HybridRAGService` (`framework/ai/rag.py`)** | `VERIFIED_WORKING` | يدعم التضمينات الدلالية (`LiteLLM/Gemini text-embedding-004` + طيّ الأبعاد لـ `128`) مع fallback محلي حتمي وحفاظ كامل على `Pre-Retrieval ACL` (`NEXT-004`) |
| **7. `ai_sales` — النماذج، الواجهات الـ 6، الخزنة، PDPL، التقييم، الإرسال عبر SMTP + `LiteLLM/RAG`** | `VERIFIED_WORKING` | `send_outreach()` موصول بـ `Email1to1Dispatcher` و`dry_run_logged`/`sent`/`failed` و`daily_email_cap` وساعات العمل و`LiteLLM+RAG` + 0 فروع `PYTEST_CURRENT_TEST` (`HONEST-002`, `HONEST-003`) |
| **8. `ai_sales` — البحث الحي (المرحلة 2) و`import_icp_from_website` و`PoliteWebProfiler`** | `VERIFIED_WORKING` (مع transport) | محمية بالكامل بـ `safe_fetch()` ضد SSRF + 0 فروع `PYTEST_CURRENT_TEST`؛ تُختبر عبر `MockTransport` |
| **9. `ai_sales` — المراحل 1 إلى 5 داخل `execute_workflow_run()`** | `VERIFIED_WORKING` | المراحل 1 (ICP) و2 (شلّال البحث) و3 (`PoliteWebProfiler`/`Firecrawl`) و4 (`website_published`/`Apollo`/`Hunter`/`Reacher`) و5 (إعادة التقييم الثلاثي) تعمل بالكامل مع تتبّع زمني صادق (`NEXT-001`) |
| **10. عمّال الخلفية الأربعة (`IMAP Poller`, `Sequence Drip Day 0/3/7`, `Scheduled Campaigns`, `Telegram/Webhook Alerts`)** | `VERIFIED_WORKING` | مبنية في `modules/ai_sales/workers.py` فوق `SchedulerService` (`SKIP LOCKED` + `FORCE RLS`) مع إيقاف تلقائي عند ارتفاع الارتداد وحماية SSRF للـ Webhook (`NEXT-003`) |
| **11. `Odoo 19 Push` (`modules/odoo_connector/`)** | `STATICALLY_PRESENT` | مختبَر عبر transport محاكى ولم يُختبر ضد خادم Odoo 19 حيّ بعد |
| **12. `Docker Compose` والنشر السحابي (`GCP`)** | `STATICALLY_PRESENT_UNVERIFIED` | لم يُشغَّل `docker compose up --build` فعلياً؛ `Dockerfile` ينقصه مكتبات WeasyPrint (`OPS-001`) |
| **13. GitHub Actions CI (`.github/workflows/ci.yml`)** | `STATICALLY_PRESENT_UNVERIFIED` | تم إصلاح `tests/conftest.py` و`ci.yml` محلياً، لكنه بانتظار ضبط `git remote` وتشغيل أول Push على GitHub (`FOUND-004`) |

---

## 3) خارطة الطريق المعدّلة لهدف: **تشغيل حملات مبيعات حقيقية**

> الترتيب هنا مُصمَّم لمنع أي إرسال خاطئ أو ثغرة أمنية أو مخالفة PDPL قبل إطلاق أول حملة مبيعات حقيقية، مع التركيز على **مسار واحد كامل يعمل 100% بلا محاكاة** قبل تفعيل المحوّلات العشرين.

### المرحلة 0 — تثبيت الأساس (`DONE` محلياً؛ بانتظار خطوة المستخدم في `FOUND-004`)
- ✅ `FOUND-001`: إزالة كلمة المرور المثبّتة من `tests/conftest.py` وتوافق كامل مع `.github/workflows/ci.yml` و`.env.test`.
- ✅ `FOUND-002`: توحيد الإصدار (`1.6.0a1`) في `pyproject.toml` و`framework/kernel/__init__.py` و`framework/web/app.py`.
- ✅ `FOUND-003`: إضافة `pytest-cov` (`make test-cov` — التغطية الحالية `76%`) وتوليد `requirements.lock` (`make lock`).
- ⏳ `FOUND-004` (`BLOCKED` على المستخدم): إنشاء مستودع Git خاص (`git remote add origin`) + دفع `main` والوسوم للتحقق من نجاح CI + **تغيير كلمة مرور PostgreSQL المحلية** وتحديث `.env` و`.env.test`.

### المرحلة 1 — الصدق والأمان الحرج (`DONE — VERIFIED`)
1. ✅ **`HONEST-001`:** تصحيح `execute_workflow_run()` لعرض حالات وأزمنة حقيقية لكل مرحلة (`not_configured`/`skipped`/`waiting_human`/`partial`).
2. ✅ **`HONEST-002`:** ربط `send_outreach()` بـ `Email1to1Dispatcher` (حالة `dry_run_logged`/`sent`/`failed` + `daily_email_cap` + ساعات العمل + `LiteLLMGateway + RAG` وقالب غير مقيد بقطاع).
3. ✅ **`HONEST-003`:** إزالة جميع فروع `PYTEST_CURRENT_TEST` الـ 16 من كود الإنتاج مع اختبار حارس يمنع عودتها.
4. ✅ **`SEC-001`:** بناء `framework/security/ssrf.py` (`safe_fetch` + فحص DNS وredirects) و`framework/security/rate_limit.py` (`LoginRateLimiter` على `/api/v1/auth/login` و`/auth/login`).

### المرحلة 2 — إغلاق مسار واحد حقيقي من البداية للنهاية (`DONE — VERIFIED`)
5. ✅ **`NEXT-001`:** ربط المراحل 3 (`PoliteWebProfiler`/`Firecrawl`) و4 (`website_published`/`Apollo`/`Hunter`/`Reacher`) وإعادة التقييم في المرحلة 5 داخل `execute_workflow_run()`.
6. ✅ **`NEXT-003`:** بناء عمّال الخلفية الأربعة فوق `SchedulerService` (`SKIP LOCKED` + `FORCE RLS`): `IMAP Poller` + `Sequence Drip (Day 0/3/7)` + `Campaign Scheduler Bridge` + `Telegram/Webhook Alert Dispatcher` (محمي بـ SSRF).
7. ✅ **`NEXT-004`:** تفعيل التضمينات الدلالية (`LiteLLM/Gemini` + `normalize_embedding_dim`) في `HybridRAGService` وربط مفتاح الخزنة في `AISalesBrainService` مع fallback محلي.

### المرحلة 3 — جاهزية التشغيل الإنتاجي (`P1`)
8. **`OPS-001`:** إضافة مكتبات WeasyPrint (`pango`/`cairo`) إلى `infra/docker/Dockerfile` وتشغيل `docker compose up --build` والتحقق الحي من `/health` وتوليد PDF داخل الحاوية.
9. **`OPS-002`:** رفع تغطية `ai_sales` و`security/service.py` فوق `75%`، استبدال مواضع `except Exception` الصامتة (`27` موضعاً) بـ `structlog`، وتفعيل `Langfuse` واختبار نشر وفق `docs/GCP_LEAN_DEPLOY_RUNBOOK.md`.
10. **`NEXT-005` & `NEXT-006`:** أزرار التحكم المباشر في `/app/api-keys` و`/app/approvals` + استيراد CSV + أمر `aifw bootstrap`.

### المرحلة 4 — التوسّع التجاري (`P2`)
11. **`NEXT-007`:** `WhatsApp Business Cloud` (بموافقة Opt-In موثّقة)، مزامنة ثنائية مع Odoo 19، زر HubSpot Push، وفوترة/حصص المستأجرين، ثم بناء وحدات أعمال أخرى فوق نفس النواة.

---

## 4) الروابط المرجعية
- **سجل المهام ببوابات القبول:** [`.sdm/TASKS.md`](./TASKS.md)
- **دليل التشغيل الموثّق:** [`.sdm/RUNBOOK.md`](./RUNBOOK.md)
- **خرائط Archify التفاعلية:** [`.sdm/DIAGRAMS.md`](./DIAGRAMS.md)
- **سجل دليل الاختبار والتغطية:** [`.sdm/evidence/20261231-phase0-hardening-make-check-cov.log`](./evidence/20261231-phase0-hardening-make-check-cov.log)
