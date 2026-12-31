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
| `FOUND-003` | P0 | `VERIFIED` | إضافة `pytest-cov` (`make test-cov` — خط أساس `76%`) وتثبيت الاعتماديات في `requirements.lock` (`make lock` — 143 حزمة) | `make test-cov` exit 0 + `requirements.lock` | `8267fd0` |
| `HONEST-001` | P0 | `VERIFIED` | منع تعليم المراحل غير المنفّذة كـ `completed` في `execute_workflow_run()` وحساب زمن حقيقي لكل مرحلة | `test_stage1_honest_workflow_real_smtp_caps_llm_rag_and_security` | `20261231-stage1-honesty-security-make-check-cov.log` |
| `HONEST-002` | P0 | `VERIFIED` | ربط `send_outreach()` بـ `Email1to1Dispatcher` (`dry_run_logged`/`sent`/`failed` + `daily_email_cap` + ساعات العمل) وصياغة `LiteLLMGateway + RAG` وقالب قطاعي عام | `test_stage1_honest_workflow_real_smtp_caps_llm_rag_and_security` | `20261231-stage1-honesty-security-make-check-cov.log` |
| `HONEST-003` | P0 | `VERIFIED` | إزالة جميع فروع `PYTEST_CURRENT_TEST` الـ 16 من كود الإنتاج واستبدالها بحقن `httpx.AsyncBaseTransport` | `test_zero_pytest_current_test_branches_in_production_code` | `20261231-stage1-honesty-security-make-check-cov.log` |
| `SEC-001` | P0 | `VERIFIED` | بناء `safe_fetch()` لمنع SSRF (DNS + redirects + `169.254.169.254`) + `LoginRateLimiter` (`429` + `Retry-After`) على API والويب | `test_security_ssrf_and_rate_limit.py` + `test_stage1_honesty_and_security.py` | `63fe089` |
| `NEXT-001` | P0 | `VERIFIED` | ربط المراحل 3 (`PoliteWebProfiler`/`Firecrawl`) و4 (`website_published`/`Apollo`/`Hunter`/`Reacher`) وإعادة التقييم في المرحلة 5 داخل `execute_workflow_run()` | `test_stage2_e2e_stages3_4_background_workers_and_semantic_rag` | `20261231-stage2-e2e-workers-rag-make-check-cov.log` |
| `NEXT-003` | P0 | `VERIFIED` | بناء عمّال الخلفية الأربعة فوق `SchedulerService` (`SKIP LOCKED` + `FORCE RLS`): `IMAP Poller` + `Sequence Drip` + `Scheduled Campaigns` + `Telegram/Webhook Alerts` | `test_stage2_e2e_stages3_4_background_workers_and_semantic_rag` | `20261231-stage2-e2e-workers-rag-make-check-cov.log` |
| `NEXT-004` | P1 | `VERIFIED` | تفعيل التضمينات الدلالية (`LiteLLM/Gemini` + طيّ الأبعاد لـ `128`) في `HybridRAGService` مع الحفاظ على `Pre-Retrieval ACL` وfallback محلي | `test_normalize_embedding_dim_...` + `test_stage2_e2e_...` | `f2dbd59` |
| `OPS-002` | P1 | `VERIFIED` | استبدال الاستثناءات الصامتة في `adapters.py`/`providers.py`/`service.py`/`llm_gateway.py` بـ `structlog` + تفعيل ربط `Langfuse` الاختياري في `LiteLLMGateway` | `test_langfuse_observability_config_and_zero_silent_except_pass` | `20261231-stage3-ops-ui-cli-make-check-cov.log` |
| `NEXT-005` | P1 | `VERIFIED` | شاشات التحكم المباشر `/app/api-keys` (إنشاء/إلغاء + عرض المفتاح مرة واحدة) و`/app/approvals` (اعتماد/رفض HITL) + `DELETE /api/v1/org/api-keys/{id}` + `POST /api/v1/ai-sales/leads/import-csv` | `test_stage3_cli_bootstrap_api_keys_approvals_ui_and_csv_import` | `20261231-stage3-ops-ui-cli-make-check-cov.log` |
| `NEXT-006` | P1 | `VERIFIED` | إضافة أمر CLI `aifw bootstrap` لتأسيس أول شركة ومدير من الطرفية مباشرة | `test_stage3_cli_bootstrap_api_keys_approvals_ui_and_csv_import` | `2231b26` |
| `NEXT-007` | P2 | `VERIFIED` | `WhatsApp Business Cloud API + HMAC Webhook` (PDPL Opt-In) + مزامنة Odoo 19 ثنائية الاتجاه (`ai_sales.odoo_sync`) + زر `HubSpot Push` في الواجهة + قياس حصص واستهلاك المستأجر (`/api/v1/ai-sales/usage`) | `test_stage4_whatsapp_webhook_bidirectional_odoo_hubspot_and_usage` | `6adb7af` |
| `SEC-002` | P0 | `VERIFIED` | فرض PyCasbin RBAC (`_require_web_perm`) على جميع مسارات POST بالويب في `studio_routes.py` و`brain_routes.py` | `test_stage5_web_rbac_whatsapp_fail_closed_and_honest_status_badges` | `20261231-stage5-prelaunch-make-check-cov.log` |
| `SEC-003` | P0 | `VERIFIED` | إغلاق WhatsApp Webhook بوضع Fail-Closed عند غياب `whatsapp_app_secret` + دعم `TRUSTED_PROXY_IPS` في `LoginRateLimiter` | `test_resolve_client_ip_...` + `test_stage5_web_rbac_...` | `20261231-stage5-prelaunch-make-check-cov.log` |
| `UI-001` | P1 | `VERIFIED` | مزامنة خيارات `models.py` وشارات الحالات الصادقة (`partial`, `not_configured`, `dry_run_logged`, `bounced`, `ooo`, `failed`) في قوالب `ai_sales` وترجمات Babel + تحديث `README.md` وخرائط Archify `v1.7` وتوحيد الإصدار `1.7.0rc1` | `make test-cov` (`77 passed`, `80%`) + Archify `v1.7` pass | `20261231-stage5-prelaunch-make-check-cov.log` |

