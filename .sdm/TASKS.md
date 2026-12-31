# سجل المهام ببوابات التحقق — Task Ledger (`ai_first_platform`)

> **الهدف القريب المعتمد (`2026-12-31`):** تشغيل حملات مبيعات B2B حقيقية بصدق وأمان وامتثال PDPL (مسار واحد كامل يعمل 100% بلا محاكاة قبل تفعيل باقي المحوّلات).

## المهام المنجزة والموثّقة (`v1.0.0` → `1.6.0a1`)

| ID | الأولوية | الحالة | المهمة | بوابة القبول | الدليل |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PLAT-001` | P0 | `VERIFIED` | المراحل 0–5: النواة، الأمان، الترجمة، الوحدات، محرك الـ AI، ورابط Odoo 19 | `make check` exit 0 | `v1.0.0` (`02cf147`) |
| `PLAT-002` | P1 | `VERIFIED` | ثيم Tabler RTL + Error Wizard + نموذج المستخدم متعدد الشركات + `fields.py` | `make check` + Chrome Beta | `732e8b3`, `502ea8d`, `61aba2d` |
| `PLAT-003` | P1 | `VERIFIED` | محرك العروض التصريحي (`Form`/`List`/`Kanban`) + 15 Widget + سحب وإفلات Kanban | `make check` + Chrome Beta | `b97aca3`, `b94b138`, `efdbfb3` |
| `PLAT-004` | P1 | `VERIFIED` | حزمة P1: Unified Chatter + Field Tracking + Event Automation + `SKIP LOCKED` Cron | `make check` + Chrome Beta | `c0ea88e` |
| `PLAT-005` | P2 | `VERIFIED` | حزمة P2: Sequences + WeasyPrint PDF/Email + Record Scope + GroupBy/Favorites + `MenuRegistry` | `make check` + Chrome Beta | `09b43bb` |
| `PLAT-006` | P1 | `VERIFIED` | التوثيق الرسمي ثنائي اللغة + خرائط Archify + GitHub CI + `LICENSE`/`CONTRIBUTING`/`SECURITY` | Archify pass + `make check` | `v1.5.0` (`80dcc1a`) |
| `OSS-001` | P2 | `VERIFIED` | توطين HTMX وAlpine.js وSortableJS محلياً (صفر روابط CDN خارجية) | `test_zero_inline_locale_ternaries_and_zero_external_cdns_in_templates` | `v1.5.1` (`4ea6cfd`) |
| `OSS-002` | P2 | `VERIFIED` | حماية Double-Submit CSRF Middleware لنماذج `/app/*` + حقن تلقائي في HTMX/Forms/DnD | `test_oss_double_submit_csrf_blocks_forged_cookie_post_and_allows_valid_token` | `v1.5.1` (`4ea6cfd`) |
| `OSS-003` | P2 | `STATICALLY_VERIFIED` | ملف `docker-compose.yml` + `infra/postgres/init-roles.sql` لتشغيل PG16 و3 أدوار (لم يُشغّل فعلياً بعد؛ راجع `OPS-001`) | `docker compose up` لم يُنفَّذ بعد | `v1.5.1` (`4ea6cfd`) |
| `OSS-004` | P3 | `VERIFIED` | تفكيك `_handle_user_form_submit` + نقل كل النصوص إلى Babel `.po`/`.mo` (0 نصوص مضمّنة) | Archify Code Analysis + `make check` | `v1.5.1` (`4ea6cfd`) |
| `SALES-001..005` | P0 | `VERIFIED` (النماذج والواجهات فقط) | بنية وحدة `modules/ai_sales` (8 جداول `FORCE RLS` + 6 شاشات + 20 محوّلاً في السجل + الخزنة + PDPL + PDF) — **ملاحظة:** المراحل 3–8 والإرسال الفعلي لم تُربط بعد وتُستكمل في `HONEST-*` و`NEXT-*` | `make test-cov` (`47 passed`, `76%`) | `60a59fa` + `20261231-phase0-hardening-make-check-cov.log` |
| `FOUND-001` | P0 | `VERIFIED` | إزالة كلمة مرور PG المحلية المثبّتة من `tests/conftest.py` وقراءة `TEST_DATABASE_OWNER_URL` / `.env.test` وتوافق `.github/workflows/ci.yml` | `test_conftest_resolves_ci_env_vars_without_hardcoded_local_creds` + `make test-cov` | `20261231-phase0-hardening-make-check-cov.log` |
| `FOUND-002` | P0 | `VERIFIED` | توحيد رقم الإصدار (`1.6.0a1`) في `pyproject.toml` و`framework/kernel/__init__.py` و`framework/__init__.py` و`framework/web/app.py` | `test_version_is_unified_across_pyproject_framework_and_fastapi_app` | `20261231-phase0-hardening-make-check-cov.log` |
| `FOUND-003` | P0 | `VERIFIED` | إضافة `pytest-cov` (`make test-cov` — خط أساس `76%`) وتثبيت الاعتماديات في `requirements.lock` (`make lock` — 143 حزمة) | `make test-cov` exit 0 + `requirements.lock` | `20261231-phase0-hardening-make-check-cov.log` |

---

## مهام بانتظار إجراء المستخدم (`BLOCKED`)

| ID | الأولوية | الحالة | المهمة | النطاق / العائق | خطوة فك الحظر |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `FOUND-004` | P0 | `BLOCKED` | ربط مستودع Git خاص (`origin`) ودفع `main` والوسوم لتشغيل GitHub CI فعلياً + تغيير كلمة مرور PostgreSQL المحلية وتحديث `.env` و`.env.test` | لا يوجد `gh` CLI ولا رابط مستودع بعيد؛ وتغيير كلمة مرور PG المحلية قرار يدوي على جهاز المستخدم | أنشئ مستودعاً خاصاً ثم نفّذ `git remote add origin <URL> && git push -u origin main --tags` وغيّر كلمة مرور مستخدم PG المحلي وحدّث `.env` و`.env.test` |

---

## خارطة المرحلة القادمة لتشغيل حملات مبيعات حقيقية (`BACKLOG`)

### المرحلة 1 — الصدق والأمان الحرج (`P0` — قبل أي إرسال حقيقي)

| ID | الأولوية | الحالة | المهمة | النطاق / الملفات | بوابة القبول |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `HONEST-001` | P0 | `BACKLOG` | منع تعليم المراحل غير المنفّذة كـ `completed` في `execute_workflow_run()` وحساب زمن حقيقي لكل مرحلة (`completed` / `skipped` / `not_configured` / `waiting_human`) | `modules/ai_sales/studio_service.py` | اختبار تكامل يثبت عدم وجود مراحل مكتملة مصطنعة أو أزمنة مقسومة على 8 |
| `HONEST-002` | P0 | `BACKLOG` | ربط `send_outreach()` فعلياً بـ `Email1to1Dispatcher` (حالة `dry_run_logged` / `sent` / `failed` + احترام `daily_email_cap` وساعات العمل) وصياغة عبر `LiteLLMGateway + RAG` بدلاً من القالب الثابت | `modules/ai_sales/service.py`, `modules/ai_sales/adapters.py`, `framework/ai/llm_gateway.py` | اختبار يثبت `dry_run_logged` عند `email_dry_run=True` وإرسال SMTP فعلي مع mock SMTP وحظر تجاوز الحد اليومي |
| `HONEST-003` | P0 | `BACKLOG` | إزالة جميع فروع `PYTEST_CURRENT_TEST` (16 موضعاً) من كود الإنتاج واستبدالها بحقن `httpx.AsyncBaseTransport` | `modules/ai_sales/adapters.py`, `providers.py`, `settings_service.py` | `grep -rn PYTEST_CURRENT_TEST framework modules` = 0 + `make check` |
| `SEC-001` | P0 | `BACKLOG` | بناء `safe_fetch()` لمنع SSRF (فحص DNS ومنع `127.0.0.1` والشبكات الخاصة و`169.254.169.254` عند كل redirect) + إضافة rate limiting وقفل مؤقت لمحاولات الدخول الفاشلة | `framework/security/`, `framework/web/routes_auth.py`, `modules/ai_sales/providers.py`, `adapters.py` | اختبارات وحدة وتكامل ترفض روابط `127.0.0.1`/`169.254.169.254` وتفرض `429` بعد محاولات دخول فاشلة |

### المرحلة 2 — إغلاق مسار مبيعات واحد كامل بلا محاكاة (`P0`)

| ID | الأولوية | الحالة | المهمة | النطاق / الملفات | بوابة القبول |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `NEXT-001` | P0 | `BACKLOG` | ربط محوّلات المراحل 3 (`PoliteWebProfiler`/`Firecrawl`) و4 (`Apollo`/`Hunter`/`Reacher`) داخل `execute_workflow_run()` مع تسجيل واضح للأخطاء | `modules/ai_sales/studio_service.py`, `adapters.py` | اختبار تكامل يثبت تنفيذ المسار الكامل (OSM → Profiler → Scoring → LLM → HITL → SMTP) عبر transport محاكى |
| `NEXT-003` | P0 | `BACKLOG` | بناء عمّال الخلفية الأربعة فوق `SchedulerService`: `IMAP Poller` (ردود + ارتداد + إيقاف تلقائي) + `Sequence Drip (Day 0/3/7)` + `Scheduled Campaigns` + `Telegram/Webhook Alerts` | `modules/ai_sales/`, `framework/ai/automation.py` | اختبارات وحدة وتكامل لكل عامل خلفية مع احترام `FORCE RLS` و`SKIP LOCKED` وPDPL |
| `NEXT-004` | P1 | `BACKLOG` | تفعيل تضمينات دلالية حقيقية (`Gemini / LiteLLM Embeddings`) في `HybridRAGService` مع fallback محلي | `framework/ai/rag.py`, `modules/ai_sales/brain_service.py` | اختبار استرجاع دلالي عربي/إنجليزي مع الحفاظ على `Pre-Retrieval ACL` |

### المرحلة 3 — جاهزية التشغيل الإنتاجي (`P1`)

| ID | الأولوية | الحالة | المهمة | النطاق / الملفات | بوابة القبول |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `OPS-001` | P1 | `BACKLOG` | إضافة مكتبات WeasyPrint (`pango`/`cairo`) إلى `infra/docker/Dockerfile` وتشغيل `docker compose up --build` واختبار `/health` وتوليد PDF داخل الحاوية | `infra/docker/Dockerfile`, `docker-compose.yml` | تشغيل حيّ لـ `docker compose up` وإثبات رجوع `200 OK` وملف PDF صالح من داخل الحاوية |
| `OPS-002` | P1 | `BACKLOG` | استبدال مواضع `except Exception` الصامتة (`27` موضعاً) بتسجيل `structlog`، تفعيل `Langfuse`، رفع تغطية `ai_sales` و`security/service.py` إلى ≥75%، وتجربة نشر staging | `framework/`, `modules/ai_sales/`, `docs/GCP_LEAN_DEPLOY_RUNBOOK.md` | `make test-cov` ≥75% للوحدات الحرجة + سجل تحقق نشر staging |
| `NEXT-005` | P1 | `BACKLOG` | استكمال واجهات التحكم المباشر لشاشات النواة: إنشاء/إلغاء مفاتيح في `/app/api-keys` واعتماد/رفض في `/app/approvals` + استيراد CSV | `framework/web/routes_web.py`, `themes/tabler_rtl/templates/` | اختبار HTTP/HTMX + التحقق عبر Chrome Beta |
| `NEXT-006` | P1 | `BACKLOG` | إضافة أمر CLI `aifw bootstrap` لتأسيس أول شركة ومدير من الطرفية مباشرة | `cli/aifw.py`, `tests/unit/` | اختبار وحدة لـ `aifw bootstrap` + `make check` |

### المرحلة 4 — التوسّع التجاري (`P2`)

| ID | الأولوية | الحالة | المهمة | النطاق / الملفات | بوابة القبول |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `NEXT-007` | P2 | `BACKLOG` | WhatsApp Cloud Webhook (بموافقة Opt-In) + Sync ثنائي الاتجاه مع Odoo 19 + زر HubSpot Push + حصص وفوترة المستأجرين | `modules/ai_sales/`, `modules/odoo_connector/` | اختبارات تكامل + التحقق ضد بيئة Odoo 19 حية |
