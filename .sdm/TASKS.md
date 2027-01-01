# سجل المهام ببوابات التحقق — Task Ledger (`ai_first_platform` — `v2.0.0-sales`)

> **الهدف المعتمد:** إكمال تفكيك وتقوية `ai_sales` وإغلاق دورة الحملات التجارية الـ 8 مراحل مع بوابة Preflight وتقرير ROI تمهيداً لإطلاق أول حملة تجارية حقيقية.

## المراحل المنجزة والموثّقة (1–4)

| ID | الأولوية | الحالة | المهمة | بوابة القبول | الدليل |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PH1-001..005` | P0 | `VERIFIED` | تقوية الأساس: GitHub CI + `docker-smoke` حي، `list_db` + Argon2id `admin_passwd`، `asset_url()` تلقائي، تفكيك الاختبارات | `045ee40` | `security/service.py` **96%**، `routes_db_manager.py` **100%** |
| `PH2-001..003` | P0 | `VERIFIED` | تفكيك الملفات الخمسة الضخمة في `ai_sales` إلى 19 وحدة + `smoke_live` + `pilot-metrics` + تقارير `.sdm/` الصادقة | `221bbc3` | `136 passed` |
| `PH3-001..005` | P1 | `VERIFIED` | فجوات الإطار P1: `compute`/`inverse`/`related`/`@constrains`، `@onchange`، `ModelExtension`، `ExternalData`، و`ModuleLifecycle` | `ca682bd` | `144 passed`، `28 FORCE RLS tables` |
| `PH4-001` | P0 | `VERIFIED` | ترحيل `ai_sales_0005_campaigns` + تفكيك `providers.py` إلى 3 وحدات + تقسيم `ai_sales_studio.html` و`ai_sales_settings.html` إلى 7 partials | `aifw db-upgrade && pilot-check` + `lint-imports` (3/3) | `ai_sales_0005_campaigns` مطبّق |
| `PH4-002` | P0 | `VERIFIED` | `multipart/alternative` MIME + تذييل إلغاء اشتراك مرئي + فحص سجل PDPL العام + تسخين تدريجي (`warmup_daily_increment`) + `In-Reply-To`/`References` + رسائل متابعة اليوم 3/7 | `test_ai_sales_commercial_engine_unit.py` + `test_ai_sales_full_8stage_commercial_loop.py` | `adapters_outreach.py` **92%** |
| `PH4-003` | P0 | `VERIFIED` | إغلاق حلقة Stages 6→7→8: منع تكرار الدومين عبر التشغيلات + ملء الموافقات تلقائياً (`copilot`) والإرسال التلقائي (`hybrid`) + قرار «موافقة وإرسال» والموافقة الجماعية | `test_ai_sales_full_8stage_commercial_loop.py` + Chrome Beta live check | `brain_routes.py` **91%**، `studio_pipeline.py` **85%** |
| `PH4-004` | P0 | `VERIFIED` | بوابة Preflight وتقرير Campaign ROI (عامة لكل القنوات وCRMs) عبر REST API + Studio modal + CLI `aifw pilot-preflight` | `GET /campaigns/{id}/preflight`, `/roi`, `aifw pilot-preflight --help` + Chrome Beta | `preflight.py` **83%**، `studio_api_routes.py` **96%** |
| `PH4-005` | P1 | `VERIFIED` | اختبارات الحالات الحدية وتغطية `ai_sales` (`152 passed`، `85%` إجمالي، `85.03%` في `ai_sales`) + فحص Chrome Beta الحي بدون أخطاء Console | `ruff` + `lint-imports` + `mypy` + `pytest --cov` | `152 passed, 0 failed` |

---

## المهام التالية المفتوحة

| ID | الأولوية | الحالة | المهمة | بوابة القبول / الشرط |
| :--- | :--- | :--- | :--- | :--- |
| `PH2-LIVE` | P0 | `BLOCKED_NEEDS_SANDBOX_KEYS` | تشغيل `make test-smoke-live` بمفاتيح SMTP/IMAP/LLM/Odoo حقيقية وإطلاق أول حملة بعميل واحد | تزويد متغيرات `SMOKE_*` وتشغيل `make test-smoke-live` + `aifw pilot-preflight` + `make pilot-metrics` |
| `PH2-VIS` | P1 | `USER_ACTION_REQUIRED` | تحويل مستودع `AhmedAnwar33/ai_sales` على GitHub من `Public` إلى `Private` إذا كان المطلوب مستودعاً خاصاً | GitHub Settings → Danger Zone |
