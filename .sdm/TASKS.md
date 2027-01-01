# سجل المهام ببوابات التحقق — Task Ledger (`ai_first_platform` — `v1.8.0`)

> **الهدف المعتمد:** منصة جاهزة محلياً بأسلوب Odoo (`aifw.conf`) مع بيانات ديمو كاملة لتجربة وتشغيل حملات مبيعات B2B حقيقية بصدق وأمان وامتثال PDPL.

## المهام المنجزة والموثّقة (`v1.0.0` → `v1.8.0`)

| ID | الأولوية | الحالة | المهمة | بوابة القبول | الدليل |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PLAT-001..006` | P0–P1 | `VERIFIED` | النواة، الأمان، الترجمة، العروض التصريحية، Chatter/Automation/Cron، Sequences/PDF/Menus، التوثيق وخرائط Archify | `make check` + Chrome Beta | `v1.0.0`–`v1.5.0` |
| `OSS-001..004` | P2–P3 | `VERIFIED` | توطين أصول JS محلياً (0 CDN)، Double-Submit CSRF، Babel الصافي، `docker-compose.yml` (التشغيل الحي مؤجّل لصلاحية docker) | `make check` | `v1.5.1` (`4ea6cfd`) |
| `FOUND-001..003` | P0 | `VERIFIED` | إزالة كلمة مرور PG المثبّتة من `conftest.py`، توحيد الإصدار، `pytest-cov`، و`requirements.lock` | `make test-cov` | `8267fd0` |
| `HONEST-001..003` | P0 | `VERIFIED` | تتبّع صادق لمراحل الورك فلو، ربط SMTP الفعلي و`dry_run_logged`/Caps/Hours و`LiteLLM+RAG`، وإزالة 16 فرع `PYTEST_CURRENT_TEST` | `test_stage1_honesty_and_security.py` | `63fe089` |
| `SEC-001` | P0 | `VERIFIED` | `safe_fetch()` ضد SSRF + `LoginRateLimiter` (`429`) على API والويب | `test_security_ssrf_and_rate_limit.py` | `63fe089` |
| `NEXT-001..004` | P0–P1 | `VERIFIED` | ربط المراحل 3–5، وبناء 4 عمّال خلفية (`IMAP Poller`, `Sequence Drip`, `Scheduler Bridge`, `Alerts`)، وتفعيل Semantic RAG | `test_stage2_e2e_workers_and_rag.py` | `f2dbd59` |
| `OPS-002` + `NEXT-005..006` | P1 | `VERIFIED` | `structlog` + `Langfuse` + واجهات `/app/api-keys` و`/app/approvals` + استيراد CSV + `aifw bootstrap` | `test_stage3_ops_ui_cli.py` | `2231b26` |
| `NEXT-007` | P2 | `VERIFIED` | WhatsApp Cloud API + HMAC Webhook، مزامنة Odoo 19 ثنائية، زر HubSpot Push، وقياس استهلاك المستأجر (`/api/v1/ai-sales/usage`) | `test_stage4_commercial_integrations.py` | `6adb7af` |
| `SEC-002..003` + `UI-001` | P0–P1 | `VERIFIED` | PyCasbin RBAC على كل مسارات Web POST، إغلاق WhatsApp Webhook Fail-Closed، دعم `TRUSTED_PROXY_IPS`، شارات الحالات الصادقة، وخرائط Archify `v1.7` | `test_stage5_prelaunch_hardening.py` | `89630d9` (`v1.7.0-rc1`) |
| `PILOT-001` | P0 | `VERIFIED` | ملف إعدادات بأسلوب Odoo (`aifw.conf` / `aifw.conf.example`) مع `db_host/db_port = False` ودعم `addons_path` متعدد المسارات في `ModuleLoader` وAlembic | `test_odoo_style_config.py` + `make check` | `v1.7.0` |
| `PILOT-002` | P0 | `VERIFIED` | أوامر CLI (`-c/--config`, `aifw server`, `aifw seed-demo`, `aifw pilot-check`) + تعبئة ديمو شاملة على `ai_first_platform_dev` (2 شركات، 4 أدوار، 12 فرصة، 3 RAG docs، عمال خلفية، HITL، API key) | `aifw -c aifw.conf seed-demo && pilot-check` | `v1.7.0` |
| `PILOT-003` | P0 | `VERIFIED` | تحقق حي كامل عبر `aifw -c aifw.conf server` + HTTP (`/health`, `/api/v1/ai-sales/usage`, PDF `%PDF-1.7`, `viewer 403`) + Google Chrome Beta (0 أخطاء Console) | Live HTTP + Chrome Beta | `v1.7.0` |
| `DOCS-003` | P1 | `VERIFIED` | تحديث شامل لجميع ملفات التوثيق ودليل المستخدم إلى `v1.7.0` (`USER_GUIDE.md`, `USER_GUIDE.html`, `DEVELOPER_GUIDE.md`, `README.md`, `.sdm/*`) | مراجعة الملفات وتجديد `USER_GUIDE.html` | `v1.7.0` |
| `WAVE1-001` | P0 | `VERIFIED` | إصلاح `POST /switch-org` (`403 auth.csrf_invalid`) بـ `requestSubmit` + حقن تلقائي في `app_router.js`، وإزالة تحذير `LiteLLM` مع تمرير مفتاح خزنة الشركة | `test_wave1_*` + Live Chrome Beta (`POST /switch-org -> 303`) | `20270101-wave1-wave2-make-check-cov.log` |
| `WAVE1-002` | P0 | `VERIFIED` | إدارة القاعدة الواحدة بأسلوب Odoo (`-d <db>`, `db-list`, `db-create --with-demo`, `db-drop`, `/web/database/manager`) + إثراء `seed-demo` بـ `contacts_demo` + دليل [`docs/DATABASE_AND_DEMO_GUIDE.md`](../docs/DATABASE_AND_DEMO_GUIDE.md) | `test_wave1_switch_org_and_db_manager.py` + Chrome Beta | `20270101-wave1-wave2-make-check-cov.log` |
| `WAVE2-001` | P1 | `VERIFIED` | نواة المطور بأسلوب Odoo: محرك `Domain` الآمن بلا `eval`، `BaseCRUDService` (hooks + أرشفة + نسخ + صلاحيات الحقول + `ctx.sudo(reason)` المسجّل)، وحقول `Date`/`Binary`/`Image`/`Html`/`ActiveMixin` | `test_wave2_domain_fields_and_sudo.py` | `20270101-wave1-wave2-make-check-cov.log` |
| `WAVE2-002` | P1 | `VERIFIED` | `ModelRegistry` + `Auto-CRUD REST API` (`/api/v1/models/*`) + `Auto-MCP` المقيد بصلاحيات المستخدم (`/api/v1/ai/mcp/invoke`) + طرفية المطور `aifw shell` | `test_wave2_auto_crud_mcp_and_shell.py` + `make test-cov` (`89 passed`, `80%`) | `20270101-wave1-wave2-make-check-cov.log` |
| `WAVE3-001` | P1 | `VERIFIED` | شروط الحقول (`invisible_when`, `readonly_when`, `required_when`, `permission`) المفروضة على السيرفر والواجهة + ترقية `ListView` (ترتيب + تحديد جماعي + تصدير CSV + إخفاء أعمدة + إجماليات) و`FormView` (تكرار/حذف وصلاحية الأزرار) | `test_wave3_conditional_fields_and_sorting.py` + `test_wave3_workspace_copilot_and_list_ux.py` | `20270101-wave3-make-check-cov.log` |
| `WAVE3-002` | P1 | `VERIFIED` | شاشات `/app/profile` و`/app/apps` و`/app/settings` الموحّدة + لوحة الأوامر السريعة `Ctrl+K` (`/api/v1/workspace/commands`) + درج المساعد الذكي الفاهم للسجل المفتوح (`/api/v1/ai/copilot/ask` مع RLS & RAG ACL) | `make test-cov` (`92 passed`, `80%`) + Live Chrome Beta | `20270101-wave3-make-check-cov.log` |
| `V18-001` | P0 | `VERIFIED` | رابط إلغاء الاشتراك بنقرة واحدة RFC 8058 موقّع بـ `HMAC-SHA256` (`/public/ai-sales/unsubscribe/{token}`) + `SMTP_SSL` (منفذ 465) وخيوط الردود (`In-Reply-To`/`References`) + حظر PDPL فوري | `test_v18_unsubscribe_smtp_and_errors.py` + `test_v18_notifications_error_page_unsubscribe_pg_ratelimit.py` | `20270101-v180-make-check-cov.log` |
| `V18-002` | P0 | `VERIFIED` | محدّد محاولات الدخول المشترك في PostgreSQL عبر عدة عمّال (`auth_login_attempts`) + أوامر وزر النسخ الاحتياطي والاستعادة (`db-backup`, `db-restore`, `/web/database/backup`) + منح صلاحيات `NOBYPASSRLS` التلقائي في `db-upgrade` | اختبار عاملين مستقلين + اختبار `pg_dump` حي + `pilot-check` | `20270101-v180-make-check-cov.log` |
| `V18-003` | P0 | `VERIFIED` | معالج الأخطاء الموحّد لكل الأنواع (`4xx UserError`, `422 ValidationError`, `500 Programming Error`): صفحة HTML مصممة لمتصفح الويب + حوار HTMX + معرّف تتبع `ERR-*` ونسخ التفاصيل + ترجمة 100% لـ `Ctrl+K` | `test_v18_*` + Live Chrome Beta (`v18_error_page.png`) | `20270101-v180-make-check-cov.log` |
| `V18-004` | P0 | `VERIFIED` | نظام الإشعارات والتنبيهات داخل النظام (`core_notifications` مع `FORCE RLS` + `NotificationService` مرتبط بـ `EventBus` + `/api/v1/notifications/*` + جرس الشريط العلوي 🔔 + Toasts + ديمو إشعارات أولية) | `test_v18_*` (`99 passed`, `80%`) + Live Chrome Beta (`v18_notifications_bell.png`) | `20270101-v180-make-check-cov.log` |
| `V18-005` | P1 | `VERIFIED` | ترقية ثيم `tabler_rtl` الكاملة لمطابقة Tabler Admin (`Navbar` الأفقي افتراضياً + `Container width` + `Navbar behavior` + `Navigation/Offcanvas style` + `Theme base` + `Font family` + بطاقات SVG + `users.ui_preferences_json` عبر `0008_v18_user_ui_prefs` و`GET/PUT /api/v1/workspace/theme-prefs`) | `test_tabler_theme_navbar_and_customizer.py` (`100 passed`, `80%`) + Live Chrome Beta (حفظ على السيرفر ومسح `localStorage`) | `20270101-v181-tabler-theme-make-check-cov.log` |

---

## عناصر اختيارية / مرتبطة ببيئة الجهاز

| ID | الأولوية | الحالة | المهمة | الملاحظة |
| :--- | :--- | :--- | :--- | :--- |
| `FOUND-004` | P2 | `LOCAL_ONLY_BY_USER_CHOICE` | ربط مستودع Git بعيد (`origin`) وتشغيل GitHub Actions | أُبقي مستودع Git محلياً بناءً على رغبة المستخدم للتجربة المحلية؛ `ci.yml` و`conftest.py` جاهزان متى قرر الدفع لاحقاً |
| `OPS-001` | P2 | `BLOCKED` (التحقق الحي فقط) | تشغيل `docker compose up --build` والتحقق الحي من الحاوية | `Dockerfile` محدّث بمكتبات WeasyPrint و`docker compose config --quiet` ناجح؛ يتطلب صلاحية `/var/run/docker.sock` (`sudo` أو مجموعة `docker`) |