---

## مهام بانتظار إجراء المستخدم (`BLOCKED`)

| ID | الأولوية | الحالة | المهمة | النطاق / العائق | خطوة فك الحظر |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `FOUND-004` | P0 | `BLOCKED` | ربط مستودع Git خاص (`origin`) ودفع `main` والوسوم لتشغيل GitHub CI فعلياً + تغيير كلمة مرور PostgreSQL المحلية وتحديث `.env` و`.env.test` | لا يوجد `gh` CLI ولا رابط مستودع بعيد؛ وتغيير كلمة مرور PG المحلية قرار يدوي على جهاز المستخدم | أنشئ مستودعاً خاصاً ثم نفّذ `git remote add origin <URL> && git push -u origin main --tags` وغيّر كلمة مرور مستخدم PG المحلي وحدّث `.env` و`.env.test` |
| `OPS-001` | P1 | `BLOCKED` (التحقق الحي فقط) | تشغيل `docker compose up --build` والتحقق الحي من `/health` وتوليد PDF داخل الحاوية (`Dockerfile` مُحدّث بمكتبات WeasyPrint و`docker compose config` ناجح) | المستخدم الحالي لا يملك صلاحية الوصول إلى `/var/run/docker.sock` (`permission denied`) | أضف المستخدم لمجموعة `docker` أو شغّل `sudo docker compose up --build` وتحقق من `http://127.0.0.1:8090/health` وPDF |

---

## خارطة المرحلة القادمة (`BACKLOG`)

> تم إغلاق جميع المهام البرمجية للمراحل 0–5 (`FOUND-001..003`, `HONEST-001..003`, `SEC-001..003`, `NEXT-001..007`, `OPS-002`, `UI-001`) مع وسم **`v1.7.0-rc1`**. المتبقي فقط الخطوتان اليدويتان في قسم `BLOCKED` أعلاه (`FOUND-004` و`OPS-001` الحي)، ثم إطلاق التجربة الحية المضبوطة (المرحلة 6).
