# سجل المهام ببوابات التحقق — Task Ledger (`ai_first_platform` — `v1.9.0-dev`)

> **الهدف المعتمد:** منصة قوية ومستقرة بتكامل CI وDocker حي، ووحدة `ai_sales` مفككة ونظيفة، جاهزة لتشغيل اختبارات `smoke_live` وأول حملة تجارية حقيقية.

## المرحلة الأولى والثانية (منجزة وموثّقة)

| ID | الأولوية | الحالة | المهمة | بوابة القبول | الدليل |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PH1-001` | P0 | `VERIFIED` | ربط المستودع بـ GitHub (`AhmedAnwar33/ai_sales`) وتشغيل CI فعلياً (`verify` + `docker-smoke`) | GitHub Actions Run Green | `045ee40` / Run `53155283715` |
| `PH1-002` | P0 | `VERIFIED` | إصلاح `Dockerfile` (editable install، نسخ `.mo`، `HEALTHCHECK` ديناميكي، `postgresql-client`) والتحقق الحي من Docker Compose في CI | `docker-smoke` (`/health` + `aifw pilot-check`) | Run `53155283715` (`success`) |
| `PH1-003` | P0 | `VERIFIED` | تعطيل `/web/database/manager` في الإنتاج (`list_db`) وحفظ `admin_passwd` كـ Argon2id hash (`aifw hash-master-password`) | `test_phase1_hardening_assets_and_master_pw.py` + `test_db_manager_routes_and_security.py` | `routes_db_manager.py` **100%** |
| `PH1-004` | P0 | `VERIFIED` | تفكيك 7 ملفات اختبارات عملاقة إلى اختبارات مركّزة ورفع تغطية `security/service.py` و`routes_db_manager.py` فوق 85% | `pytest --cov` | `security/service.py` **96%**, `routes_db_manager.py` **100%** |
| `PH1-005` | P1 | `VERIFIED` | أتمتة بصمة كسر الكاش `SHA-256` للملفات الثابتة عبر `TemplateEngine.asset_url()` | `test_template_engine_asset_url_auto_hashes_and_recomputes_on_change` | `045ee40` |
| `PH2-001` | P0 | `VERIFIED` | تفكيك الملفات الخمسة الضخمة في `modules/ai_sales` (`adapters`, `workers`, `service`, `studio_service`, `studio_routes`) مع الحفاظ على التوافق الكامل | `ruff` + `lint-imports` (3/3) + `mypy` (108 files) + `136 passed` (`84%` cov) | المرحلة الثانية (`v1.9.0-dev`) |
| `PH2-002` | P0 | `VERIFIED` (كود الاختبارات) | بناء حزمة اختبارات `smoke_live` الحقيقية بدون mocks (SMTP, IMAP, LiteLLM, Odoo 19, DNS) + هدف `make test-smoke-live` وأداة قياس الحملة `make pilot-metrics` | `pytest -o addopts="" -m smoke_live --collect-only` + `make pilot-metrics` | `tests/smoke_live/test_live_external_services.py` + `scripts/pilot_campaign_metrics.py` |
| `PH2-003` | P1 | `VERIFIED` | تدقيق وتصحيح تصنيفات `.sdm/` بصدق (`VERIFIED_WITH_MOCKS` للتكاملات غير المختبرة حياً) | مراجعة `.sdm/STATUS_REPORT.md` و`state.json` | `221bbc3` |
| `PH3-001` | P1 | `VERIFIED` | الحقول المحسوبة (`compute`/`depends`/`store`/`inverse`/`related`) و`@constrains` | `test_phase3_computed_onchange_extensions_unit.py` + `test_phase3_framework_gaps_e2e.py` | `model_logic.py` **86%** |
| `PH3-002` | P1 | `VERIFIED` | التحديث الفوري `@onchange` (`POST /api/v1/models/{model}/onchange` + ربط `app_router.js`) | `test_phase3_computed_inverse_constraints_and_onchange_rest_api` | `crud.py` **84%** |
| `PH3-003` | P1 | `VERIFIED` | امتداد النماذج بين الوحدات (`ModelExtension`, `core_model_extensions` بـ `FORCE RLS`, hook `extend_models`) | `test_phase3_cross_module_model_extension_with_force_rls_and_hooks` | `extensions.py` **90%** |
| `PH3-004` | P1 | `VERIFIED` | بيانات الوحدة بمعرّفات ثابتة (`ExternalDataService`, `core_external_ids` بـ `FORCE RLS`, `noupdate`, `is_demo`, `ref:`) | `test_phase3_external_ids_noupdate_demo_ref_rls_and_purge` | `module_data.py` **85%** |
| `PH3-005` | P1 | `VERIFIED` | دورة حياة الوحدة (`install`/`upgrade`/`uninstall`, `core_module_states`, حارس الاعتماديات `409`, CLI, `/app/apps`, `/api/v1/modules`) | `test_phase3_module_lifecycle_install_upgrade_uninstall_and_dependency_guard` + `144 passed` | `module_lifecycle.py` **85%** |

---

## المهام التالية المفتوحة

| ID | الأولوية | الحالة | المهمة | بوابة القبول / الشرط |
| :--- | :--- | :--- | :--- | :--- |
| `PH2-LIVE` | P0 | `BLOCKED_NEEDS_SANDBOX_KEYS` | تشغيل `make test-smoke-live` بمفاتيح SMTP/IMAP/LLM/Odoo حقيقية وإطلاق أول حملة بعميل واحد | تزويد متغيرات `SMOKE_*` وتشغيل `make test-smoke-live` + `make pilot-metrics` |
| `PH2-VIS` | P1 | `USER_ACTION_REQUIRED` | تحويل مستودع `AhmedAnwar33/ai_sales` على GitHub من `Public` إلى `Private` إذا كان المطلوب مستودعاً خاصاً | GitHub Settings → Danger Zone |
